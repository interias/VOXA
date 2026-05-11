from __future__ import annotations

import math
import os
import sys
import threading
import time


WINDOW_WIDTH = 368
WINDOW_HEIGHT = 96
WINDOW_TOP_OFFSET = 34
WINDOW_BOTTOM_OFFSET = 76
WINDOW_BG = "#0b1220"
PANEL_BG = "#111827"
PANEL_BORDER = "#2563eb"


class RecordingOverlayWindow:
    def __init__(self, root, tk) -> None:
        self._root = root
        self._tk = tk
        self._started_at = time.monotonic()

        self._frame = tk.Frame(
            root,
            width=WINDOW_WIDTH,
            height=WINDOW_HEIGHT,
            bg=PANEL_BG,
            highlightbackground=PANEL_BORDER,
            highlightcolor=PANEL_BORDER,
            highlightthickness=1,
            bd=0,
        )
        self._frame.pack(fill="both", expand=True)
        self._frame.pack_propagate(False)

        self._icon = tk.Canvas(
            self._frame,
            width=78,
            height=78,
            bg=PANEL_BG,
            highlightthickness=0,
            bd=0,
        )
        self._icon.place(x=14, y=9)

        self._title = tk.Label(
            self._frame,
            text="VOXA",
            bg=PANEL_BG,
            fg="#f8fafc",
            font=("Segoe UI Semibold", 18),
        )
        self._title.place(x=104, y=22)

        self._rec_dot = tk.Canvas(
            self._frame,
            width=14,
            height=14,
            bg=PANEL_BG,
            highlightthickness=0,
            bd=0,
        )
        self._rec_dot.place(x=105, y=58)

        self._status = tk.Label(
            self._frame,
            text="AUFNAHME",
            bg=PANEL_BG,
            fg="#cbd5e1",
            font=("Segoe UI Semibold", 10),
        )
        self._status.place(x=124, y=54)

        self._waveform = tk.Canvas(
            self._frame,
            width=114,
            height=56,
            bg=PANEL_BG,
            highlightthickness=0,
            bd=0,
        )
        self._waveform.place(x=228, y=20)

        self._draw()

    def _draw(self) -> None:
        elapsed = time.monotonic() - self._started_at
        self._draw_icon(elapsed)
        self._draw_rec_dot(elapsed)
        self._draw_waveform(elapsed)
        self._root.lift()
        self._root.after(33, self._draw)

    def _draw_icon(self, elapsed: float) -> None:
        canvas = self._icon
        canvas.delete("all")
        pulse = (math.sin(elapsed * 4.4) + 1.0) / 2.0
        ring_radius = 28 + pulse * 8
        ring_color = _blend("#0891b2", "#ef4444", pulse)
        center_x = 39
        center_y = 39

        canvas.create_oval(
            center_x - ring_radius,
            center_y - ring_radius,
            center_x + ring_radius,
            center_y + ring_radius,
            outline=ring_color,
            width=2,
        )
        canvas.create_oval(15, 15, 63, 63, fill="#0f172a", outline="#334155", width=2)

        _rounded_rect(
            canvas,
            center_x - 9,
            center_y - 19,
            center_x + 9,
            center_y + 9,
            9,
            fill="#e5f7fb",
            outline="#67e8f9",
            width=1,
        )
        canvas.create_line(35, 31, 43, 31, fill="#0f172a", width=2, capstyle="round")
        canvas.create_line(35, 39, 43, 39, fill="#0f172a", width=2, capstyle="round")
        canvas.create_arc(
            18,
            33,
            60,
            65,
            start=200,
            extent=140,
            style="arc",
            outline="#38bdf8",
            width=3,
        )
        canvas.create_line(39, 60, 39, 70, fill="#38bdf8", width=3, capstyle="round")
        canvas.create_line(27, 70, 51, 70, fill="#38bdf8", width=3, capstyle="round")

    def _draw_rec_dot(self, elapsed: float) -> None:
        canvas = self._rec_dot
        canvas.delete("all")
        opacity = (math.sin(elapsed * 5.2) + 1.0) / 2.0
        dot_color = _blend("#ef4444", "#fecaca", opacity)
        canvas.create_oval(2, 2, 12, 12, fill=dot_color, outline="")

    def _draw_waveform(self, elapsed: float) -> None:
        canvas = self._waveform
        canvas.delete("all")
        baseline = 28
        bar_count = 11
        spacing = 9
        for index in range(bar_count):
            wave = math.sin(elapsed * 8.0 + index * 0.72)
            follow = math.sin(elapsed * 3.5 + index * 1.17)
            height = 6 + abs(wave * 16) + abs(follow * 4)
            x = 10 + index * spacing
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

    _position_window(root)
    RecordingOverlayWindow(root, tk)
    _close_when_stdin_closes(root)
    root.deiconify()
    root.lift()
    root.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
