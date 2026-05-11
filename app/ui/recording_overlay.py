from __future__ import annotations

import math
import os
import sys
import threading
import time


WINDOW_WIDTH = 76
WINDOW_HEIGHT = 76
WINDOW_TOP_OFFSET = 36
WINDOW_BOTTOM_OFFSET = 84
WINDOW_BG = "#070b12"
ICON_BG = "#111827"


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
        pulse = (math.sin(elapsed * 1.7) + 1.0) / 2.0
        glow = _blend("#1f2937", "#ef4444", pulse * 0.55)
        dot = _blend("#ef4444", "#fecaca", pulse * 0.65)

        canvas = self._canvas
        canvas.delete("all")
        canvas.create_oval(7, 7, 69, 69, fill=WINDOW_BG, outline=glow, width=3)
        canvas.create_oval(14, 14, 62, 62, fill=ICON_BG, outline="#334155", width=1)
        canvas.create_oval(27, 27, 49, 49, fill=dot, outline="")
        canvas.create_oval(34, 34, 42, 42, fill="#fff1f2", outline="")

        self._root.lift()
        self._root.after(80, self._draw)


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
