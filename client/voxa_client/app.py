"""VOXA client: wires settings, hook, Diktat flow, overlay and tray.

Threads:
- main thread: Tk main loop (hidden root, Diktat-Overlay, settings dialog);
  other threads reach Tk only through `TkDispatcher.call`.
- voxa-hook: WH_KEYBOARD_LL hook with its own message loop, feeds the
  hotkey machine; the 300 ms hold timer is a threading.Timer.
- voxa-audio: opens and closes the Diktat-Mikrofon (PortAudio calls back on
  its own thread with the samples).
- voxa-insert: engine call and insert, in order.
- pystray: tray icon with its own message loop; menu actions go to Tk.
"""

from __future__ import annotations

import ctypes
import logging
import time
import webbrowser
from pathlib import Path

from .audio import EndpointDirectory, Recorder, SoundDeviceBackend, list_input_devices
from .dictation import DictationController
from .engine import EngineClient
from .hook import KeyboardHook
from .hotkey import HotkeyMachine, parse_hotkey, pass_through_events, thread_timer
from .inject import Inserter
from .settings import ClientSettings, load_settings, matches_exclusion, save_settings
from .tray import MenuEntry, Tray
from .win32 import ForegroundWindow, Win32Clipboard, Win32Keyboard, system_uses_light_theme

logger = logging.getLogger(__name__)


class ClientApp:
    def __init__(self, settings_path: Path | None = None) -> None:
        self._settings_path = settings_path
        self.settings, self._settings_hint = load_settings(settings_path)
        self._capturing = False
        self._dialog = None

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
        self.overlay = Overlay(self.root, self.ui, level_source=lambda: self.recorder.level)
        self.tray = Tray(self.menu_entries(), light=system_uses_light_theme())
        self.dictation = DictationController(
            recorder=self.recorder,
            devices=self.backend,
            directory=self.directory,
            engine=lambda: self.engine,
            inserter=Inserter(self.keyboard, Win32Clipboard()),
            overlay=self.overlay,
            foreground=self.foreground.info,
            microphone=lambda: self.settings.dictation_microphone,
            hotkey_text=lambda: self.settings.hotkey,
            notify=self.tray.notify,
        )
        self.machine = HotkeyMachine(
            parse_hotkey(self.settings.hotkey),
            clock=time.monotonic,
            schedule=thread_timer,
            on_start=self.dictation.start,
            on_stop=self.dictation.stop,
            on_latched=self.dictation.latched,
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
        self.tray.run_detached()
        if self._settings_hint:
            self.root.after(1500, lambda: self.tray.notify(self._settings_hint))
        try:
            self.root.mainloop()
        finally:
            self.hook.stop()
            self.tray.stop()
            self.engine.close()
        return 0

    def menu_entries(self) -> list[MenuEntry]:
        """Tray menu; further entries go before „Beenden“."""
        return [
            MenuEntry("Einstellungen", lambda: self.ui.call(self.open_settings), default=True),
            MenuEntry("Web-UI öffnen", lambda: webbrowser.open(self.engine.web_url)),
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
            load_devices=lambda: list_input_devices(self.directory, self.backend),
            dispatch=self.ui.call,
            on_save=self.apply_settings,
            on_capture=self._set_capturing,
            on_close=self._dialog_closed,
        )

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
            old, self.engine = self.engine, EngineClient(settings.engine_url)
            self.root.after(150_000, old.close)  # a running Diktat may still use it


def _enable_dpi_awareness() -> None:
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except (AttributeError, OSError):
        pass


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    return ClientApp().run()
