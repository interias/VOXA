"""Win32Clipboard with mocked user32/kernel32: no real clipboard is touched."""

from __future__ import annotations

import ctypes
import struct

import pytest

from voxa_client.win32 import CF_UNICODETEXT, Win32Clipboard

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
