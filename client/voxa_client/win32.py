"""Win32 access via ctypes: keyboard input, clipboard, foreground window, theme.

Kept small and free of logic so tests can replace each class with a fake.
"""

from __future__ import annotations

import ctypes
import os
import time
from ctypes import wintypes

from .hotkey import EXTENDED_VKS

# Marks input the client sends itself, so its own hook lets it through (ADR 0003).
INJECTED_MARKER = 0x564F5841  # "VOXA"

INPUT_KEYBOARD = 1
KEYEVENTF_EXTENDEDKEY = 0x0001
KEYEVENTF_KEYUP = 0x0002
CF_UNICODETEXT = 13
GMEM_MOVEABLE = 0x0002
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
TOKEN_QUERY = 0x0008
TOKEN_INTEGRITY_LEVEL = 25  # TOKEN_INFORMATION_CLASS.TokenIntegrityLevel
MODIFIER_POLL_VKS = (0x10, 0x11, 0x12, 0x5B, 0x5C)  # Shift, Ctrl, Alt, LWin, RWin
MODIFIER_STATE_VKS = {"ctrl": (0x11,), "shift": (0x10,), "alt": (0x12,), "win": (0x5B, 0x5C)}
# A Diktat must not stay in the Win+V history or reach the cloud clipboard.
HISTORY_EXCLUSION_FORMATS = (
    ("ExcludeClipboardContentFromMonitorProcessing", 0),
    ("CanIncludeInClipboardHistory", 0),
    ("CanUploadToCloudClipboard", 0),
)

ULONG_PTR = ctypes.c_size_t


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wintypes.WORD), ("wScan", wintypes.WORD), ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD), ("dwExtraInfo", ULONG_PTR),
    ]


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", wintypes.LONG), ("dy", wintypes.LONG), ("mouseData", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD), ("dwExtraInfo", ULONG_PTR),
    ]


class _INPUT_UNION(ctypes.Union):
    _fields_ = [("ki", KEYBDINPUT), ("mi", MOUSEINPUT)]


class INPUT(ctypes.Structure):
    _fields_ = [("type", wintypes.DWORD), ("union", _INPUT_UNION)]


def _user32():
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.SendInput.argtypes = (wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int)
    user32.SendInput.restype = wintypes.UINT
    user32.MapVirtualKeyW.argtypes = (wintypes.UINT, wintypes.UINT)
    user32.MapVirtualKeyW.restype = wintypes.UINT
    user32.GetAsyncKeyState.argtypes = (ctypes.c_int,)
    user32.GetAsyncKeyState.restype = ctypes.c_short
    user32.OpenClipboard.argtypes = (wintypes.HWND,)
    user32.OpenClipboard.restype = wintypes.BOOL
    user32.CloseClipboard.restype = wintypes.BOOL
    user32.EmptyClipboard.restype = wintypes.BOOL
    user32.GetClipboardData.argtypes = (wintypes.UINT,)
    user32.GetClipboardData.restype = wintypes.HANDLE
    user32.SetClipboardData.argtypes = (wintypes.UINT, wintypes.HANDLE)
    user32.SetClipboardData.restype = wintypes.HANDLE
    user32.IsClipboardFormatAvailable.argtypes = (wintypes.UINT,)
    user32.IsClipboardFormatAvailable.restype = wintypes.BOOL
    user32.GetClipboardSequenceNumber.restype = wintypes.DWORD
    user32.CountClipboardFormats.restype = ctypes.c_int
    user32.RegisterClipboardFormatW.argtypes = (wintypes.LPCWSTR,)
    user32.RegisterClipboardFormatW.restype = wintypes.UINT
    user32.GetForegroundWindow.restype = wintypes.HWND
    user32.GetWindowTextLengthW.argtypes = (wintypes.HWND,)
    user32.GetWindowTextW.argtypes = (wintypes.HWND, wintypes.LPWSTR, ctypes.c_int)
    user32.GetWindowThreadProcessId.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.DWORD))
    user32.GetWindowThreadProcessId.restype = wintypes.DWORD
    return user32


def _kernel32():
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.GlobalAlloc.argtypes = (wintypes.UINT, ctypes.c_size_t)
    kernel32.GlobalAlloc.restype = wintypes.HGLOBAL
    kernel32.GlobalLock.argtypes = (wintypes.HGLOBAL,)
    kernel32.GlobalLock.restype = wintypes.LPVOID
    kernel32.GlobalUnlock.argtypes = (wintypes.HGLOBAL,)
    kernel32.GlobalFree.argtypes = (wintypes.HGLOBAL,)
    kernel32.GlobalFree.restype = wintypes.HGLOBAL
    kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
    kernel32.QueryFullProcessImageNameW.argtypes = (
        wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)
    )
    kernel32.GetCurrentProcess.restype = wintypes.HANDLE
    return kernel32


def _advapi32():
    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
    advapi32.OpenProcessToken.argtypes = (
        wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)
    )
    advapi32.OpenProcessToken.restype = wintypes.BOOL
    advapi32.GetTokenInformation.argtypes = (
        wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
    )
    advapi32.GetTokenInformation.restype = wintypes.BOOL
    advapi32.GetSidSubAuthorityCount.argtypes = (ctypes.c_void_p,)
    advapi32.GetSidSubAuthorityCount.restype = ctypes.POINTER(ctypes.c_ubyte)
    advapi32.GetSidSubAuthority.argtypes = (ctypes.c_void_p, wintypes.DWORD)
    advapi32.GetSidSubAuthority.restype = ctypes.POINTER(wintypes.DWORD)
    return advapi32


class Win32Keyboard:
    """SendInput with the VOXA marker and the physical modifier state."""

    def __init__(self) -> None:
        self._user32 = _user32()

    def send(self, events: list[tuple[int, bool]]) -> None:
        inputs = (INPUT * len(events))()
        for slot, (vk, down) in zip(inputs, events):
            flags = 0 if down else KEYEVENTF_KEYUP
            if vk in EXTENDED_VKS:
                flags |= KEYEVENTF_EXTENDEDKEY
            slot.type = INPUT_KEYBOARD
            slot.union.ki = KEYBDINPUT(
                wVk=vk, wScan=self._user32.MapVirtualKeyW(vk, 0), dwFlags=flags,
                time=0, dwExtraInfo=INJECTED_MARKER,
            )
        sent = self._user32.SendInput(len(events), inputs, ctypes.sizeof(INPUT))
        if sent != len(events):
            raise OSError(ctypes.get_last_error(), "SendInput blockiert")

    def modifiers_down(self) -> bool:
        return any(self._user32.GetAsyncKeyState(vk) & 0x8000 for vk in MODIFIER_POLL_VKS)

    def held_modifiers(self) -> frozenset[str]:
        """Modifiers physically down now (the hotkey machine drops lost key-ups with it)."""
        return frozenset(
            name for name, vks in MODIFIER_STATE_VKS.items()
            if any(self._user32.GetAsyncKeyState(vk) & 0x8000 for vk in vks)
        )


class Win32Clipboard:
    """Unicode text on the clipboard; other formats are not read."""

    def __init__(self) -> None:
        self._user32 = _user32()
        self._kernel32 = _kernel32()

    def _open(self) -> None:
        for _ in range(20):  # another process may hold the clipboard briefly
            if self._user32.OpenClipboard(None):
                return
            time.sleep(0.02)
        raise OSError("Zwischenablage ist belegt")

    def sequence(self) -> int:
        return self._user32.GetClipboardSequenceNumber()

    def has_data(self) -> bool:
        """True when the clipboard holds anything (text or other formats)."""
        return self._user32.CountClipboardFormats() > 0

    def get_text(self) -> str | None:
        self._open()
        try:
            if not self._user32.IsClipboardFormatAvailable(CF_UNICODETEXT):
                return None
            handle = self._user32.GetClipboardData(CF_UNICODETEXT)
            if not handle:
                return None
            pointer = self._kernel32.GlobalLock(handle)
            try:
                return ctypes.wstring_at(pointer)
            finally:
                self._kernel32.GlobalUnlock(handle)
        finally:
            self._user32.CloseClipboard()

    def _global(self, data) -> int:
        size = ctypes.sizeof(data)
        handle = self._kernel32.GlobalAlloc(GMEM_MOVEABLE, size)
        if not handle:
            raise OSError("Speicher für die Zwischenablage fehlt")
        pointer = self._kernel32.GlobalLock(handle)
        ctypes.memmove(pointer, ctypes.addressof(data), size)
        self._kernel32.GlobalUnlock(handle)
        return handle

    def set_text(self, text: str) -> int:
        """Text plus the markers that keep it out of Win+V history and cloud clipboard."""
        entries = [(CF_UNICODETEXT, self._global(ctypes.create_unicode_buffer(text)))]
        try:
            for name, value in HISTORY_EXCLUSION_FORMATS:
                fmt = self._user32.RegisterClipboardFormatW(name)
                if fmt:
                    entries.append((fmt, self._global(wintypes.DWORD(value))))
            self._open()
        except OSError:
            for _fmt, handle in entries:
                self._kernel32.GlobalFree(handle)
            raise
        try:
            if not self._user32.EmptyClipboard():
                raise OSError("Zwischenablage nicht leerbar")
            while entries:
                fmt, handle = entries[0]
                if not self._user32.SetClipboardData(fmt, handle):
                    raise OSError("Zwischenablage nicht beschreibbar")
                entries.pop(0)  # owned by the system now
        finally:
            for _fmt, handle in entries:
                self._kernel32.GlobalFree(handle)
            self._user32.CloseClipboard()
        return self.sequence()


def integrity_level(process, advapi32, kernel32) -> int | None:
    """Mandatory integrity RID of a process (0x2000 medium, 0x3000 high), None if unreadable."""
    token = wintypes.HANDLE()
    if not advapi32.OpenProcessToken(process, TOKEN_QUERY, ctypes.byref(token)):
        return None
    try:
        buffer = ctypes.create_string_buffer(64)  # TOKEN_MANDATORY_LABEL plus the SID
        size = wintypes.DWORD()
        if not advapi32.GetTokenInformation(
            token, TOKEN_INTEGRITY_LEVEL, buffer, ctypes.sizeof(buffer), ctypes.byref(size)
        ):
            return None
        sid = ctypes.c_void_p.from_buffer(buffer).value  # Label.Sid
        count = advapi32.GetSidSubAuthorityCount(sid)[0]
        if not count:
            return None
        return advapi32.GetSidSubAuthority(sid, count - 1)[0]
    finally:
        kernel32.CloseHandle(token)


class ForegroundWindow:
    """Process name, title and integrity level of the foreground window."""

    def __init__(self) -> None:
        self._user32 = _user32()
        self._kernel32 = _kernel32()
        self._advapi32 = _advapi32()

    def info(self) -> tuple[str, str]:
        hwnd = self._user32.GetForegroundWindow()
        if not hwnd:
            return "", ""
        length = self._user32.GetWindowTextLengthW(hwnd)
        title = ctypes.create_unicode_buffer(length + 1)
        self._user32.GetWindowTextW(hwnd, title, length + 1)
        pid = wintypes.DWORD()
        self._user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        return self._process_name(pid.value), title.value

    def handle(self) -> int:
        """HWND of the foreground window (0 if none), to recognise the Diktat's target."""
        return self._user32.GetForegroundWindow() or 0

    def elevated(self) -> bool:
        """True when the foreground window runs at a higher integrity level than VOXA.

        Such a window drops simulated input (UIPI). When a level cannot be read,
        the answer is False: better a normal insert attempt than a false alarm.
        """
        hwnd = self._user32.GetForegroundWindow()
        if not hwnd:
            return False
        pid = wintypes.DWORD()
        self._user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        handle = self._kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid.value)
        if not handle:
            return False
        try:
            target = integrity_level(handle, self._advapi32, self._kernel32)
        finally:
            self._kernel32.CloseHandle(handle)
        own = integrity_level(self._kernel32.GetCurrentProcess(), self._advapi32, self._kernel32)
        return target is not None and own is not None and target > own

    def _process_name(self, pid: int) -> str:
        handle = self._kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not handle:
            return ""
        try:
            size = wintypes.DWORD(1024)
            buffer = ctypes.create_unicode_buffer(size.value)
            if not self._kernel32.QueryFullProcessImageNameW(handle, 0, buffer, ctypes.byref(size)):
                return ""
            return os.path.basename(buffer.value)
        finally:
            self._kernel32.CloseHandle(handle)


def apps_use_light_theme() -> bool:
    """Windows setting for apps (light/dark); light when unreadable."""
    return _personalize_flag("AppsUseLightTheme")


def system_uses_light_theme() -> bool:
    """Windows setting for the taskbar and tray."""
    return _personalize_flag("SystemUsesLightTheme")


def _personalize_flag(name: str) -> bool:
    try:
        import winreg

        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize",
        ) as key:
            return bool(winreg.QueryValueEx(key, name)[0])
    except OSError:
        return True


# -- processes (Besprechungs-App) ----------------------------------------------

TH32CS_SNAPPROCESS = 0x00000002
INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value


class PROCESSENTRY32W(ctypes.Structure):
    _fields_ = [
        ("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD),
        ("th32ProcessID", wintypes.DWORD), ("th32DefaultHeapID", ULONG_PTR),
        ("th32ModuleID", wintypes.DWORD), ("cntThreads", wintypes.DWORD),
        ("th32ParentProcessID", wintypes.DWORD), ("pcPriClassBase", wintypes.LONG),
        ("dwFlags", wintypes.DWORD), ("szExeFile", wintypes.WCHAR * 260),
    ]


def list_processes() -> list[tuple[int, int, str]]:
    """(pid, parent pid, exe name) of all processes; empty when the snapshot fails."""
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateToolhelp32Snapshot.argtypes = (wintypes.DWORD, wintypes.DWORD)
    kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    kernel32.Process32FirstW.argtypes = (wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W))
    kernel32.Process32NextW.argtypes = (wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W))
    kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
    snapshot = kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    if not snapshot or snapshot == INVALID_HANDLE_VALUE:
        return []
    result: list[tuple[int, int, str]] = []
    try:
        entry = PROCESSENTRY32W()
        entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
        more = kernel32.Process32FirstW(snapshot, ctypes.byref(entry))
        while more:
            result.append((entry.th32ProcessID, entry.th32ParentProcessID, entry.szExeFile))
            more = kernel32.Process32NextW(snapshot, ctypes.byref(entry))
    finally:
        kernel32.CloseHandle(snapshot)
    return result


# -- single instance -------------------------------------------------------------

ERROR_ALREADY_EXISTS = 183
MB_ICONINFORMATION = 0x00000040
MB_SETFOREGROUND = 0x00010000
_instance_mutexes: list[int] = []  # held until the process ends


def claim_single_instance(name: str) -> bool:
    """Take the named mutex; False when another process (or an earlier call) holds it."""
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateMutexW.argtypes = (wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR)
    kernel32.CreateMutexW.restype = wintypes.HANDLE
    kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
    handle = kernel32.CreateMutexW(None, False, name)
    if not handle:
        return True  # no mutex, no guard: better a second instance than none
    if ctypes.get_last_error() == ERROR_ALREADY_EXISTS:
        kernel32.CloseHandle(handle)
        return False
    _instance_mutexes.append(handle)
    return True


def show_message(text: str) -> None:
    """Small Windows message box; blocks only the calling thread."""
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.MessageBoxW.argtypes = (wintypes.HWND, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.UINT)
    user32.MessageBoxW(None, text, "VOXA", MB_ICONINFORMATION | MB_SETFOREGROUND)
