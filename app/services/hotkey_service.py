from __future__ import annotations

import ctypes
import logging
import os
import threading
import time
from dataclasses import dataclass

from app.core import (
    DictationConfig,
    MOD_CONTROL,
    MOD_NOREPEAT,
    MOD_SHIFT,
    MSG,
    play_sound,
)
from app.services.agent_service import AgentService


WM_HOTKEY = 0x0312
WM_QUIT = 0x0012
logger = logging.getLogger(__name__)


class HotkeyRegistrationError(RuntimeError):
    pass


@dataclass(frozen=True, slots=True)
class HotkeyConfig:
    modifiers: int = MOD_CONTROL | MOD_SHIFT | MOD_NOREPEAT
    virtual_key: int = 0x20
    hotkey_id: int = 1
    paste_after_transcription: bool = True


class HotkeyService:
    def __init__(
        self,
        config: DictationConfig,
        *,
        agent_service: AgentService | None = None,
    ) -> None:
        self._agent = agent_service
        if self._agent is None:
            raise ValueError("HotkeyService benötigt eine AgentService-Instanz.")
        self._running = threading.Event()
        self._started = threading.Event()
        self._thread_id: int | None = None
        self._startup_error: Exception | None = None
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self._thread is not None:
            return
        self._startup_error = None
        self._started.clear()
        self._running.set()
        self._thread = threading.Thread(target=self._run_loop, name="voxa-hotkey", daemon=True)
        self._thread.start()
        self._started.wait(timeout=5.0)
        if self._startup_error is not None:
            error = self._startup_error
            self._startup_error = None
            self._running.clear()
            self._thread.join(timeout=1.0)
            self._thread = None
            raise error

    def stop(self) -> None:
        self._running.clear()
        if self._thread_id is not None and os.name == "nt":
            ctypes.windll.user32.PostThreadMessageW(self._thread_id, WM_QUIT, 0, 0)
        self._agent.shutdown()

    def join(self, timeout: float | None = None) -> None:
        if self._thread is not None:
            self._thread.join(timeout)

    def snapshot(self):
        return self._agent.snapshot()

    def _run_loop(self) -> None:
        if os.name != "nt":
            self._started.set()
            return

        hotkey = HotkeyConfig()
        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        self._thread_id = kernel32.GetCurrentThreadId()

        if not user32.RegisterHotKey(None, hotkey.hotkey_id, hotkey.modifiers, hotkey.virtual_key):
            self._startup_error = HotkeyRegistrationError(
                "Globaler Hotkey konnte nicht registriert werden. Pruefe, ob Ctrl+Shift+Space bereits belegt ist."
            )
            self._thread_id = None
            self._started.set()
            return

        self._started.set()

        try:
            message = MSG()
            while self._running.is_set():
                result = user32.GetMessageW(ctypes.byref(message), None, 0, 0)
                if result == -1:
                    raise RuntimeError("Windows-Nachrichtenschleife ist fehlgeschlagen.")
                if result == 0:
                    break
                if message.message == WM_HOTKEY and message.wParam == hotkey.hotkey_id:
                    try:
                        self._agent.toggle()
                    except Exception as exc:
                        logger.error("Hotkey-Aktion fehlgeschlagen: %s", exc)
                        play_sound("error")
        finally:
            user32.UnregisterHotKey(None, hotkey.hotkey_id)
            self._thread_id = None
