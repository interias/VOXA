"""VOXA client: wires settings, hook, Diktat flow, overlay and tray.

Threads:
- main thread: Tk main loop (hidden root, Diktat-Overlay, settings dialog);
  other threads reach Tk only through `TkDispatcher.call`.
- voxa-hook: WH_KEYBOARD_LL hook with its own message loop, feeds the
  hotkey machine; the 300 ms hold timer is a threading.Timer.
- voxa-audio: opens and closes the Diktat-Mikrofon (PortAudio calls back on
  its own thread with the samples); a timer watches the running recording.
- voxa-insert: engine call and insert, in order.
- voxa-session: hidden window for screen lock, session switch and suspend;
  they discard a running Diktat and reset the hotkey machine.
- voxa-engine-status: checks whether the engine is reachable (start, new
  engine URL, then every 60 s); the result goes to the tray tooltip via Tk.
- pystray: tray icon with its own message loop; menu actions go to Tk.
- Besprechung (meeting.py): start worker, helper reader, upload thread, the
  status query after `beenden` and the recovery of leftovers at start; they
  reach Tk via `MeetingScreens` (the status query only notifies).
"""

from __future__ import annotations

import ctypes
import logging
import logging.handlers
import os
import sys
import threading
import time
import webbrowser
from pathlib import Path

from . import __version__
from .audio import EndpointDirectory, Recorder, SoundDeviceBackend, helper_devices
from .dictation import DictationController
from .engine import EngineClient
from .engine_status import EngineStatus
from .meeting import (
    FINISHING,
    IDLE,
    MeetingController,
    MeetingRequest,
    find_meeting_apps,
    meetings_root,
    recover_meetings,
)
from .settings import DeviceChoice
from .hook import KeyboardHook
from .hotkey import HotkeyMachine, parse_hotkey, pass_through_events, thread_timer
from .inject import Inserter
from .session import SessionWatcher
from .settings import ClientSettings, load_settings, matches_exclusion, save_settings
from .tray import MenuEntry, Tray
from .win32 import (
    ForegroundWindow,
    Win32Clipboard,
    Win32Keyboard,
    claim_single_instance,
    show_message,
    system_uses_light_theme,
)

logger = logging.getLogger(__name__)

INSTANCE_MUTEX = "Local\\VOXA-Client"
ALREADY_RUNNING = "VOXA läuft bereits (Symbol im Infobereich der Taskleiste)."
LOG_FILE = "client.log"
LOG_MAX_BYTES = 1_000_000
LOG_BACKUPS = 3
TITLE_REACHABLE = "VOXA – Engine erreichbar"
TITLE_UNREACHABLE = "VOXA – Engine nicht erreichbar"
TITLE_MODEL_MISSING = "VOXA – Engine erreichbar, Modell fehlt"
ENGINE_AWAY_NOTE = (
    "Engine nicht erreichbar – Diktat geht erst, wenn sie läuft; "
    "eine Besprechung wird lokal aufgenommen und später übergeben."
)


class ClientApp:
    meeting: MeetingController | None = None

    def __init__(self, settings_path: Path | None = None) -> None:
        self._settings_path = settings_path
        self.settings, self._settings_hint = load_settings(settings_path)
        self._capturing = False
        self._dialog = None
        self._meeting_dialog = None

    # -- start --------------------------------------------------------------

    def run(self) -> int:
        import tkinter as tk
        from tkinter import messagebox

        from .overlay import Overlay
        from .ui import TkDispatcher

        _enable_dpi_awareness()
        self.root = tk.Tk()
        self.root.withdraw()
        self.ui = TkDispatcher(self.root)

        self.backend = SoundDeviceBackend()
        self.directory = EndpointDirectory()
        self.directory.refresh_in_background()
        self.recorder = Recorder(self.backend)
        self.foreground = ForegroundWindow()
        self.keyboard = Win32Keyboard()
        self.engine = EngineClient(self.settings.engine_url)
        logger.info("VOXA-Client %s gestartet, Engine-URL %s", __version__, self.settings.engine_url)
        self.overlay = Overlay(self.root, self.ui, level_source=lambda: self.recorder.level)
        self.tray = Tray(self.menu_entries(), light=system_uses_light_theme())
        self.engine_status = EngineStatus(lambda: self.engine, self._engine_status_changed)
        self._create_meeting()
        self.dictation = DictationController(
            recorder=self.recorder,
            devices=self.backend,
            directory=self.directory,
            engine=lambda: self.engine,
            inserter=Inserter(self.keyboard, Win32Clipboard(), elevated=self.foreground.elevated),
            overlay=self.overlay,
            foreground=self.foreground.info,
            microphone=lambda: self.settings.dictation_microphone,
            hotkey_text=lambda: self.settings.hotkey,
            window=self.foreground.handle,
            on_microphone_lost=lambda: self.machine.abandon(),
            engine_ready=self.engine_status.ready,
            on_engine_unreachable=lambda: self.machine.abandon(),
            on_retry_changed=lambda: self.ui.call(self.tray.refresh),
            notify=self.tray.notify,
        )
        self.machine = HotkeyMachine(
            parse_hotkey(self.settings.hotkey),
            clock=time.monotonic,
            schedule=thread_timer,
            on_start=self.dictation.start,
            on_stop=self.dictation.stop,
            on_latched=self.dictation.latched,
            on_cancel=self.dictation.cancel,
            busy=self.dictation.busy,
            pass_through=self._pass_through,
            is_excluded=self.is_excluded,
            modifiers_held=self.keyboard.held_modifiers,
        )
        self.hook = KeyboardHook(self.machine.key_event)
        try:
            self.hook.start()
        except OSError as exc:
            messagebox.showerror("VOXA", f"Diktat-Hotkey nicht verfügbar: {exc}")
            return 1
        self.session = SessionWatcher(
            on_ended=self._session_ended, on_desktop=self._session_resumed, on_woke=self.machine.reset
        )
        try:
            self.session.start()
        except OSError as exc:
            logger.warning("%s", exc)
        self.tray.run_detached()
        self.engine_status.restart()
        if self._settings_hint:
            self.root.after(1500, lambda: self.tray.notify(self._settings_hint))
        threading.Thread(target=self._recover_meetings, name="voxa-meeting-recovery", daemon=True).start()
        try:
            self.root.mainloop()
        finally:
            self.meeting.shutdown()
            self.engine_status.stop()
            self.session.stop()
            self.hook.stop()
            self.tray.stop()
            self.engine.close()
        return 0

    def menu_entries(self) -> list[MenuEntry]:
        """Tray menu; further entries go before „Beenden“."""
        return [
            MenuEntry("Einstellungen", lambda: self.ui.call(self.open_settings), default=True),
            MenuEntry("Letztes Diktat erneut senden", lambda: self.dictation.retry(),
                      enabled=lambda: self.dictation.can_retry),
            MenuEntry("Web-UI öffnen", lambda: webbrowser.open(self.engine.web_url)),
            MenuEntry("Log-Ordner öffnen", open_log_directory),
            MenuEntry("Letzte Besprechung öffnen", self.open_last_meeting,
                      enabled=lambda: self.meeting is not None and self.meeting.last_meeting_url is not None),
            MenuEntry(self._meeting_label, lambda: self.ui.call(self.meeting_menu_action),
                      enabled=lambda: self.meeting is None or self.meeting.state != FINISHING),
            MenuEntry("Beenden", lambda: self.ui.call(self.root.quit)),
        ]

    # -- hook callbacks (hook thread) ------------------------------------------

    def is_excluded(self) -> bool:
        if self._capturing:
            return True  # the settings dialog records a new hotkey
        process_name, title = self.foreground.info()
        return matches_exclusion(process_name, title, self.settings.exclusions)

    def _pass_through(self, missing: list[str]) -> None:
        self.keyboard.send(pass_through_events(self.machine.hotkey, missing))

    # -- session callbacks (session thread) ------------------------------------

    def _session_ended(self) -> None:
        self.machine.reset()
        self.dictation.discard()

    def _session_resumed(self) -> None:
        self.machine.reset()  # key-ups during the lock never reached the hook
        self.dictation.resumed()

    # -- settings (Tk thread) ----------------------------------------------------

    def open_settings(self) -> None:
        from .settings_dialog import SettingsDialog

        if self._dialog is not None:
            self._dialog.window.lift()
            self._dialog.window.focus_force()
            return
        self._dialog = SettingsDialog(
            self.root,
            self.settings,
            load_devices=self._load_devices,
            dispatch=self.ui.call,
            on_save=self.apply_settings,
            on_capture=self._set_capturing,
            on_close=self._dialog_closed,
        )

    def _load_devices(self):
        """Device list for the dialog (its loader thread).

        PortAudio is read again only on the audio worker, never during a
        recording; the capture helper's list with stable IDs is preferred.
        """
        portaudio = self.dictation.device_list()
        devices = self.directory.refresh()
        return devices if devices is not None else portaudio

    def _set_capturing(self, active: bool) -> None:
        self._capturing = active

    def _dialog_closed(self) -> None:
        self._dialog = None

    def apply_settings(self, settings: ClientSettings) -> None:
        try:
            save_settings(settings, self._settings_path)
        except OSError as exc:
            self.tray.notify(f"Einstellungen nicht gespeichert: {exc}")
        previous, self.settings = self.settings, settings
        if settings.hotkey != previous.hotkey:
            self.machine.set_hotkey(parse_hotkey(settings.hotkey))
        if settings.engine_url != previous.engine_url:
            logger.info("Engine-URL geändert: %s", settings.engine_url)
            old, self.engine = self.engine, EngineClient(settings.engine_url)
            self.root.after(150_000, lambda: self._close_engine(old))  # a running Diktat may still use it
            self.engine_status.restart()

    def _close_engine(self, engine: EngineClient) -> None:
        """Close a replaced engine client, but not while the running Besprechung sends to it."""
        if self.meeting is not None and self.meeting.uses(engine):
            self.root.after(60_000, lambda: self._close_engine(engine))
            return
        engine.close()

    # -- engine status (status thread) -------------------------------------------

    def _engine_status_changed(
        self, reachable: bool, previous: bool | None, model_missing: bool = False
    ) -> None:
        if not reachable:
            title = TITLE_UNREACHABLE
        else:
            title = TITLE_MODEL_MISSING if model_missing else TITLE_REACHABLE
        logger.info("Engine-Status: %s", title.removeprefix("VOXA – "))
        self.ui.call(lambda: self.tray.set_title(title))
        if not reachable:
            self.tray.notify(ENGINE_AWAY_NOTE)

    # -- Besprechung ---------------------------------------------------------------

    def _create_meeting(self) -> None:
        from .meeting_overlay import MeetingOverlay, MeetingScreens

        self.meeting_overlay = MeetingOverlay(self.root, on_stop=lambda: self.meeting.stop())
        self.meeting = MeetingController(
            engine=lambda: self.engine,
            view=MeetingScreens(self.ui.call, lambda: self.meeting_overlay,
                                lambda: self._meeting_dialog, notify=self.tray.notify),
            notify=self.tray.notify,
            # State changes come from several worker threads; pystray rebuilds the
            # menu without a lock, so all refreshes run on the Tk thread, in order.
            on_state=lambda: self.ui.call(self.tray.refresh),
        )

    def _meeting_label(self) -> str:
        state = self.meeting.state if self.meeting is not None else IDLE
        if state == FINISHING:
            return "Besprechung wird übertragen …"
        if state != IDLE:
            return "Besprechung beenden"
        return "Besprechung starten…"

    def meeting_menu_action(self) -> None:
        """Tray entry: open the Einwilligungsdialog, or stop the running Besprechung."""
        if self.meeting.state == IDLE:
            self.open_meeting_dialog()
        elif self.meeting.state != FINISHING:
            self.meeting.stop()

    def open_last_meeting(self) -> None:
        """Tray entry: the Web-UI page of the last ended Besprechung (a click on the
        notification is not reported reliably by pystray)."""
        url = self.meeting.last_meeting_url if self.meeting is not None else None
        if url is not None:
            webbrowser.open(url)

    def open_meeting_dialog(self) -> None:
        from .meeting_dialog import ConsentDialog

        if self._meeting_dialog is not None:
            self._meeting_dialog.window.lift()
            self._meeting_dialog.window.focus_force()
            return
        self._meeting_dialog = ConsentDialog(
            self.root,
            self.settings,
            load_sources=self._load_meeting_sources,
            dispatch=self.ui.call,
            on_start=self._start_meeting,
            on_close=self._meeting_dialog_closed,
        )

    def _load_meeting_sources(self):
        from .audio import HELPER
        from .meeting_dialog import MeetingSources
        from .win32 import list_processes

        devices = helper_devices()
        if devices is None:
            return MeetingSources([], [], [], False,
                                  f"Aufnahme-Helfer fehlt oder antwortet nicht: {HELPER}")
        apps = find_meeting_apps(list_processes(), devices.apps)
        return MeetingSources(devices.inputs, devices.outputs, apps)

    def _start_meeting(self, request: MeetingRequest, microphone: DeviceChoice | None,
                       playback: DeviceChoice) -> None:
        chosen = (microphone, playback, request.echo_cancellation)
        if chosen != (self.settings.meeting_microphone, self.settings.meeting_playback,
                      self.settings.meeting_echo_cancellation):
            self.apply_settings(self.settings.with_changes(
                meeting_microphone=microphone, meeting_playback=playback,
                meeting_echo_cancellation=request.echo_cancellation,
            ))
        if not self.meeting.start(request) and self._meeting_dialog is not None:
            self._meeting_dialog.failed("Es läuft schon eine Besprechung.")

    def _meeting_dialog_closed(self) -> None:
        self._meeting_dialog = None

    def _recover_meetings(self) -> None:
        created: list[EngineClient] = []

        def engine_for(url: str) -> EngineClient:
            if not url or url == self.engine.base_url:
                return self.engine
            created.append(EngineClient(url))
            return created[-1]

        try:
            recover_meetings(root=meetings_root(), engine_for=engine_for, notify=self.tray.notify)
        finally:
            for engine in created:
                engine.close()


def _enable_dpi_awareness() -> None:
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except (AttributeError, OSError):
        pass


def log_directory() -> Path:
    base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    return Path(base) / "VOXA"


def setup_logging(directory: Path | None = None) -> list[logging.Handler]:
    """Rotating client.log (also under pythonw, where stderr is None), plus stderr if there is one.

    Never log the text of a Diktat: it exists only in memory.
    """
    directory = directory or log_directory()
    handlers: list[logging.Handler] = []
    try:
        directory.mkdir(parents=True, exist_ok=True)
        handlers.append(logging.handlers.RotatingFileHandler(
            directory / LOG_FILE, maxBytes=LOG_MAX_BYTES, backupCount=LOG_BACKUPS, encoding="utf-8"
        ))
    except OSError:
        pass  # no log file; the client still runs
    if sys.stderr is not None:
        handlers.append(logging.StreamHandler())
    formatter = logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    logging.getLogger("httpx").setLevel(logging.WARNING)  # one line per request, health every 60 s
    for handler in handlers:
        handler.setFormatter(formatter)
        root.addHandler(handler)
    return handlers


def open_log_directory() -> None:
    directory = log_directory()
    directory.mkdir(parents=True, exist_ok=True)
    os.startfile(directory)


def main() -> int:
    if not claim_single_instance(INSTANCE_MUTEX):
        show_message(ALREADY_RUNNING)
        return 0
    setup_logging()
    return ClientApp().run()
