"""Diktat-Overlay (DESIGN.md, Client-Oberflächen): a floating pill, bottom centre.

States: hört zu, transkribiert, eingefügt, Fehler. The window never takes the
focus (WS_EX_NOACTIVATE, tool window, click-through), so the insert lands in
the target application. Hidden means fully transparent and off screen; Tk
never maps or unmaps it again after creation, which could activate it.
Public methods are thread-safe (they go through the Tk dispatcher).
"""

from __future__ import annotations

import ctypes
from collections import deque
from collections.abc import Callable
from ctypes import wintypes
from dataclasses import dataclass

from .hotkey import display_hotkey
from .theme import font_families, palette
from .win32 import apps_use_light_theme

LISTENING, TRANSCRIBING, INSERTED, ERROR = "listening", "transcribing", "inserted", "error"
INSERTED_HIDE_MS = 1500
ERROR_HIDE_MS = 4000
LEVEL_MS = 50
BARS = 7

HEIGHT, MIN_WIDTH, MAX_WIDTH, RADIUS, SIGN, PAD, GAP, BOTTOM_MARGIN = 52, 220, 560, 10, 28, 14, 12, 16
KEY_COLOUR = "#FF00FE"  # transparent colour of the window corners

GWL_EXSTYLE = -20
WS_EX_TOPMOST = 0x00000008
WS_EX_TRANSPARENT = 0x00000020
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_NOACTIVATE = 0x08000000
HWND_TOPMOST = -1
SWP_NOSIZE, SWP_NOMOVE, SWP_NOACTIVATE = 0x0001, 0x0002, 0x0010
SPI_GETWORKAREA = 0x0030


@dataclass(frozen=True)
class OverlayContent:
    state: str
    title: str
    subtitle: str
    hide_after_ms: int | None = None


def format_duration(seconds: float) -> str:
    total = max(0, round(seconds))
    return f"{total // 60}:{total % 60:02d}"


def listening_content(hotkey: str, latched: bool, hint: str | None) -> OverlayContent:
    action = "antippen" if latched else "loslassen"
    return OverlayContent(LISTENING, "Hört zu", hint or f"{display_hotkey(hotkey)} {action} zum Einfügen")


def transcribing_content(seconds: float) -> OverlayContent:
    return OverlayContent(TRANSCRIBING, "Transkribiert", format_duration(seconds))


def microphone_lost_content() -> OverlayContent:
    """Shown while what was recorded before the Diktat-Mikrofon dropped out is transcribed."""
    return OverlayContent(TRANSCRIBING, "Mikrofon getrennt", "Das bisher Gesprochene wird eingefügt")


def inserted_content(app: str, words: int) -> OverlayContent:
    count = f"{words} Wort" if words == 1 else f"{words} Wörter"
    subtitle = f"{app} · {count}" if app else count
    return OverlayContent(INSERTED, "Eingefügt", subtitle, INSERTED_HIDE_MS)


def error_content(message: str) -> OverlayContent:
    return OverlayContent(ERROR, "Nicht eingefügt", message, ERROR_HIDE_MS)


def _round_rect(canvas, x1, y1, x2, y2, radius, **options):
    r = radius
    points = [
        x1 + r, y1, x2 - r, y1, x2, y1, x2, y1 + r, x2, y2 - r, x2, y2,
        x2 - r, y2, x1 + r, y2, x1, y2, x1, y2 - r, x1, y1 + r, x1, y1,
    ]
    return canvas.create_polygon(points, smooth=True, **options)


class Overlay:
    def __init__(
        self,
        root,
        dispatcher,
        level_source: Callable[[], float],
        light_theme: Callable[[], bool] = apps_use_light_theme,
    ) -> None:
        import tkinter as tk
        import tkinter.font as tkfont

        self._root = root
        self._dispatcher = dispatcher
        self._level_source = level_source
        self._light_theme = light_theme
        self._scale = root.winfo_fpixels("1i") / 96.0
        sans, _mono = font_families(tkfont.families(root))
        self._title_font = tkfont.Font(root, family=sans, size=-self._px(13), weight="bold")
        self._sub_font = tkfont.Font(root, family=sans, size=-self._px(11))
        self._levels: deque[float] = deque([0.0] * BARS, maxlen=BARS)
        self._content: OverlayContent | None = None
        self._colours = palette(True)
        self._hide_job = None
        self._level_job = None
        self._size = (self._px(MIN_WIDTH), self._px(HEIGHT))

        self._user32 = ctypes.WinDLL("user32")
        self._user32.GetForegroundWindow.restype = wintypes.HWND
        self._user32.SetForegroundWindow.argtypes = (wintypes.HWND,)
        previous = self._user32.GetForegroundWindow()
        self._window = tk.Toplevel(root)
        self._window.overrideredirect(True)
        self._window.configure(bg=KEY_COLOUR)
        self._window.attributes("-topmost", True)
        self._window.attributes("-transparentcolor", KEY_COLOUR)
        self._window.attributes("-alpha", 0.0)
        self._window.geometry(f"{self._size[0]}x{self._size[1]}+-10000+-10000")
        self._canvas = tk.Canvas(self._window, bg=KEY_COLOUR, highlightthickness=0, bd=0)
        self._canvas.pack(fill="both", expand=True)
        self._window.update_idletasks()
        self._user32.GetWindowLongW.argtypes = (wintypes.HWND, ctypes.c_int)
        self._user32.SetWindowLongW.argtypes = (wintypes.HWND, ctypes.c_int, wintypes.LONG)
        self._user32.SetWindowPos.argtypes = (
            wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
            wintypes.UINT,
        )
        self._hwnd = int(self._window.wm_frame(), 16)
        style = self._user32.GetWindowLongW(self._hwnd, GWL_EXSTYLE)
        self._user32.SetWindowLongW(
            self._hwnd, GWL_EXSTYLE,
            style | WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW | WS_EX_TRANSPARENT | WS_EX_TOPMOST,
        )
        # Creating the window activated it once; hand the focus back.
        if previous and self._user32.GetForegroundWindow() == self._hwnd:
            self._user32.SetForegroundWindow(previous)

    # -- thread-safe API (dictation.OverlayView) ---------------------------

    def listening(self, hotkey: str, latched: bool, hint: str | None) -> None:
        self._dispatcher.call(lambda: self.show(listening_content(hotkey, latched, hint)))

    def transcribing(self, seconds: float) -> None:
        self._dispatcher.call(lambda: self.show(transcribing_content(seconds)))

    def microphone_lost(self) -> None:
        self._dispatcher.call(lambda: self.show(microphone_lost_content()))

    def inserted(self, app: str, words: int) -> None:
        self._dispatcher.call(lambda: self.show(inserted_content(app, words)))

    def error(self, message: str) -> None:
        self._dispatcher.call(lambda: self.show(error_content(message)))

    # -- Tk thread ----------------------------------------------------------

    def _px(self, value: float) -> int:
        return round(value * self._scale)

    def show(self, content: OverlayContent) -> None:
        self._cancel(self._hide_job)
        self._hide_job = None
        self._colours = palette(self._light_theme())
        self._content = content
        text_width = max(
            self._title_font.measure(content.title), self._sub_font.measure(content.subtitle)
        )
        width = self._px(PAD + SIGN + GAP + PAD) + text_width
        width = max(self._px(MIN_WIDTH), min(self._px(MAX_WIDTH), width))
        height = self._px(HEIGHT)
        self._size = (width, height)
        self._draw()
        left, _top, right, bottom = self._work_area()
        x = left + (right - left - width) // 2
        y = bottom - height - self._px(BOTTOM_MARGIN)
        self._window.geometry(f"{width}x{height}+{x}+{y}")
        self._window.attributes("-alpha", 1.0)
        self._user32.SetWindowPos(
            self._hwnd, HWND_TOPMOST, 0, 0, 0, 0, SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE
        )
        if content.state == LISTENING and self._level_job is None:
            self._level_job = self._root.after(LEVEL_MS, self._tick)
        if content.hide_after_ms:
            self._hide_job = self._root.after(content.hide_after_ms, self.hide)

    def hide(self) -> None:
        self._cancel(self._hide_job)
        self._hide_job = None
        self._content = None
        self._window.attributes("-alpha", 0.0)
        self._window.geometry(f"+{-10000}+{-10000}")

    def _cancel(self, job) -> None:
        if job is not None:
            self._root.after_cancel(job)

    def _tick(self) -> None:
        if self._content is None or self._content.state != LISTENING:
            self._level_job = None
            self._levels.extend([0.0] * BARS)
            return
        self._levels.append(self._level_source())
        self._draw()
        self._level_job = self._root.after(LEVEL_MS, self._tick)

    def _work_area(self) -> tuple[int, int, int, int]:
        rect = wintypes.RECT()
        if self._user32.SystemParametersInfoW(SPI_GETWORKAREA, 0, ctypes.byref(rect), 0):
            return rect.left, rect.top, rect.right, rect.bottom
        return 0, 0, self._root.winfo_screenwidth(), self._root.winfo_screenheight()

    def _draw(self) -> None:
        content, colours, canvas = self._content, self._colours, self._canvas
        if content is None:
            return
        width, height = self._size
        canvas.delete("all")
        border = colours["overlay_border"] or colours["overlay"]
        _round_rect(
            canvas, 0, 0, width - 1, height - 1, self._px(RADIUS),
            fill=colours["overlay"], outline=border,
        )
        sign_x = self._px(PAD)
        middle = height / 2
        if content.state == LISTENING:
            self._draw_wave(sign_x, middle)
        elif content.state == TRANSCRIBING:
            for index in range(3):
                cx = sign_x + self._px(5 + index * 9)
                r = self._px(2.5)
                canvas.create_oval(cx - r, middle - r, cx + r, middle + r,
                                   fill=colours["overlay_sub"], outline="")
        elif content.state == INSERTED:
            r = self._px(11)
            cx = sign_x + self._px(SIGN / 2)
            canvas.create_oval(cx - r, middle - r, cx + r, middle + r, fill=colours["ok"], outline="")
            canvas.create_line(
                cx - self._px(5), middle, cx - self._px(1.5), middle + self._px(4),
                cx + self._px(5), middle - self._px(4),
                fill="#FFFFFF", width=self._px(2), capstyle="round", joinstyle="round",
            )
        elif content.state == ERROR:
            bar = self._px(3)
            canvas.create_rectangle(
                sign_x + self._px(SIGN / 2) - bar / 2, middle - self._px(11),
                sign_x + self._px(SIGN / 2) + bar / 2, middle + self._px(11),
                fill=colours["rec"], outline="",
            )
        text_x = sign_x + self._px(SIGN + GAP)
        max_text = width - text_x - self._px(PAD)
        canvas.create_text(
            text_x, middle - self._px(2), anchor="sw", text=content.title,
            font=self._title_font, fill=colours["overlay_fg"],
        )
        canvas.create_text(
            text_x, middle + self._px(2), anchor="nw",
            text=self._elide(content.subtitle, max_text),
            font=self._sub_font, fill=colours["overlay_sub"],
        )

    def _draw_wave(self, x: float, middle: float) -> None:
        spectrum = self._colours["spectrum"]
        bar, gap = self._px(3), self._px(1)
        for index, level in enumerate(self._levels):
            half = max(self._px(1.5), level * self._px(12))
            left = x + index * (bar + gap)
            self._canvas.create_rectangle(
                left, middle - half, left + bar, middle + half,
                fill=spectrum[index % len(spectrum)], outline="",
            )

    def _elide(self, text: str, width: int) -> str:
        if self._sub_font.measure(text) <= width:
            return text
        while text and self._sub_font.measure(text + "…") > width:
            text = text[:-1]
        return text + "…"
