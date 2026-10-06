"""Session watcher: screen lock, session switch and suspend end a running Diktat.

A hidden top-level window in its own thread receives WM_WTSSESSION_CHANGE
(WTSRegisterSessionNotification) and WM_POWERBROADCAST; a message-only window
would not get the power broadcast. `dispatch` and `register` hold the logic
and are what the tests call; the window only feeds them.

Waking up from suspend arrives while the lock screen is still shown, so only
the return to the desktop (unlock, connect, logon) counts as "back".
At autostart the terminal services may not be ready yet; the registration is
then retried a few times by a window timer.
"""

from __future__ import annotations

import ctypes
import logging
import threading
from collections.abc import Callable
from ctypes import wintypes

logger = logging.getLogger(__name__)

WM_WTSSESSION_CHANGE = 0x02B1
WM_POWERBROADCAST = 0x0218
WM_TIMER = 0x0113
WM_QUIT = 0x0012
WTS_CONSOLE_CONNECT, WTS_CONSOLE_DISCONNECT = 0x1, 0x2
WTS_REMOTE_CONNECT, WTS_REMOTE_DISCONNECT = 0x3, 0x4
WTS_SESSION_LOGON, WTS_SESSION_LOGOFF = 0x5, 0x6
WTS_SESSION_LOCK, WTS_SESSION_UNLOCK = 0x7, 0x8
PBT_APMSUSPEND, PBT_APMRESUMESUSPEND, PBT_APMRESUMEAUTOMATIC = 0x4, 0x7, 0x12
NOTIFY_FOR_THIS_SESSION = 0
REGISTER_ATTEMPTS = 6
REGISTER_RETRY_MS = 5000
RETRY_TIMER = 1

ENDED = {
    WM_WTSSESSION_CHANGE: {WTS_SESSION_LOCK, WTS_SESSION_LOGOFF, WTS_CONSOLE_DISCONNECT, WTS_REMOTE_DISCONNECT},
    WM_POWERBROADCAST: {PBT_APMSUSPEND},
}
DESKTOP = {
    WM_WTSSESSION_CHANGE: {WTS_SESSION_UNLOCK, WTS_CONSOLE_CONNECT, WTS_REMOTE_CONNECT, WTS_SESSION_LOGON},
}
WOKE = {
    WM_POWERBROADCAST: {PBT_APMRESUMESUSPEND, PBT_APMRESUMEAUTOMATIC},
}

LRESULT = ctypes.c_ssize_t
WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)


class WNDCLASSEXW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.UINT), ("style", wintypes.UINT), ("lpfnWndProc", WNDPROC),
        ("cbClsExtra", ctypes.c_int), ("cbWndExtra", ctypes.c_int),
        ("hInstance", wintypes.HINSTANCE), ("hIcon", wintypes.HICON), ("hCursor", wintypes.HANDLE),
        ("hbrBackground", wintypes.HBRUSH), ("lpszMenuName", wintypes.LPCWSTR),
        ("lpszClassName", wintypes.LPCWSTR), ("hIconSm", wintypes.HICON),
    ]


class SessionWatcher:
    """Calls `on_ended` on lock, logoff, disconnect and suspend, `on_desktop` when
    the user is back at the desktop and `on_woke` after suspend.

    Callbacks run on the watcher thread and must return quickly (suspend
    allows about two seconds).
    """

    def __init__(
        self,
        on_ended: Callable[[], None],
        on_desktop: Callable[[], None],
        on_woke: Callable[[], None],
        register_session: Callable[[int], bool] | None = None,
    ) -> None:
        self._on_ended = on_ended
        self._on_desktop = on_desktop
        self._on_woke = on_woke
        self._register_session = register_session  # WTSRegisterSessionNotification unless given
        self._registered = False
        self._attempts = 0
        self._thread: threading.Thread | None = None
        self._thread_id: int | None = None
        self._ready = threading.Event()
        self._error: str | None = None
        self._proc = WNDPROC(self._window_proc)  # keep a reference for the window's lifetime
        # A window class keeps the WNDPROC it was registered with: one class per watcher.
        self._class_name = f"VoxaSessionWatcher{id(self):x}"

    def dispatch(self, message: int, wparam: int) -> None:
        if wparam in ENDED.get(message, ()):
            self._on_ended()
        elif wparam in DESKTOP.get(message, ()):
            self._on_desktop()
        elif wparam in WOKE.get(message, ()):
            self._on_woke()

    def register(self, hwnd: int) -> bool:
        """One registration attempt; True when done (registered or given up)."""
        if self._register_session(hwnd):
            self._registered = True
            return True
        self._attempts += 1
        if self._attempts < REGISTER_ATTEMPTS:
            return False
        logger.warning(
            "Sperrbildschirm-Erkennung nicht verfügbar nach %d Versuchen (Fehler %d)",
            self._attempts, ctypes.get_last_error(),
        )
        return True

    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, name="voxa-session", daemon=True)
        self._thread.start()
        self._ready.wait(5.0)
        if self._error:
            raise OSError(self._error)

    def stop(self) -> None:
        if self._thread_id is not None:
            ctypes.windll.user32.PostThreadMessageW(self._thread_id, WM_QUIT, 0, 0)
        if self._thread is not None:
            self._thread.join(2.0)

    def _run(self) -> None:
        try:
            hwnd = self._open()
        except Exception as exc:
            self._error = f"Sperrbildschirm-Erkennung nicht verfügbar: {exc}"
            self._ready.set()
            return
        self._ready.set()
        user32 = self._user32
        try:
            if not self.register(hwnd):
                user32.SetTimer(hwnd, RETRY_TIMER, REGISTER_RETRY_MS, None)
            message = wintypes.MSG()
            while user32.GetMessageW(ctypes.byref(message), None, 0, 0) > 0:
                user32.TranslateMessage(ctypes.byref(message))
                user32.DispatchMessageW(ctypes.byref(message))
        except Exception:
            logger.exception("Fehler in der Sperrbildschirm-Erkennung")
        finally:
            if self._registered:
                self._wtsapi32.WTSUnRegisterSessionNotification(hwnd)
            user32.DestroyWindow(hwnd)
            user32.UnregisterClassW(self._class_name, self._instance)
            self._thread_id = None

    def _open(self) -> int:
        """Create the hidden window in this thread; returns its handle."""
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32")
        wtsapi32 = ctypes.WinDLL("wtsapi32", use_last_error=True)
        user32.RegisterClassExW.argtypes = (ctypes.POINTER(WNDCLASSEXW),)
        user32.RegisterClassExW.restype = wintypes.ATOM
        user32.CreateWindowExW.argtypes = (
            wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD, ctypes.c_int,
            ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.HWND, wintypes.HMENU,
            wintypes.HINSTANCE, wintypes.LPVOID,
        )
        user32.CreateWindowExW.restype = wintypes.HWND
        user32.DestroyWindow.argtypes = (wintypes.HWND,)
        user32.UnregisterClassW.argtypes = (wintypes.LPCWSTR, wintypes.HINSTANCE)
        user32.DefWindowProcW.argtypes = (wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
        user32.DefWindowProcW.restype = LRESULT
        user32.SetTimer.argtypes = (wintypes.HWND, ctypes.c_size_t, wintypes.UINT, wintypes.LPVOID)
        user32.SetTimer.restype = ctypes.c_size_t
        user32.KillTimer.argtypes = (wintypes.HWND, ctypes.c_size_t)
        wtsapi32.WTSRegisterSessionNotification.argtypes = (wintypes.HWND, wintypes.DWORD)
        wtsapi32.WTSUnRegisterSessionNotification.argtypes = (wintypes.HWND,)
        kernel32.GetModuleHandleW.restype = wintypes.HMODULE
        self._user32, self._wtsapi32 = user32, wtsapi32
        if self._register_session is None:
            self._register_session = lambda hwnd: bool(
                wtsapi32.WTSRegisterSessionNotification(hwnd, NOTIFY_FOR_THIS_SESSION)
            )
        self._thread_id = kernel32.GetCurrentThreadId()
        self._instance = instance = kernel32.GetModuleHandleW(None)
        window_class = WNDCLASSEXW(
            cbSize=ctypes.sizeof(WNDCLASSEXW), lpfnWndProc=self._proc, hInstance=instance,
            lpszClassName=self._class_name,
        )
        user32.RegisterClassExW(ctypes.byref(window_class))
        hwnd = user32.CreateWindowExW(
            0, self._class_name, "VOXA", 0, 0, 0, 0, 0, None, None, instance, None
        )
        if not hwnd:
            self._thread_id = None
            error = ctypes.get_last_error()
            user32.UnregisterClassW(self._class_name, instance)
            raise OSError(f"Fenster nicht anlegbar (Fehler {error})")
        return hwnd

    def _window_proc(self, hwnd, message, wparam, lparam) -> int:
        try:
            if message == WM_TIMER and wparam == RETRY_TIMER:
                if self.register(hwnd):
                    self._user32.KillTimer(hwnd, RETRY_TIMER)
                return 0
            if message in (WM_WTSSESSION_CHANGE, WM_POWERBROADCAST):
                self.dispatch(message, wparam)
                if message == WM_POWERBROADCAST:
                    return 1
        except Exception:  # never break the message loop
            logger.exception("Fehler bei Sitzungswechsel")
        return self._user32.DefWindowProcW(hwnd, message, wparam, lparam)
