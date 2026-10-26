"""Besprechungs-Overlay (DESIGN.md, Client-Oberflächen): a card in `overlay`, radius 12.

Top: a `rec` dot with halo, „Besprechung läuft“, the duration in mono and the
Beenden-Knopf (stop symbol on `rec`). Below one level row per Spur, „Ich“ in
`overlay-me` and „Gegenüber“ in `overlay-them`, each with the device really in
use. The footer shows the upload state or a hint after a Gerätewechsel.

Unlike the Diktat-Overlay the card takes clicks (Beenden-Knopf), but it never
takes the focus: WS_EX_NOACTIVATE keeps the Besprechungs-App in front when the
user clicks it. It sits bottom right, so it does not cover the Diktat-Overlay.

`MeetingScreens` is the `MeetingView` of the controller: it hands every event
to the Tk thread and routes it to the Einwilligungsdialog or the overlay.
"""

from __future__ import annotations

import ctypes
import time
from collections.abc import Callable
from ctypes import wintypes

from .meeting import TRACK_LABELS, TRACKS
from .overlay import (
    GWL_EXSTYLE,
    HWND_TOPMOST,
    KEY_COLOUR,
    SPI_GETWORKAREA,
    SWP_NOACTIVATE,
    SWP_NOMOVE,
    SWP_NOSIZE,
    WS_EX_NOACTIVATE,
    WS_EX_TOOLWINDOW,
    WS_EX_TOPMOST,
    _round_rect,
    format_duration,
)
from .theme import font_families, palette
from .win32 import apps_use_light_theme

WIDTH, HEIGHT, RADIUS, PAD, MARGIN = 340, 138, 12, 14, 16
STOP = 32  # Beenden-Knopf, DESIGN: 32 px in overlays
TICK_MS = 500
NOTICE_MS = 20_000
DONE_HIDE_MS = 6_000
FAILED_HIDE_MS = 20_000
LEVEL_DECAY = 0.8

RECORDING, FINISHING, DONE = "recording", "finishing", "done"


def mix(colour: str, other: str, share: float) -> str:
    """`colour` blended with `share` of `other` (Tk has no alpha)."""
    a = [int(colour[i:i + 2], 16) for i in (1, 3, 5)]
    b = [int(other[i:i + 2], 16) for i in (1, 3, 5)]
    return "#" + "".join(f"{round(x + (y - x) * share):02X}" for x, y in zip(a, b))


def plural(count: int, one: str, many: str) -> str:
    return f"{count} {one if count == 1 else many}"


def upload_text(pending: int, offline: bool) -> str:
    if offline:
        return f"Engine nicht erreichbar, {plural(pending, 'Abschnitt', 'Abschnitte')} lokal gepuffert"
    if pending:
        return f"{plural(pending, 'Abschnitt wird', 'Abschnitte werden')} übertragen"
    return "Alle Abschnitte bei der Engine"


def devices_text(devices: dict[str, str]) -> str:
    return " · ".join(f"{TRACK_LABELS[track]}: {devices.get(track, '?')}" for track in TRACKS)


class MeetingOverlay:
    """Tk thread only."""

    def __init__(self, root, on_stop: Callable[[], None],
                 light_theme: Callable[[], bool] = apps_use_light_theme) -> None:
        import tkinter as tk
        import tkinter.font as tkfont

        self._root = root
        self._on_stop = on_stop
        self._light_theme = light_theme
        self._scale = root.winfo_fpixels("1i") / 96.0
        sans, mono = font_families(tkfont.families(root))
        self._title_font = tkfont.Font(root, family=sans, size=-self._px(13), weight="bold")
        self._mono_font = tkfont.Font(root, family=mono, size=-self._px(12))
        self._sub_font = tkfont.Font(root, family=sans, size=-self._px(11))
        self._colours = palette(True)
        self._state: str | None = None
        self._title = ""
        self._devices: dict[str, str] = {}
        self._levels = {track: 0.0 for track in TRACKS}
        self._started_at = 0.0
        self._elapsed: float | None = None
        self._upload = ""
        self._notice: str | None = None
        self._problem: str | None = None
        self._silent: dict[str, str] = {}  # Spur -> text of its Stumm-Warnung
        self._jobs: dict[str, object] = {}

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
        self._size = (self._px(WIDTH), self._px(HEIGHT))
        self._window.geometry(f"{self._size[0]}x{self._size[1]}+-10000+-10000")
        self._canvas = tk.Canvas(self._window, bg=KEY_COLOUR, highlightthickness=0, bd=0)
        self._canvas.pack(fill="both", expand=True)
        self._canvas.tag_bind("stop", "<Button-1>", lambda _e: self._stop_clicked())
        self._canvas.tag_bind("stop", "<Enter>", lambda _e: self._canvas.configure(cursor="hand2"))
        self._canvas.tag_bind("stop", "<Leave>", lambda _e: self._canvas.configure(cursor=""))
        self._window.update_idletasks()
        self._user32.GetWindowLongW.argtypes = (wintypes.HWND, ctypes.c_int)
        self._user32.SetWindowLongW.argtypes = (wintypes.HWND, ctypes.c_int, wintypes.LONG)
        self._user32.SetWindowPos.argtypes = (
            wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
            wintypes.UINT,
        )
        self._hwnd = int(self._window.wm_frame(), 16)
        style = self._user32.GetWindowLongW(self._hwnd, GWL_EXSTYLE)
        # Clickable (no WS_EX_TRANSPARENT), but never activated by a click.
        self._user32.SetWindowLongW(
            self._hwnd, GWL_EXSTYLE, style | WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW | WS_EX_TOPMOST
        )
        if previous and self._user32.GetForegroundWindow() == self._hwnd:
            self._user32.SetForegroundWindow(previous)

    def _px(self, value: float) -> int:
        return round(value * self._scale)

    # -- states -------------------------------------------------------------------

    def started(self, devices: dict[str, str]) -> None:
        self._cancel_all()
        self._state, self._title = RECORDING, "Besprechung läuft"
        self._devices = dict(devices)
        self._levels = {track: 0.0 for track in TRACKS}
        self._started_at, self._elapsed = time.monotonic(), None
        self._upload, self._notice, self._problem = devices_text(devices), None, None
        self._silent = {}
        self._show()
        self._jobs["tick"] = self._root.after(TICK_MS, self._tick)

    def levels(self, me: float, them: float) -> None:
        if self._state != RECORDING:
            return
        for track, value in zip(TRACKS, (me, them)):
            self._levels[track] = max(value, self._levels[track] * LEVEL_DECAY)
        self._draw()

    def device_changed(self, track: str, name: str, message: str) -> None:
        self._devices[track] = name
        self._notice = message
        self._cancel("notice")
        self._jobs["notice"] = self._root.after(NOTICE_MS, self._clear_notice)
        self._draw()

    def silence(self, track: str, text: str | None) -> None:
        if text is None:
            self._silent.pop(track, None)
        else:
            self._silent[track] = text
        self._draw()

    def problem(self, message: str) -> None:
        self._problem = message
        self._draw()

    def upload(self, pending: int, offline: bool) -> None:
        if self._state in (RECORDING, FINISHING):
            self._upload = upload_text(pending, offline)
            self._draw()

    def stopping(self) -> None:
        self._elapsed = time.monotonic() - self._started_at if self._state == RECORDING else self._elapsed
        self._state, self._title = FINISHING, "Besprechung beendet"
        self._levels = {track: 0.0 for track in TRACKS}
        self._silent = {}
        self._notice = self._problem = None  # the footer now shows the delivery; problems go into the result
        self._cancel("tick")
        self._cancel("notice")
        self._show()

    def finished(self, ok: bool, message: str) -> None:
        self._cancel_all()
        self._state = DONE
        self._title = "Besprechung übergeben" if ok else "Besprechung nicht übergeben"
        self._upload, self._notice, self._problem = message, None, None
        self._show()
        self._jobs["hide"] = self._root.after(DONE_HIDE_MS if ok else FAILED_HIDE_MS, self.hide)

    def hide(self) -> None:
        self._cancel_all()
        self._state = None
        self._window.attributes("-alpha", 0.0)
        self._window.geometry(f"+{-10000}+{-10000}")

    # -- internals --------------------------------------------------------------------

    def _stop_clicked(self) -> None:
        if self._state == RECORDING:
            self._on_stop()

    def _clear_notice(self) -> None:
        self._jobs.pop("notice", None)
        self._notice = None
        self._draw()

    def _tick(self) -> None:
        if self._state != RECORDING:
            self._jobs.pop("tick", None)
            return
        self._draw()
        self._jobs["tick"] = self._root.after(TICK_MS, self._tick)

    def _cancel(self, name: str) -> None:
        job = self._jobs.pop(name, None)
        if job is not None:
            self._root.after_cancel(job)

    def _cancel_all(self) -> None:
        for name in list(self._jobs):
            self._cancel(name)

    def _show(self) -> None:
        self._colours = palette(self._light_theme())
        self._draw()
        width, height = self._size
        left, _top, right, bottom = self._work_area()
        x, y = right - width - self._px(MARGIN), bottom - height - self._px(MARGIN)
        self._window.geometry(f"{width}x{height}+{x}+{y}")
        self._window.attributes("-alpha", 1.0)
        self._user32.SetWindowPos(
            self._hwnd, HWND_TOPMOST, 0, 0, 0, 0, SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE
        )

    def _work_area(self) -> tuple[int, int, int, int]:
        rect = wintypes.RECT()
        if self._user32.SystemParametersInfoW(SPI_GETWORKAREA, 0, ctypes.byref(rect), 0):
            return rect.left, rect.top, rect.right, rect.bottom
        return 0, 0, self._root.winfo_screenwidth(), self._root.winfo_screenheight()

    def _duration(self) -> float:
        if self._elapsed is not None:
            return self._elapsed
        return time.monotonic() - self._started_at

    def _draw(self) -> None:
        if self._state is None:
            return
        c, canvas, px = self._colours, self._canvas, self._px
        width, height = self._size
        canvas.delete("all")
        border = c["overlay_border"] or c["overlay"]
        _round_rect(canvas, 0, 0, width - 1, height - 1, px(RADIUS), fill=c["overlay"], outline=border)

        # header: dot, title, duration, Beenden-Knopf
        top = px(PAD)
        middle = top + px(STOP) / 2
        dot_x = px(PAD + 8)
        if self._state == RECORDING:
            halo = px(8)
            canvas.create_oval(dot_x - halo, middle - halo, dot_x + halo, middle + halo,
                               fill=mix(c["rec"], c["overlay"], 0.65), outline="")
            dot_colour = c["rec"]
        else:
            dot_colour = c["ok"] if self._state == DONE and "nicht" not in self._title else c["overlay_sub"]
        r = px(4.5)
        canvas.create_oval(dot_x - r, middle - r, dot_x + r, middle + r, fill=dot_colour, outline="")
        text_x = px(PAD + 24)
        title = canvas.create_text(text_x, middle, anchor="w", text=self._title,
                                   font=self._title_font, fill=c["overlay_fg"])
        if self._state in (RECORDING, FINISHING):
            right = canvas.bbox(title)[2]
            canvas.create_text(right + px(10), middle, anchor="w",
                               text=format_duration(self._duration()), font=self._mono_font,
                               fill=c["overlay_sub"])
        if self._state == RECORDING:
            x2 = width - px(PAD)
            x1 = x2 - px(STOP)
            _round_rect(canvas, x1, top, x2, top + px(STOP), px(8), fill=c["rec"], outline="",
                        tags=("stop",))
            s = px(5)
            cx = (x1 + x2) / 2
            canvas.create_rectangle(cx - s, middle - s, cx + s, middle + s, fill="#FFFFFF",
                                    outline="", tags=("stop",))

        # one level row per Spur
        y = top + px(STOP) + px(10)
        bar_left, bar_right = px(PAD), width - px(PAD)
        track_bg = mix(c["overlay"], c["overlay_sub"], 0.22)
        colours = {"eigene": c["overlay_me"], "gegenueber": c["overlay_them"]}
        for track in TRACKS:
            label = f"{TRACK_LABELS[track]} · {self._devices.get(track, '')}".rstrip(" ·")
            canvas.create_text(bar_left, y, anchor="nw", font=self._sub_font, fill=c["overlay_sub"],
                               text=self._elide(label, bar_right - bar_left))
            bar_y = y + px(17)
            canvas.create_rectangle(bar_left, bar_y, bar_right, bar_y + px(4), fill=track_bg, outline="")
            level = self._levels.get(track, 0.0)
            if level > 0.01:
                canvas.create_rectangle(bar_left, bar_y, bar_left + (bar_right - bar_left) * min(1.0, level),
                                        bar_y + px(4), fill=colours[track], outline="")
            y = bar_y + px(10)

        # footer: Stumm-Warnung, hint after a Gerätewechsel, a problem, or the upload state
        warning = " · ".join(self._silent.values()) if self._state == RECORDING else ""
        footer = warning or self._notice or self._problem or self._upload
        colour = c["rec"] if warning else c["overlay_fg"] if (self._notice or self._problem) else c["overlay_sub"]
        canvas.create_text(bar_left, y + px(2), anchor="nw", font=self._sub_font, fill=colour,
                           text=self._elide(footer, bar_right - bar_left))

    def _elide(self, text: str, width: int) -> str:
        if self._sub_font.measure(text) <= width:
            return text
        while text and self._sub_font.measure(text + "…") > width:
            text = text[:-1]
        return text + "…"


class MeetingScreens:
    """`MeetingView` for the controller; any thread in, Tk thread out."""

    def __init__(self, dispatch: Callable[[Callable[[], None]], None],
                 overlay: Callable[[], MeetingOverlay], dialog: Callable[[], object | None],
                 notify: Callable[[str], None] = lambda message: None) -> None:
        self._dispatch = dispatch
        self._overlay = overlay
        self._dialog = dialog
        self._notify = notify

    def start_failed(self, message: str) -> None:
        def show() -> None:
            dialog = self._dialog()
            if dialog is not None:
                dialog.failed(message)
            else:
                self._notify(f"Besprechung nicht gestartet: {message}")
        self._dispatch(show)

    def started(self, devices: dict[str, str]) -> None:
        def show() -> None:
            dialog = self._dialog()
            if dialog is not None:
                dialog.close()
            self._overlay().started(devices)
        self._dispatch(show)

    def levels(self, me: float, them: float) -> None:
        self._dispatch(lambda: self._overlay().levels(me, them))

    def device_changed(self, track: str, name: str, message: str) -> None:
        self._dispatch(lambda: self._overlay().device_changed(track, name, message))

    def silence(self, track: str, text: str | None) -> None:
        self._dispatch(lambda: self._overlay().silence(track, text))

    def problem(self, message: str) -> None:
        self._dispatch(lambda: self._overlay().problem(message))

    def upload(self, pending: int, offline: bool) -> None:
        self._dispatch(lambda: self._overlay().upload(pending, offline))

    def stopping(self) -> None:
        self._dispatch(lambda: self._overlay().stopping())

    def finished(self, ok: bool, message: str) -> None:
        self._dispatch(lambda: self._overlay().finished(ok, message))
