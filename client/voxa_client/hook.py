"""Low-level keyboard hook (WH_KEYBOARD_LL) feeding the hotkey state machine.

Runs in its own thread with a message loop. Events the client injected itself
carry `INJECTED_MARKER` in dwExtraInfo and are passed on untouched.
"""

from __future__ import annotations

import ctypes
import logging
import threading
from collections.abc import Callable
from ctypes import wintypes

from .win32 import INJECTED_MARKER, ULONG_PTR

logger = logging.getLogger(__name__)

WH_KEYBOARD_LL = 13
WM_KEYDOWN = 0x0100
WM_KEYUP = 0x0101
WM_SYSKEYDOWN = 0x0104
WM_SYSKEYUP = 0x0105
WM_QUIT = 0x0012
LRESULT = ctypes.c_ssize_t


class KBDLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [
        ("vkCode", wintypes.DWORD), ("scanCode", wintypes.DWORD), ("flags", wintypes.DWORD),
        ("time", wintypes.DWORD), ("dwExtraInfo", ULONG_PTR),
    ]


HOOKPROC = ctypes.WINFUNCTYPE(LRESULT, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)


class KeyboardHook:
    """Installs the hook in a dedicated thread; `handler(vk, down) -> swallow`."""

    def __init__(self, handler: Callable[[int, bool], bool]) -> None:
        self._handler = handler
        self._thread: threading.Thread | None = None
        self._thread_id: int | None = None
        self._ready = threading.Event()
        self._error: str | None = None
        self._proc = HOOKPROC(self._callback)  # keep a reference for the hook's lifetime
        self._user32 = ctypes.WinDLL("user32", use_last_error=True)
        self._user32.SetWindowsHookExW.argtypes = (
            ctypes.c_int, HOOKPROC, wintypes.HINSTANCE, wintypes.DWORD
        )
        self._user32.SetWindowsHookExW.restype = wintypes.HHOOK
        self._user32.CallNextHookEx.argtypes = (
            wintypes.HHOOK, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM
        )
        self._user32.CallNextHookEx.restype = LRESULT
        self._user32.UnhookWindowsHookEx.argtypes = (wintypes.HHOOK,)
        self._user32.PostThreadMessageW.argtypes = (
            wintypes.DWORD, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM
        )

    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, name="voxa-hook", daemon=True)
        self._thread.start()
        self._ready.wait(5.0)
        if self._error:
            raise OSError(self._error)

    def stop(self) -> None:
        if self._thread_id is not None:
            self._user32.PostThreadMessageW(self._thread_id, WM_QUIT, 0, 0)
        if self._thread is not None:
            self._thread.join(2.0)

    def _run(self) -> None:
        kernel32 = ctypes.WinDLL("kernel32")
        kernel32.GetModuleHandleW.restype = wintypes.HMODULE
        self._thread_id = kernel32.GetCurrentThreadId()
        hook = self._user32.SetWindowsHookExW(
            WH_KEYBOARD_LL, self._proc, kernel32.GetModuleHandleW(None), 0
        )
        if not hook:
            self._error = f"Tastaturhook nicht installierbar (Fehler {ctypes.get_last_error()})"
            self._ready.set()
            return
        self._ready.set()
        try:
            message = wintypes.MSG()
            while self._user32.GetMessageW(ctypes.byref(message), None, 0, 0) > 0:
                self._user32.TranslateMessage(ctypes.byref(message))
                self._user32.DispatchMessageW(ctypes.byref(message))
        finally:
            self._user32.UnhookWindowsHookEx(hook)
            self._thread_id = None

    def _callback(self, code: int, wparam: int, lparam: int) -> int:
        if code == 0:
            try:
                event = KBDLLHOOKSTRUCT.from_address(lparam)
                if event.dwExtraInfo != INJECTED_MARKER and wparam in (
                    WM_KEYDOWN, WM_KEYUP, WM_SYSKEYDOWN, WM_SYSKEYUP
                ):
                    down = wparam in (WM_KEYDOWN, WM_SYSKEYDOWN)
                    if self._handler(event.vkCode, down):
                        return 1
            except Exception:  # never break the user's keyboard
                logger.exception("Fehler im Tastaturhook")
        return self._user32.CallNextHookEx(None, code, wparam, lparam)
