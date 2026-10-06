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

Esc discards the running Diktat (`cancel`), also one still being transcribed.
A recording shorter than 0.5 s or below the silence level is not sent.
If the engine fails (not reachable, timeout, 5xx), the recording stays in
memory until the next Diktat starts or `retry` succeeds; the retried text
only goes to the clipboard, because the start window no longer counts.
The device list is read again only after a device error or from the
settings, not for every Diktat: re-initialising PortAudio costs the first
syllables.
"""

from __future__ import annotations

import logging
import queue
import threading
from collections.abc import Callable
from typing import Protocol

import httpx

from .audio import AudioError, EndpointDirectory, InputDevice, Recorder, resolve_input_device
from .engine import UNREACHABLE, EngineClient, EngineError, EngineUnavailable
from .hotkey import Schedule, thread_timer
from .inject import Inserter, InsertError
from .settings import DeviceChoice

logger = logging.getLogger(__name__)

DISCARDED = "Diktat verworfen (Bildschirm gesperrt)"
MICROPHONE_LOST = "Mikrofon getrennt"
WATCH_SECONDS = 0.25
DEVICE_LIST_TIMEOUT_SECONDS = 10.0
# EngineClient.diktat raises plain EngineError; these 5xx messages mean "try again later".
SERVER_ERRORS = ("Spracherkennung fehlgeschlagen", "Spracherkennung nicht erreichbar")


class OverlayView(Protocol):
    """Diktat-Overlay; implementations must be callable from any thread."""

    def listening(self, hotkey: str, latched: bool, hint: str | None) -> None: ...
    def transcribing(self, seconds: float) -> None: ...
    def microphone_lost(self) -> None: ...
    def inserted(self, app: str, words: int, replaced: bool = False) -> None: ...
    def copied(self, words: int) -> None: ...
    def cancelled(self) -> None: ...
    def nothing_heard(self) -> None: ...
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


def retryable(exc: EngineError) -> bool:
    """Not reachable, timeout or 5xx: the same recording may succeed later."""
    if isinstance(exc, EngineUnavailable) or isinstance(exc.__cause__, httpx.HTTPError):
        return True
    message = str(exc)
    return message in SERVER_ERRORS or message.startswith("Engine-Fehler (HTTP 5")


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
        on_retry_changed: Callable[[], None] = lambda: None,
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
        self._on_retry_changed = on_retry_changed
        self._schedule = schedule
        self._notify = notify
        self._audio = audio_worker or SerialWorker("voxa-audio")
        self._work = insert_worker or SerialWorker("voxa-insert")
        self._last_hint: str | None = None
        self._target = 0  # foreground window when the running Diktat started
        self._epoch = 0  # counts discards; a transcription from an older epoch is dropped
        self._discarded = False
        self._recording = 0  # counts recordings; the watch timer of an older one ends
        self._lock = threading.Lock()
        # epoch -> Diktate from release until Ctrl+V (or their end): Esc still discards them
        self._pending: dict[int, int] = {}
        self._cancelled: set[int] = set()  # epochs ended by Esc with work still pending
        self._retry: tuple[bytes, float] | None = None  # last failed recording (memory only)
        self._devices_stale = False

    @property
    def can_retry(self) -> bool:
        return self._retry is not None

    def busy(self) -> bool:
        """A Diktat is recorded or transcribed; Esc discards it only then (hook thread)."""
        with self._lock:
            return self._recorder.active or self._pending.get(self._epoch, 0) > 0

    # -- called by the hotkey machine -------------------------------------

    def start(self) -> None:
        window = self._window()
        self._audio.submit(lambda: self._start(window))

    def stop(self) -> None:
        self._audio.submit(self._stop)

    def latched(self) -> None:
        self._audio.submit(lambda: self._overlay.listening(self._hotkey_text(), True, self._last_hint))

    def cancel(self) -> None:
        """Esc: nothing of the running Diktat is sent or inserted."""
        self._audio.submit(self._cancel)

    # -- called from the tray and the settings ------------------------------

    def retry(self) -> None:
        """Send the last failed recording again; the text only goes to the clipboard."""
        self._work.submit(self._retry_last)

    def device_list(self) -> list[InputDevice]:
        """Device list for the settings dialog; blocks the caller, never call on the audio worker.

        Read on the audio worker, where PortAudio is re-initialised (new devices,
        changed Windows-Standard) unless a Diktat records: that would end it.
        """
        result: list[InputDevice] = []
        done = threading.Event()

        def job() -> None:
            try:
                result.extend(self._device_list())
            finally:
                done.set()

        self._audio.submit(job)
        done.wait(DEVICE_LIST_TIMEOUT_SECONDS)
        return list(result)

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
        # The cached device list first; read again only when the device is missing or fails.
        attempts = (True,) if self._devices_stale else (False, True)
        self._devices_stale = False
        try:
            for attempt, refresh in enumerate(attempts, 1):
                last = attempt == len(attempts)
                inputs, default = self._devices.inputs(refresh=refresh)
                resolved = resolve_input_device(choice, inputs, default, self._directory.name_for)
                if resolved.hint and not last:
                    continue  # the chosen device may have been plugged in since
                try:
                    self._recorder.start(resolved.index)
                except AudioError:
                    if last:
                        raise
                    continue
                break
            if resolved.hint or (choice.id and self._directory.name_for(choice.id) is None):
                # The ID cache may be stale (device re-plugged): refresh for the next Diktat.
                self._directory.refresh_in_background()
            if resolved.hint and resolved.hint != self._last_hint:
                self._notify(resolved.hint)
            self._last_hint = resolved.hint
            self._target = window
        except AudioError as exc:
            self._devices_stale = True
            self._on_microphone_lost()  # no Diktat: the held hotkey and Esc are not ours
            self._overlay.error(str(exc))
            return
        except Exception as exc:
            self._devices_stale = True
            self._on_microphone_lost()
            logger.exception("Diktat-Mikrofon nicht startbar")
            self._overlay.error(f"Diktat-Mikrofon nicht startbar: {exc}")
            return
        self._overlay.listening(self._hotkey_text(), False, resolved.hint)
        self._recording += 1
        self._drop_retry()  # the last failed recording expires with the next Diktat
        self._watch(self._recording)

    def _watch(self, recording: int) -> None:
        self._schedule(WATCH_SECONDS, lambda: self._audio.submit(lambda: self._check(recording)))

    def _check(self, recording: int) -> None:
        if recording != self._recording or not self._recorder.active:
            return
        if not self._recorder.lost():
            self._watch(recording)
            return
        seconds, heard = self._recorder.seconds, self._recorder.heard
        self._devices_stale = True
        epoch = self._hold_pending()
        self._on_microphone_lost()  # before stop(): closing a lost device may block
        wav = self._recorder.stop()
        if not heard:
            self._release_pending(epoch)
            self._overlay.error(MICROPHONE_LOST)
            return
        self._overlay.microphone_lost()
        self._send(wav, seconds, epoch)

    def _stop(self) -> None:
        if not self._recorder.active:
            return
        seconds, heard = self._recorder.seconds, self._recorder.heard
        # Counted before stop(): the recorder is inactive while the device closes,
        # and Esc must still find the Diktat busy.
        epoch = self._hold_pending()
        wav = self._recorder.stop()
        if not heard:  # too short or too quiet: no request
            self._release_pending(epoch)
            self._overlay.nothing_heard()
            return
        self._overlay.transcribing(seconds)
        self._send(wav, seconds, epoch)

    def _hold_pending(self) -> int:
        with self._lock:
            epoch = self._epoch
            self._pending[epoch] = self._pending.get(epoch, 0) + 1
            return epoch

    def _release_pending(self, epoch: int) -> None:
        with self._lock:
            left = self._pending.get(epoch, 0) - 1
            if left > 0:
                self._pending[epoch] = left
            else:
                self._pending.pop(epoch, None)

    def _send(self, wav: bytes, seconds: float, epoch: int) -> None:
        target, recording = self._target, self._recording
        self._work.submit(lambda: self._transcribe(wav, seconds, target, epoch, recording))

    def _cancel(self) -> None:
        with self._lock:
            epoch = self._epoch
            if not self._recorder.active and not self._pending.get(epoch):
                return  # already over (inserted, or the start failed): nothing to discard
            self._epoch += 1
            # Only epochs with work still pending ask about it later.
            self._cancelled = {old for old in (*self._cancelled, epoch) if old in self._pending}
        self._discarded = False
        if self._recorder.active:
            try:
                self._recorder.stop()
            except AudioError:
                pass
        self._overlay.cancelled()

    def _device_list(self) -> list[InputDevice]:
        refresh = not self._recorder.active
        try:
            inputs, default = self._devices.inputs(refresh=refresh)
        except Exception as exc:
            logger.warning("Geräteliste nicht lesbar: %s", exc)
            self._devices_stale = True
            return []
        # Read again at the next start when re-initialising had to wait for the recording.
        self._devices_stale = not refresh
        return [InputDevice(None, device.name, device.index == default) for device in inputs]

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

    def _transcribe(self, wav: bytes, seconds: float, target: int, epoch: int, recording: int) -> None:
        released = False

        def done() -> None:
            """Once Ctrl+V is sent the Diktat is over: Esc belongs to the application again."""
            nonlocal released
            if not released:
                released = True
                self._release_pending(epoch)

        try:
            self._transcribe_once(wav, seconds, target, epoch, recording, done)
        finally:
            done()

    def _transcribe_once(
        self, wav: bytes, seconds: float, target: int, epoch: int, recording: int,
        pasted: Callable[[], None],
    ) -> None:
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
            replaced = self._inserter.insert(text, same_window, pasted)
        except _Discarded:
            if epoch in self._cancelled:
                return  # Esc: the overlay already says so
            self._discarded = True
            self._report(lambda: self._overlay.error(DISCARDED), DISCARDED)
            return
        except (EngineError, InsertError) as exc:
            if epoch in self._cancelled:
                return  # Esc: discarded, so nothing is kept or reported
            if isinstance(exc, EngineError) and retryable(exc):
                self._keep_for_retry(wav, seconds, recording)
            self._report(lambda: self._overlay.error(str(exc)), str(exc))
            return
        target = app_label(self._foreground()[0])
        words = len(text.split())
        self._report(lambda: self._overlay.inserted(target, words, replaced), None)

    def _retry_last(self) -> None:
        kept = self._retry
        if kept is None:
            return
        wav, seconds = kept
        if not self._recorder.active:
            self._overlay.transcribing(seconds)
        try:
            text = self._engine().diktat(wav).text.strip()
            if not text:
                raise EngineError("Kein Text erkannt")
            self._inserter.copy(text)
        except (EngineError, InsertError) as exc:
            if isinstance(exc, EngineError) and not retryable(exc):
                self._drop_retry(wav)  # sending it again would not help
            self._report(lambda: self._overlay.error(str(exc)), str(exc))
            return
        self._drop_retry(wav)
        words = len(text.split())
        self._report(lambda: self._overlay.copied(words), None)

    def _keep_for_retry(self, wav: bytes, seconds: float, recording: int) -> None:
        with self._lock:
            if recording != self._recording:
                return  # a newer Diktat started: this recording has expired
            self._retry = (wav, seconds)
        self._on_retry_changed()

    def _drop_retry(self, wav: bytes | None = None) -> None:
        """Forget the kept recording (only `wav`, if given: a newer one stays)."""
        with self._lock:
            if self._retry is None or (wav is not None and self._retry[0] is not wav):
                return
            self._retry = None
        self._on_retry_changed()

    def _report(self, show: Callable[[], None], error: str | None) -> None:
        """Show the result unless a newer Diktat is listening; errors then go to the tray."""
        if self._recorder.active:
            if error:
                self._notify(f"Diktat nicht eingefügt: {error}")
            return
        show()
