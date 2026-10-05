"""Diktat flow: resolve the Diktat-Mikrofon, record, send to the engine, insert.

The hotkey machine calls `start`, `stop` and `latched` from the hook or timer
thread; they only queue work. Opening and closing the microphone runs on the
audio worker, the engine call and the insert on a second worker, so a new
Diktat can start while the previous one is still being transcribed. Inserts
keep their order. A Diktat exists only in memory.
"""

from __future__ import annotations

import logging
import queue
import threading
from collections.abc import Callable
from typing import Protocol

from .audio import AudioError, EndpointDirectory, Recorder, resolve_input_device
from .engine import EngineClient, EngineError
from .inject import Inserter, InsertError
from .settings import DeviceChoice

logger = logging.getLogger(__name__)


class OverlayView(Protocol):
    """Diktat-Overlay; implementations must be callable from any thread."""

    def listening(self, hotkey: str, latched: bool, hint: str | None) -> None: ...
    def transcribing(self, seconds: float) -> None: ...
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
        self._notify = notify
        self._audio = audio_worker or SerialWorker("voxa-audio")
        self._work = insert_worker or SerialWorker("voxa-insert")
        self._last_hint: str | None = None

    # -- called by the hotkey machine -------------------------------------

    def start(self) -> None:
        self._audio.submit(self._start)

    def stop(self) -> None:
        self._audio.submit(self._stop)

    def latched(self) -> None:
        self._audio.submit(lambda: self._overlay.listening(self._hotkey_text(), True, self._last_hint))

    # -- audio worker -------------------------------------------------------

    def _start(self) -> None:
        if self._recorder.active:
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
        except AudioError as exc:
            self._overlay.error(str(exc))
            return
        except Exception as exc:
            logger.exception("Diktat-Mikrofon nicht startbar")
            self._overlay.error(f"Diktat-Mikrofon nicht startbar: {exc}")
            return
        self._overlay.listening(self._hotkey_text(), False, resolved.hint)

    def _stop(self) -> None:
        if not self._recorder.active:
            return
        seconds = self._recorder.seconds
        wav = self._recorder.stop()
        self._overlay.transcribing(seconds)
        self._work.submit(lambda: self._transcribe(wav))

    # -- insert worker ------------------------------------------------------

    def _transcribe(self, wav: bytes) -> None:
        try:
            text = self._engine().diktat(wav).text.strip()
            if not text:
                raise EngineError("Kein Text erkannt")
            self._inserter.insert(text)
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
