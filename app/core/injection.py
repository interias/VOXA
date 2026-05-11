from __future__ import annotations

import ctypes
import subprocess
import time

try:
    import winsound
except ImportError:
    winsound = None  # type: ignore[misc, assignment]


CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
INPUT_KEYBOARD = 1
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_UNICODE = 0x0004
MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_NOREPEAT = 0x4000
MOD_SHIFT = 0x0004
SW_RESTORE = 9
VK_CONTROL = 0x11
VK_MENU = 0x12
VK_SHIFT = 0x10
VK_SPACE = 0x20
VK_V = 0x56


class POINT(ctypes.Structure):
    _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]


class MSG(ctypes.Structure):
    _fields_ = [
        ("hwnd", ctypes.c_void_p),
        ("message", ctypes.c_uint),
        ("wParam", ctypes.c_size_t),
        ("lParam", ctypes.c_ssize_t),
        ("time", ctypes.c_uint),
        ("pt", POINT),
        ("lPrivate", ctypes.c_uint),
    ]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", ctypes.c_ushort),
        ("wScan", ctypes.c_ushort),
        ("dwFlags", ctypes.c_uint),
        ("time", ctypes.c_uint),
        ("dwExtraInfo", ctypes.c_void_p),
    ]


class INPUT_UNION(ctypes.Union):
    _fields_ = [("ki", KEYBDINPUT)]


class INPUT(ctypes.Structure):
    _fields_ = [("type", ctypes.c_uint), ("union", INPUT_UNION)]


def set_clipboard_text(text: str) -> None:
    result = subprocess.run(
        ["clip.exe"],
        input=text,
        text=True,
        capture_output=True,
        check=False,
        creationflags=CREATE_NO_WINDOW,
    )
    if result.returncode != 0:
        combined_output = "\n".join(
            part for part in (result.stdout, result.stderr) if part.strip()
        )
        raise RuntimeError(
            f"Zwischenablage konnte nicht gesetzt werden: {combined_output.strip()}"
        )


def play_sound(event: str) -> None:
    if winsound is None:
        return
    # Softer, shorter cues so the app feels less abrupt in daily use.
    sequences = {
        "start": [(587, 45), (698, 55)],
        "stop": [(698, 40), (587, 55)],
        "transcribing": [(740, 24), (831, 28)],
        "done": [(659, 40), (784, 45), (988, 60)],
        "error": [(494, 55), (415, 75)],
    }
    sequence = sequences.get(event, [])
    for frequency, duration in sequence:
        winsound.Beep(frequency, duration)
        time.sleep(0.02)


def _keyboard_input(vk: int, *, key_up: bool = False) -> INPUT:
    flags = KEYEVENTF_KEYUP if key_up else 0
    return INPUT(
        type=INPUT_KEYBOARD,
        union=INPUT_UNION(ki=KEYBDINPUT(wVk=vk, dwFlags=flags)),
    )


def release_hotkey_modifiers() -> None:
    user32 = ctypes.windll.user32
    keys_to_release = [VK_SPACE, VK_SHIFT, VK_MENU, VK_CONTROL]
    inputs = []

    for vk in keys_to_release:
        if user32.GetAsyncKeyState(vk) & 0x8000:
            inputs.append(_keyboard_input(vk, key_up=True))

    if not inputs:
        return

    input_array = (INPUT * len(inputs))(*inputs)
    sent = user32.SendInput(len(inputs), input_array, ctypes.sizeof(INPUT))
    if sent != len(inputs):
        raise RuntimeError("Hotkey-Zustand konnte nicht sauber zurueckgesetzt werden.")


def get_foreground_window_handle() -> int | None:
    hwnd = ctypes.windll.user32.GetForegroundWindow()
    return int(hwnd) if hwnd else None


def activate_window(hwnd: int | None) -> None:
    if not hwnd:
        return

    user32 = ctypes.windll.user32
    hwnd_value = ctypes.c_void_p(hwnd)

    if user32.IsIconic(hwnd_value):
        user32.ShowWindow(hwnd_value, SW_RESTORE)

    user32.SetForegroundWindow(hwnd_value)
    user32.SetActiveWindow(hwnd_value)
    user32.SetFocus(hwnd_value)
    time.sleep(0.05)


def send_ctrl_v_via_sendinput() -> None:
    user32 = ctypes.windll.user32
    release_hotkey_modifiers()
    time.sleep(0.08)

    inputs = (INPUT * 4)(
        _keyboard_input(VK_CONTROL),
        _keyboard_input(VK_V),
        _keyboard_input(VK_V, key_up=True),
        _keyboard_input(VK_CONTROL, key_up=True),
    )
    sent = user32.SendInput(len(inputs), inputs, ctypes.sizeof(INPUT))
    if sent != len(inputs):
        raise RuntimeError("Einfügen per Tastendruck ist fehlgeschlagen.")


def send_ctrl_v_via_wscript() -> None:
    result = subprocess.run(
        [
            "powershell",
            "-NoProfile",
            "-Command",
            "$wshell = New-Object -ComObject WScript.Shell; $wshell.SendKeys('^v')",
        ],
        text=True,
        capture_output=True,
        check=False,
        creationflags=CREATE_NO_WINDOW,
    )
    if result.returncode != 0:
        combined_output = "\n".join(
            part for part in (result.stdout, result.stderr) if part.strip()
        )
        raise RuntimeError(
            f"Einfügen per WScript.SendKeys ist fehlgeschlagen: {combined_output.strip()}"
        )


def paste_clipboard(target_hwnd: int | None = None) -> None:
    activate_window(target_hwnd)
    release_hotkey_modifiers()
    time.sleep(0.12)

    try:
        send_ctrl_v_via_sendinput()
    except RuntimeError:
        time.sleep(0.1)
        send_ctrl_v_via_wscript()


def type_text_unicode(text: str, target_hwnd: int | None = None) -> None:
    if not text:
        return

    user32 = ctypes.windll.user32
    activate_window(target_hwnd)
    release_hotkey_modifiers()
    time.sleep(0.08)

    inputs = []
    for char in text:
        code_unit = ord(char)
        inputs.append(
            INPUT(
                type=INPUT_KEYBOARD,
                union=INPUT_UNION(
                    ki=KEYBDINPUT(wScan=code_unit, dwFlags=KEYEVENTF_UNICODE)
                ),
            )
        )
        inputs.append(
            INPUT(
                type=INPUT_KEYBOARD,
                union=INPUT_UNION(
                    ki=KEYBDINPUT(
                        wScan=code_unit,
                        dwFlags=KEYEVENTF_UNICODE | KEYEVENTF_KEYUP,
                    )
                ),
            )
        )

    if not inputs:
        return

    input_array = (INPUT * len(inputs))(*inputs)
    sent = user32.SendInput(len(inputs), input_array, ctypes.sizeof(INPUT))
    if sent != len(inputs):
        raise RuntimeError("Direktes Tippen des Textes ist fehlgeschlagen.")
