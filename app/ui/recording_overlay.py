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
TRANSPARENT_COLOR = "#ff00ff"
PIXEL_SIZE = 4
SPRITE_OFFSET = 8
SPRITE = [
    "...............",
    ".....SSSSS.....",
    "...SSBBBBBSS...",
    "..SBBCCCCCBBs..",
    ".SBBCCCCCCCBBs.",
    ".SBCCCCMCCCCBs.",
    "SBBCCMMRMMCCBBs",
    "SBBCCMRRRRMCCBs",
    "SBBCCMMRMMCCBBs",
    ".SBCCCCMCCCCBs.",
    ".SBBCCCCCCCBBs.",
    "..SBBCCCCCBBs..",
    "...SSBBBBBss...",
    ".....sssss.....",
    "...............",
]


class RecordingOverlayWindow:
    def __init__(self, root, tk) -> None:
        self._root = root
        self._started_at = time.monotonic()
        self._canvas = tk.Canvas(
            root,
            width=WINDOW_WIDTH,
            height=WINDOW_HEIGHT,
            bg=TRANSPARENT_COLOR,
            highlightthickness=0,
            bd=0,
        )
        self._canvas.pack(fill="both", expand=True)
        self._draw()

    def _draw(self) -> None:
        elapsed = time.monotonic() - self._started_at
        pulse = (math.sin(elapsed * 1.7) + 1.0) / 2.0
        colors = {
            "S": _blend("#164e63", "#ef4444", pulse * 0.25),
            "s": "#111827",
            "B": "#172033",
            "C": _blend("#22d3ee", "#a78bfa", pulse * 0.2),
            "M": "#c084fc",
            "R": _blend("#ef4444", "#fecaca", pulse * 0.55),
        }

        canvas = self._canvas
        canvas.delete("all")
        _draw_sprite(canvas, colors)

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


def _draw_sprite(canvas, colors: dict[str, str]) -> None:
    for row_index, row in enumerate(SPRITE):
        for column_index, key in enumerate(row):
            if key == ".":
                continue
            x1 = SPRITE_OFFSET + column_index * PIXEL_SIZE
            y1 = SPRITE_OFFSET + row_index * PIXEL_SIZE
            x2 = x1 + PIXEL_SIZE
            y2 = y1 + PIXEL_SIZE
            canvas.create_rectangle(
                x1,
                y1,
                x2,
                y2,
                fill=colors[key],
                outline=colors[key],
            )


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
    root.configure(bg=TRANSPARENT_COLOR)
    root.attributes("-topmost", True)
    try:
        root.wm_attributes("-transparentcolor", TRANSPARENT_COLOR)
    except tk.TclError:
        pass

    _position_window(root)
    RecordingOverlayWindow(root, tk)
    _close_when_stdin_closes(root)
    root.deiconify()
    root.lift()
    root.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
