from __future__ import annotations

import ctypes
import math
import os
import sys
import threading
import time


WINDOW_WIDTH = 360
WINDOW_HEIGHT = 96
WINDOW_TOP_OFFSET = 34
WINDOW_BOTTOM_OFFSET = 76
WINDOW_BG = "#050914"
PANEL_BG = "#0b1220"

GWL_EXSTYLE = -20
WS_EX_LAYERED = 0x00080000
WS_EX_NOACTIVATE = 0x08000000
WS_EX_TOOLWINDOW = 0x00000080


class RecordingOverlayWindow:
    def __init__(self, root, tk) -> None:
        self._root = root
        self._started_at = time.monotonic()
        self._canvas = tk.Canvas(
            root,
            width=WINDOW_WIDTH,
            height=WINDOW_HEIGHT,
            bg=WINDOW_BG,
            highlightthickness=0,
            bd=0,
        )
        self._canvas.pack(fill="both", expand=True)
        self._draw()

    def _draw(self) -> None:
        elapsed = time.monotonic() - self._started_at
        canvas = self._canvas
        canvas.delete("all")

        _rounded_rect(canvas, 4, 6, WINDOW_WIDTH - 4, WINDOW_HEIGHT - 6, 26, fill=PANEL_BG)
        _rounded_rect(
            canvas,
            5,
            7,
            WINDOW_WIDTH - 5,
            WINDOW_HEIGHT - 7,
            25,
            fill="",
            outline="#1d4ed8",
            width=1,
        )
        canvas.create_line(24, 11, WINDOW_WIDTH - 24, 11, fill="#155e75", width=1)

        mic_x = 52
        mic_y = 48
        pulse = (math.sin(elapsed * 4.4) + 1.0) / 2.0
        ring_radius = 25 + pulse * 8
        ring_color = _blend("#0891b2", "#ef4444", pulse)
        canvas.create_oval(
            mic_x - ring_radius,
            mic_y - ring_radius,
            mic_x + ring_radius,
            mic_y + ring_radius,
            outline=ring_color,
            width=2,
        )
        canvas.create_oval(
            mic_x - 23,
            mic_y - 23,
            mic_x + 23,
            mic_y + 23,
            fill="#111827",
            outline="#334155",
            width=2,
        )

        _draw_microphone(canvas, mic_x, mic_y)
        _draw_labels(canvas, elapsed)
        _draw_waveform(canvas, elapsed)

        self._root.after(33, self._draw)


def _draw_microphone(canvas, center_x: int, center_y: int) -> None:
    _rounded_rect(
        canvas,
        center_x - 9,
        center_y - 18,
        center_x + 9,
        center_y + 10,
        9,
        fill="#e5f7fb",
        outline="#67e8f9",
        width=1,
    )
    canvas.create_line(
        center_x - 3,
        center_y - 8,
        center_x + 3,
        center_y - 8,
        fill="#0f172a",
        width=2,
        capstyle="round",
    )
    canvas.create_line(
        center_x - 3,
        center_y,
        center_x + 3,
        center_y,
        fill="#0f172a",
        width=2,
        capstyle="round",
    )
    canvas.create_arc(
        center_x - 21,
        center_y - 5,
        center_x + 21,
        center_y + 27,
        start=200,
        extent=140,
        style="arc",
        outline="#38bdf8",
        width=3,
    )
    canvas.create_line(
        center_x,
        center_y + 21,
        center_x,
        center_y + 30,
        fill="#38bdf8",
        width=3,
        capstyle="round",
    )
    canvas.create_line(
        center_x - 12,
        center_y + 30,
        center_x + 12,
        center_y + 30,
        fill="#38bdf8",
        width=3,
        capstyle="round",
    )


def _draw_waveform(canvas, elapsed: float) -> None:
    baseline = 51
    left = 224
    bar_count = 11
    spacing = 9
    for index in range(bar_count):
        wave = math.sin(elapsed * 8.0 + index * 0.72)
        follow = math.sin(elapsed * 3.5 + index * 1.17)
        height = 6 + abs(wave * 16) + abs(follow * 4)
        x = left + index * spacing
        color = "#67e8f9" if index % 2 else "#22c55e"
        canvas.create_line(
            x,
            baseline - height,
            x,
            baseline + height,
            fill=color,
            width=5,
            capstyle="round",
        )


def _draw_labels(canvas, elapsed: float) -> None:
    canvas.create_text(
        92,
        36,
        text="VOXA",
        fill="#f8fafc",
        font=("Segoe UI Semibold", 18),
        anchor="w",
    )
    opacity = (math.sin(elapsed * 5.2) + 1.0) / 2.0
    dot_color = _blend("#ef4444", "#fecaca", opacity)
    canvas.create_oval(93, 56, 103, 66, fill=dot_color, outline="")
    canvas.create_text(
        113,
        61,
        text="AUFNAHME",
        fill="#cbd5e1",
        font=("Segoe UI Semibold", 10),
        anchor="w",
    )


def _rounded_rect(canvas, x1, y1, x2, y2, radius, **kwargs) -> None:
    points = [
        x1 + radius,
        y1,
        x2 - radius,
        y1,
        x2,
        y1,
        x2,
        y1 + radius,
        x2,
        y2 - radius,
        x2,
        y2,
        x2 - radius,
        y2,
        x1 + radius,
        y2,
        x1,
        y2,
        x1,
        y2 - radius,
        x1,
        y1 + radius,
        x1,
        y1,
    ]
    canvas.create_polygon(points, smooth=True, splinesteps=18, **kwargs)


def _blend(start: str, end: str, amount: float) -> str:
    amount = max(0.0, min(1.0, amount))
    start_rgb = _hex_to_rgb(start)
    end_rgb = _hex_to_rgb(end)
    channels = [
        int(start_rgb[index] + (end_rgb[index] - start_rgb[index]) * amount)
        for index in range(3)
    ]
    return "#{:02x}{:02x}{:02x}".format(*channels)


def _hex_to_rgb(value: str) -> tuple[int, int, int]:
    value = value.lstrip("#")
    return int(value[0:2], 16), int(value[2:4], 16), int(value[4:6], 16)


def _position_window(root) -> None:
    screen_width = root.winfo_screenwidth()
    screen_height = root.winfo_screenheight()
    x = max(0, int((screen_width - WINDOW_WIDTH) / 2))
    position = os.environ.get("VOXA_RECORDING_OVERLAY_POSITION", "top").strip().lower()
    if position == "bottom":
        y = max(0, screen_height - WINDOW_HEIGHT - WINDOW_BOTTOM_OFFSET)
    elif position == "center":
        y = max(0, int((screen_height - WINDOW_HEIGHT) / 2))
    else:
        y = WINDOW_TOP_OFFSET
    root.geometry(f"{WINDOW_WIDTH}x{WINDOW_HEIGHT}+{x}+{y}")


def _apply_windows_overlay_flags(root) -> None:
    if os.name != "nt":
        return

    try:
        root.update_idletasks()
        hwnd = root.winfo_id()
        user32 = ctypes.windll.user32
        style = user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
        style |= WS_EX_LAYERED | WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW
        user32.SetWindowLongW(hwnd, GWL_EXSTYLE, style)
    except Exception:
        return


def _close_when_stdin_closes(root) -> None:
    def reader() -> None:
        try:
            while sys.stdin.read(1):
                pass
        except Exception:
            pass
        try:
            root.after(0, root.destroy)
        except Exception:
            pass

    thread = threading.Thread(target=reader, name="voxa-overlay-stdin", daemon=True)
    thread.start()


def main() -> int:
    try:
        import tkinter as tk
    except Exception:
        return 0

    root = tk.Tk()
    root.withdraw()
    root.overrideredirect(True)
    root.configure(bg=WINDOW_BG)
    root.attributes("-topmost", True)
    root.attributes("-alpha", 0.97)

    _position_window(root)
    RecordingOverlayWindow(root, tk)
    _close_when_stdin_closes(root)
    root.deiconify()
    _apply_windows_overlay_flags(root)
    root.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
