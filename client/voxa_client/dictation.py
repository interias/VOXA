"""Diktat flow: resolve the Diktat-Mikrofon, record, send to the engine, insert.

The hotkey machine calls `start`, `stop` and `latched` from the hook or timer
thread; they only queue work. Opening and closing the microphone runs on the
audio worker, the engine call and the insert on a second worker, so a new
Diktat can start while the previous one is still being transcribed. Inserts
keep their order. A Diktat exists only in memory.

The text is inserted only into the window the Diktat started in; otherwise it
stays on the clipboard. Locking the screen, switching the session or suspending
discards the Diktat (`discard`), including one still being transcribed.
A timer checks the running recording; if the Diktat-Mikrofon stops delivering
audio, the Diktat ends at once and what was recorded so far is inserted.
When the engine was last seen unreachable and a short check confirms it, the
Diktat does not start: no microphone, the overlay shows the error at once.
"""

from __future__ import annotations

import logging
import queue
import threading
from collections.abc import Callable
from typing import Protocol

from .audio import AudioError, EndpointDirectory, Recorder, resolve_input_device
from .engine import UNREACHABLE, EngineClient, EngineError
from .hotkey import Schedule, thread_timer
from .inject import Inserter, InsertError
from .settings import DeviceChoice

logger = logging.getLogger(__name__)

DISCARDED = "Diktat verworfen (Bildschirm gesperrt)"
MICROPHONE_LOST = "Mikrofon getrennt"
WATCH_SECONDS = 0.25


class OverlayView(Protocol):
    """Diktat-Overlay; implementations must be callable from any thread."""

    def listening(self, hotkey: str, latched: bool, hint: str | None) -> None: ...
    def transcribing(self, seconds: float) -> None: ...
    def microphone_lost(self) -> None: ...
    def inserted(self, app: str, words: int) -> None: ...
    def error(self, message: str) -> None: ...


class SerialWorker:
    """One background thread running submitted callables in order."""

    def __init__(self, name: str) -> None:
        self._queue: queue.Queue = queue.Queue()
        threading.Thread(target=self._run, name=name, daemon=True).start()

    def submit(self, job: Callable[[], None]) -> None:
        self._queue.put(job)

    def _run(self) -> None:
        while True:
            job = self._queue.get()
            try:
                job()
            except Exception:
                logger.exception("Fehler im Diktat-Ablauf")


class _Discarded(Exception):
    """The session ended while the Diktat was transcribed or waited to be inserted."""


class InlineWorker:
    """Runs jobs immediately (tests)."""

    def submit(self, job: Callable[[], None]) -> None:
        job()


def app_label(process_name: str) -> str:
    return process_name[:-4] if process_name.lower().endswith(".exe") else process_name


class DictationController:
    def __init__(
        self,
        *,
        recorder: Recorder,
        devices,  # .inputs() -> (list[SdInput], default index)
        directory: EndpointDirectory,
        engine: Callable[[], EngineClient],
        inserter: Inserter,
        overlay: OverlayView,
        foreground: Callable[[], tuple[str, str]],
        microphone: Callable[[], DeviceChoice],
        hotkey_text: Callable[[], str],
        window: Callable[[], int] = lambda: 0,
        on_microphone_lost: Callable[[], None] = lambda: None,
        engine_ready: Callable[[], bool] = lambda: True,
        on_engine_unreachable: Callable[[], None] = lambda: None,
        schedule: Schedule = thread_timer,
        notify: Callable[[str], None] = lambda message: None,
        audio_worker=None,
        insert_worker=None,
    ) -> None:
        self._recorder = recorder
        self._devices = devices
        self._directory = directory
        self._engine = engine
        self._inserter = inserter
        self._overlay = overlay
        self._foreground = foreground
        self._microphone = microphone
        self._hotkey_text = hotkey_text
        self._window = window
        self._on_microphone_lost = on_microphone_lost
        self._engine_ready = engine_ready
        self._on_engine_unreachable = on_engine_unreachable
        self._schedule = schedule
        self._notify = notify
        self._audio = audio_worker or SerialWorker("voxa-audio")
        self._work = insert_worker or SerialWorker("voxa-insert")
        self._last_hint: str | None = None
        self._target = 0  # foreground window when the running Diktat started
        self._epoch = 0  # counts discards; a transcription from an older epoch is dropped
        self._discarded = False
        self._recording = 0  # counts recordings; the watch timer of an older one ends

    # -- called by the hotkey machine -------------------------------------

    def start(self) -> None:
        window = self._window()
        self._audio.submit(lambda: self._start(window))

    def stop(self) -> None:
        self._audio.submit(self._stop)

    def latched(self) -> None:
        self._audio.submit(lambda: self._overlay.listening(self._hotkey_text(), True, self._last_hint))

    # -- called by the session watcher ----------------------------------------

    def discard(self) -> None:
        """Screen locked, session switched or suspend: nothing of the Diktat is inserted."""
        self._audio.submit(self._discard)

    def resumed(self) -> None:
        """Back at the desktop: repeat the message the lock screen may have hidden."""
        self._audio.submit(self._show_discarded)

    # -- audio worker -------------------------------------------------------

    def _start(self, window: int) -> None:
        if self._recorder.active:
            return
        if not self._engine_ready():  # may check the engine briefly; never on the hook thread
            self._on_engine_unreachable()
            self._overlay.error(UNREACHABLE)
            return
        choice = self._microphone()
        try:
            inputs, default = self._devices.inputs()
            resolved = resolve_input_device(choice, inputs, default, self._directory.name_for)
            if resolved.hint or (choice.id and self._directory.name_for(choice.id) is None):
                # The ID cache may be stale (device re-plugged): refresh for the next Diktat.
                self._directory.refresh_in_background()
            if resolved.hint and resolved.hint != self._last_hint:
                self._notify(resolved.hint)
            self._last_hint = resolved.hint
            self._recorder.start(resolved.index)
            self._target = window
        except AudioError as exc:
            self._overlay.error(str(exc))
            return
        except Exception as exc:
            logger.exception("Diktat-Mikrofon nicht startbar")
            self._overlay.error(f"Diktat-Mikrofon nicht startbar: {exc}")
            return
        self._overlay.listening(self._hotkey_text(), False, resolved.hint)
        self._recording += 1
        self._watch(self._recording)

    def _watch(self, recording: int) -> None:
        self._schedule(WATCH_SECONDS, lambda: self._audio.submit(lambda: self._check(recording)))

    def _check(self, recording: int) -> None:
        if recording != self._recording or not self._recorder.active:
            return
        if not self._recorder.lost():
            self._watch(recording)
            return
        seconds = self._recorder.seconds
        target, epoch = self._target, self._epoch
        self._on_microphone_lost()  # before stop(): closing a lost device may block
        wav = self._recorder.stop()
        if not seconds:
            self._overlay.error(MICROPHONE_LOST)
            return
        self._overlay.microphone_lost()
        self._work.submit(lambda: self._transcribe(wav, target, epoch))

    def _stop(self) -> None:
        if not self._recorder.active:
            return
        seconds = self._recorder.seconds
        target, epoch = self._target, self._epoch
        wav = self._recorder.stop()
        self._overlay.transcribing(seconds)
        self._work.submit(lambda: self._transcribe(wav, target, epoch))

    def _discard(self) -> None:
        self._epoch += 1
        self._discarded = False  # a message from an earlier lock is not repeated
        if not self._recorder.active:
            return
        try:
            self._recorder.stop()
        except AudioError:
            pass
        self._discarded = True
        self._overlay.error(DISCARDED)

    def _show_discarded(self) -> None:
        if self._discarded and not self._recorder.active:
            self._overlay.error(DISCARDED)
        self._discarded = False

    # -- insert worker ------------------------------------------------------

    def _transcribe(self, wav: bytes, target: int, epoch: int) -> None:
        def same_window() -> bool:
            # Checked again right before the clipboard: a lock may come while
            # the insert waits for released modifiers.
            if epoch != self._epoch:
                raise _Discarded
            return self._window() == target

        try:
            text = self._engine().diktat(wav).text.strip()
            if epoch != self._epoch:
                raise _Discarded
            if not text:
                raise EngineError("Kein Text erkannt")
            self._inserter.insert(text, same_window)
        except _Discarded:
            self._discarded = True
            self._report(lambda: self._overlay.error(DISCARDED), DISCARDED)
            return
        except (EngineError, InsertError) as exc:
            self._report(lambda: self._overlay.error(str(exc)), str(exc))
            return
        target = app_label(self._foreground()[0])
        words = len(text.split())
        self._report(lambda: self._overlay.inserted(target, words), None)

    def _report(self, show: Callable[[], None], error: str | None) -> None:
        """Show the result unless a newer Diktat is listening; errors then go to the tray."""
        if self._recorder.active:
            if error:
                self._notify(f"Diktat nicht eingefügt: {error}")
            return
        show()
