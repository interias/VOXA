"""Win32Clipboard with mocked user32/kernel32: no real clipboard is touched."""

from __future__ import annotations

import ctypes
import struct

import pytest

from voxa_client import win32
from voxa_client.win32 import CF_UNICODETEXT, ForegroundWindow, Win32Clipboard, integrity_level

HISTORY_FORMATS = {
    "ExcludeClipboardContentFromMonitorProcessing": 0xC001,
    "CanIncludeInClipboardHistory": 0xC002,
    "CanUploadToCloudClipboard": 0xC003,
}


class FakeKernel32:
    """GlobalAlloc hands out real buffers so memmove works."""

    def __init__(self):
        self.buffers: dict[int, ctypes.Array] = {}
        self.freed: list[int] = []

    def GlobalAlloc(self, flags, size):
        handle = len(self.buffers) + 1
        self.buffers[handle] = ctypes.create_string_buffer(max(size, 1))
        return handle

    def GlobalLock(self, handle):
        return ctypes.addressof(self.buffers[handle])

    def GlobalUnlock(self, handle):
        return True

    def GlobalFree(self, handle):
        self.freed.append(handle)
        return None

    def data(self, handle) -> bytes:
        return self.buffers[handle].raw


class FakeUser32:
    def __init__(self, empty_ok=True):
        self.empty_ok = empty_ok
        self.set: dict[int, int] = {}
        self.open = False
        self.seq = 7

    def OpenClipboard(self, hwnd):
        self.open = True
        return True

    def CloseClipboard(self):
        self.open = False
        return True

    def EmptyClipboard(self):
        return self.empty_ok

    def SetClipboardData(self, fmt, handle):
        assert self.open
        self.set[fmt] = handle
        return handle

    def RegisterClipboardFormatW(self, name):
        return HISTORY_FORMATS[name]

    def GetClipboardSequenceNumber(self):
        return self.seq

    def CountClipboardFormats(self):
        return len(self.set)


def make(empty_ok=True):
    clipboard = Win32Clipboard.__new__(Win32Clipboard)
    clipboard._user32 = FakeUser32(empty_ok)
    clipboard._kernel32 = FakeKernel32()
    return clipboard


def test_set_text_keeps_diktat_out_of_history_and_cloud():
    clipboard = make()
    assert clipboard.set_text("Geheimes Diktat") == 7
    user32, kernel32 = clipboard._user32, clipboard._kernel32
    assert set(user32.set) == {CF_UNICODETEXT, *HISTORY_FORMATS.values()}
    text = kernel32.data(user32.set[CF_UNICODETEXT]).decode("utf-16-le").rstrip("\0")
    assert text == "Geheimes Diktat"
    for name in ("CanIncludeInClipboardHistory", "CanUploadToCloudClipboard"):
        assert struct.unpack("<I", kernel32.data(user32.set[HISTORY_FORMATS[name]])[:4]) == (0,)
    assert not user32.open and kernel32.freed == []


def test_failed_empty_clipboard_raises_and_frees_memory():
    clipboard = make(empty_ok=False)
    with pytest.raises(OSError):
        clipboard.set_text("Diktat")
    assert clipboard._user32.set == {}
    assert sorted(clipboard._kernel32.freed) == sorted(clipboard._kernel32.buffers)
    assert not clipboard._user32.open


def test_has_data_counts_any_format():
    clipboard = make()
    assert clipboard.has_data() is False
    clipboard._user32.set[2] = 1  # CF_BITMAP: an image, no text
    assert clipboard.has_data() is True


class WindowUser32:
    def __init__(self, hwnd=0x1001, pid=4242):
        self.hwnd, self.pid = hwnd, pid

    def GetForegroundWindow(self):
        return self.hwnd

    def GetWindowThreadProcessId(self, hwnd, pid_ref):
        pid_ref._obj.value = self.pid
        return 1


class ProcessKernel32:
    def __init__(self, opens=True):
        self.opens = opens
        self.closed: list = []

    def OpenProcess(self, access, inherit, pid):
        return 0x500 if self.opens else 0

    def CloseHandle(self, handle):
        self.closed.append(handle)

    def GetCurrentProcess(self):
        return -1


def foreground(levels, hwnd=0x1001, opens=True, monkeypatch=None):
    window = ForegroundWindow.__new__(ForegroundWindow)
    window._user32 = WindowUser32(hwnd)
    window._kernel32 = ProcessKernel32(opens)
    window._advapi32 = None
    monkeypatch.setattr(win32, "integrity_level", lambda process, advapi32, kernel32: levels[process])
    return window


@pytest.mark.parametrize("target, own, elevated", [
    (0x3000, 0x2000, True),  # admin window, VOXA at medium
    (0x2000, 0x2000, False),
    (0x3000, 0x3000, False),  # VOXA itself runs as administrator
    (0x1000, 0x2000, False),
    (None, 0x2000, False),  # level not readable: no false alarm
    (0x3000, None, False),
])
def test_elevated_compares_the_integrity_levels(monkeypatch, target, own, elevated):
    window = foreground({0x500: target, -1: own}, monkeypatch=monkeypatch)
    assert window.elevated() is elevated
    assert window._kernel32.closed == [0x500]


def test_elevated_without_window_or_process_access_is_false(monkeypatch):
    assert foreground({}, hwnd=0, monkeypatch=monkeypatch).elevated() is False
    assert foreground({}, opens=False, monkeypatch=monkeypatch).elevated() is False


def test_integrity_level_of_the_own_process_is_readable():
    """Read-only call on this test process: at least medium, at most system."""
    kernel32 = win32._kernel32()
    level = integrity_level(kernel32.GetCurrentProcess(), win32._advapi32(), kernel32)
    assert level is not None and 0x2000 <= level <= 0x4000
