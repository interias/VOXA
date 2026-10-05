"""Settings dialog (DESIGN.md, Einstellungen): Diktat-Hotkey, Ausnahmen,
Diktat-Mikrofon, Engine-URL. Runs on the Tk thread.

To add a setting, add a section in `_build` and read it back in `_collect`.
"""

from __future__ import annotations

import threading
from collections.abc import Callable

from .audio import WINDOWS_DEFAULT, InputDevice
from .hotkey import MODIFIER_LABELS, MODIFIER_ORDER, HotkeyError, parse_hotkey
from .settings import (
    EXCLUSION_SUGGESTION,
    ClientSettings,
    DeviceChoice,
    normalize_engine_url,
    normalize_exclusions,
)
from .theme import font_families, palette
from .win32 import apps_use_light_theme

_TK_MODIFIER_STATE = {"shift": 0x0001, "ctrl": 0x0004, "alt": 0x20000}
_TK_KEYSYMS = {
    "space": "Space", "Return": "Enter", "Tab": "Tab", "BackSpace": "Backspace",
    "Insert": "Insert", "Delete": "Delete", "Home": "Home", "End": "End",
    "Prior": "PageUp", "Next": "PageDown", "Left": "Left", "Up": "Up", "Right": "Right",
    "Down": "Down", "Pause": "Pause", "Scroll_Lock": "ScrollLock",
}
_TK_MODIFIER_KEYSYMS = {
    "Control_L", "Control_R", "Shift_L", "Shift_R", "Alt_L", "Alt_R", "Win_L", "Win_R",
    "Meta_L", "Meta_R", "Super_L", "Super_R",
}
MISSING_SUFFIX = " (nicht verbunden)"


def hotkey_from_tk(keysym: str, state: int) -> str | None:
    """Hotkey text for a Tk key event; None while only modifiers are pressed."""
    if keysym in _TK_MODIFIER_KEYSYMS:
        return None
    if len(keysym) == 1 and keysym.isalnum():
        key = keysym.upper()
    elif keysym in _TK_KEYSYMS:
        key = _TK_KEYSYMS[keysym]
    elif keysym.startswith("F") and keysym[1:].isdigit():
        key = keysym
    else:
        return None
    mods = [MODIFIER_LABELS[name] for name in MODIFIER_ORDER
            if name in _TK_MODIFIER_STATE and state & _TK_MODIFIER_STATE[name]]
    return "+".join([*mods, key])


def device_options(devices: list[InputDevice], current: DeviceChoice) -> list[tuple[str, DeviceChoice]]:
    """Entries of the device selection: Windows-Standard first, a missing saved device kept."""
    options = [(WINDOWS_DEFAULT, DeviceChoice())]
    options += [(device.name, DeviceChoice(device.id, device.name)) for device in devices]
    if not current.is_default and not any(
        (current.id and choice.id == current.id) or choice.name == current.name
        for _label, choice in options[1:]
    ):
        options.append(((current.name or current.id or "?") + MISSING_SUFFIX, current))
    return options


class SettingsDialog:
    def __init__(
        self,
        root,
        settings: ClientSettings,
        *,
        load_devices: Callable[[], list[InputDevice]],
        dispatch: Callable[[Callable[[], None]], None],
        on_save: Callable[[ClientSettings], None],
        on_capture: Callable[[bool], None],
        on_close: Callable[[], None],
    ) -> None:
        import tkinter as tk
        import tkinter.font as tkfont

        self._tk = tk
        self._settings = settings
        self._on_save = on_save
        self._on_capture = on_capture
        self._on_close = on_close
        self._exclusions = list(settings.exclusions)
        self._options = device_options([], settings.dictation_microphone)
        self._colours = c = palette(apps_use_light_theme())
        sans, mono = font_families(tkfont.families(root))
        self._font = (sans, 10)
        self._bold = (sans, 10, "bold")
        self._title_font = (sans, 12, "bold")
        self._label_font = (sans, 8, "bold")
        self._meta_font = (sans, 9)
        self._mono = (mono, 10)

        self.window = window = tk.Toplevel(root, bg=c["card"])
        window.title("VOXA – Einstellungen")
        window.resizable(False, False)
        window.protocol("WM_DELETE_WINDOW", self.close)
        self._build()
        window.bind("<Escape>", lambda _e: self.close())
        window.lift()
        window.focus_force()

        def load() -> None:
            try:
                devices = load_devices()
            except Exception:
                devices = []
            dispatch(lambda: self._set_devices(devices))

        threading.Thread(target=load, name="voxa-device-list", daemon=True).start()

    # -- layout -------------------------------------------------------------

    def _build(self) -> None:
        tk, c, window = self._tk, self._colours, self.window
        body = tk.Frame(window, bg=c["card"], padx=24, pady=20)
        body.pack(fill="both", expand=True)
        tk.Label(body, text="Einstellungen", font=self._title_font, bg=c["card"],
                 fg=c["fg"]).pack(anchor="w", pady=(0, 12))

        self._section(body, "DIKTAT-HOTKEY")
        row = tk.Frame(body, bg=c["card"])
        row.pack(fill="x")
        self._keycaps = tk.Frame(row, bg=c["card"])
        self._keycaps.pack(side="left")
        self._capture_button = self._button(row, "Tasten erfassen", self._toggle_capture)
        self._capture_button.pack(side="right")
        self._hotkey_var = tk.StringVar(value=self._settings.hotkey)
        self._hotkey_var.trace_add("write", lambda *_: self._render_keycaps())
        entry = self._entry(body, self._hotkey_var)
        entry.pack(fill="x", pady=(8, 0))
        tk.Label(body, text="halten diktiert · antippen reicht weiter", font=self._meta_font,
                 bg=c["card"], fg=c["muted"]).pack(anchor="w", pady=(4, 0))
        self._render_keycaps()

        self._section(body, "HOTKEY IGNORIEREN IN")
        self._chips = tk.Frame(body, bg=c["card"])
        self._chips.pack(fill="x")
        add_row = tk.Frame(body, bg=c["card"])
        add_row.pack(fill="x", pady=(8, 0))
        self._exclusion_var = tk.StringVar()
        exclusion_entry = self._entry(add_row, self._exclusion_var)
        exclusion_entry.pack(side="left", fill="x", expand=True)
        exclusion_entry.bind("<Return>", lambda _e: self._add_exclusion(self._exclusion_var.get()))
        self._button(add_row, "+", lambda: self._add_exclusion(self._exclusion_var.get()),
                     width=3).pack(side="left", padx=(8, 0))
        tk.Label(body, text="Prozessname (z. B. stefan.exe) oder Teil des Fenstertitels",
                 font=self._meta_font, bg=c["card"], fg=c["muted"]).pack(anchor="w", pady=(4, 0))
        self._render_chips()

        self._section(body, "DIKTAT-MIKROFON")
        self._device_var = tk.StringVar()
        self._device_menu = tk.OptionMenu(body, self._device_var, "")
        self._device_menu.configure(
            font=self._font, bg=c["input"], fg=c["fg"], activebackground=c["chip"],
            activeforeground=c["fg"], highlightthickness=1, highlightbackground=c["input_border"],
            relief="flat", anchor="w", bd=0, padx=8, pady=6,
        )
        self._device_menu["menu"].configure(bg=c["card"], fg=c["fg"], font=self._font)
        self._device_menu.pack(fill="x")
        self._render_devices()

        self._section(body, "ENGINE-URL")
        self._url_var = tk.StringVar(value=self._settings.engine_url)
        self._entry(body, self._url_var).pack(fill="x")

        self._error_var = tk.StringVar()
        tk.Label(body, textvariable=self._error_var, font=self._bold, bg=c["card"], fg=c["fg"],
                 wraplength=380, justify="left").pack(anchor="w", pady=(12, 0))

        buttons = tk.Frame(body, bg=c["card"])
        buttons.pack(fill="x", pady=(12, 0))
        self._button(buttons, "Speichern", self._save, primary=True).pack(side="right")
        self._button(buttons, "Abbrechen", self.close).pack(side="right", padx=(0, 8))

    def _section(self, parent, text: str) -> None:
        c = self._colours
        self._tk.Label(parent, text=text, font=self._label_font, bg=c["card"],
                       fg=c["label"]).pack(anchor="w", pady=(14, 6))

    def _entry(self, parent, variable):
        c = self._colours
        return self._tk.Entry(
            parent, textvariable=variable, font=self._font, bg=c["input"], fg=c["fg"],
            insertbackground=c["fg"], relief="flat", highlightthickness=1,
            highlightbackground=c["input_border"], highlightcolor=c["primary"], width=44,
        )

    def _button(self, parent, text: str, command, *, primary: bool = False, width=None):
        c = self._colours
        background, foreground = (c["primary"], c["primary_fg"]) if primary else (c["chip"], c["fg"])
        return self._tk.Button(
            parent, text=text, command=command, font=self._bold if primary else self._font,
            bg=background, fg=foreground, activebackground=background, activeforeground=foreground,
            relief="flat", bd=0, padx=14, pady=6, cursor="hand2", width=width,
        )

    def _render_keycaps(self) -> None:
        c = self._colours
        for child in self._keycaps.winfo_children():
            child.destroy()
        try:
            parts = str(parse_hotkey(self._hotkey_var.get())).split("+")
        except HotkeyError:
            parts = ["?"]
        for part in parts:
            cap = self._tk.Label(
                self._keycaps, text=part, font=self._mono, bg=c["chip"], fg=c["fg"],
                padx=8, pady=3, relief="flat", highlightthickness=1,
                highlightbackground=c["input_border"],
            )
            cap.pack(side="left", padx=(0, 6))

    def _render_chips(self) -> None:
        tk, c = self._tk, self._colours
        for child in self._chips.winfo_children():
            child.destroy()
        for item in self._exclusions:
            chip = tk.Frame(self._chips, bg=c["chip"], padx=8, pady=2)
            chip.pack(side="left", padx=(0, 6), pady=2)
            tk.Label(chip, text=item, font=self._font, bg=c["chip"], fg=c["fg"]).pack(side="left")
            tk.Button(chip, text="×", font=self._font, bg=c["chip"], fg=c["muted"], relief="flat",
                      bd=0, cursor="hand2", activebackground=c["chip"],
                      command=lambda value=item: self._remove_exclusion(value)).pack(side="left", padx=(4, 0))
        if EXCLUSION_SUGGESTION.lower() not in (item.lower() for item in self._exclusions):
            tk.Button(self._chips, text=f"+ {EXCLUSION_SUGGESTION} (Vorschlag)", font=self._meta_font,
                      bg=c["card"], fg=c["primary"], relief="flat", bd=0, cursor="hand2",
                      activebackground=c["card"],
                      command=lambda: self._add_exclusion(EXCLUSION_SUGGESTION)).pack(side="left", pady=2)

    def _render_devices(self) -> None:
        menu = self._device_menu["menu"]
        menu.delete(0, "end")
        for label, _choice in self._options:
            menu.add_command(label=label, command=lambda value=label: self._device_var.set(value))
        current = self._settings.dictation_microphone if not self._device_var.get() else None
        if current is not None:
            for label, choice in self._options:
                if choice == current or (current.id and choice.id == current.id) or (
                    not current.is_default and choice.name == current.name
                ):
                    self._device_var.set(label)
                    break
            else:
                self._device_var.set(WINDOWS_DEFAULT)

    # -- actions ------------------------------------------------------------

    def _set_devices(self, devices: list[InputDevice]) -> None:
        if not self.window.winfo_exists():
            return
        selected = self._device_var.get()
        self._options = device_options(devices, self._settings.dictation_microphone)
        self._device_var.set("")
        self._render_devices()
        if selected and selected != WINDOWS_DEFAULT and any(label == selected for label, _ in self._options):
            self._device_var.set(selected)

    def _add_exclusion(self, text: str) -> None:
        self._exclusions = list(normalize_exclusions([*self._exclusions, text]))
        self._exclusion_var.set("")
        self._render_chips()

    def _remove_exclusion(self, text: str) -> None:
        self._exclusions = [item for item in self._exclusions if item != text]
        self._render_chips()

    def _toggle_capture(self) -> None:
        if self._capture_button.cget("text") == "Tasten erfassen":
            self._capture_button.configure(text="Tasten drücken …")
            self._on_capture(True)
            self.window.bind("<KeyPress>", self._captured)
        else:
            self._end_capture()

    def _captured(self, event) -> str | None:
        text = hotkey_from_tk(event.keysym, event.state)
        if text is None:
            return None
        self._hotkey_var.set(text)
        self._end_capture()
        return "break"

    def _end_capture(self) -> None:
        self.window.unbind("<KeyPress>")
        self._capture_button.configure(text="Tasten erfassen")
        self._on_capture(False)

    def _collect(self) -> ClientSettings:
        hotkey = str(parse_hotkey(self._hotkey_var.get()))
        engine_url = normalize_engine_url(self._url_var.get())
        selected = self._device_var.get()
        choice = next((choice for label, choice in self._options if label == selected), DeviceChoice())
        return self._settings.with_changes(
            hotkey=hotkey,
            exclusions=normalize_exclusions(self._exclusions),
            dictation_microphone=choice,
            engine_url=engine_url,
        )

    def _save(self) -> None:
        try:
            settings = self._collect()
        except (HotkeyError, ValueError) as exc:
            self._error_var.set(str(exc))
            return
        self._on_save(settings)
        self.close()

    def close(self) -> None:
        self._on_capture(False)
        if self.window.winfo_exists():
            self.window.destroy()
        self._on_close()
