"""Einwilligungsdialog „Besprechung starten“ (DESIGN.md, Client-Oberflächen).

An optional title (empty: the engine's standard title), the Besprechungs-Mikrofon (default „wie Diktat-Mikrofon“), Gegenüber-Quelle
(Besprechungs-App or Wiedergabegerät; Teams when it runs), the checkbox
„Echo des Wiedergabegeräts entfernen“ (remembered, default on), the checkbox
„Alle Teilnehmenden sind mit der Aufnahme einverstanden.“ and „Aufnahme starten“, which
stays disabled until the box is ticked. Under each choice the dialog names the
device that will really record, including the fallback to the Windows-Standard
for a device that is gone. Runs on the Tk thread; the device lists are loaded
in the background.
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from dataclasses import dataclass

from .audio import WINDOWS_DEFAULT, InputDevice
from .meeting import TEAMS_EXES, TITLE_MAX_LENGTH, CounterpartSource, MeetingApp, MeetingRequest
from .settings import ClientSettings, DeviceChoice
from .settings_dialog import MISSING_SUFFIX
from .theme import font_families, palette
from .win32 import apps_use_light_theme

SAME_AS_DICTATION = "Wie Diktat-Mikrofon"
APP_PREFIX = "Besprechungs-App: "
DEVICE_PREFIX = "Wiedergabegerät: "
CONSENT_TEXT = "Alle Teilnehmenden sind mit der Aufnahme einverstanden."
TITLE_HINT = "Leer bleibt der Standardtitel „Besprechung vom …“."
HEADSET_HINT = "Headset empfohlen – ohne Headset nimmt das Mikrofon auch den Ton des Wiedergabegeräts auf"
ECHO_TEXT = "Echo des Wiedergabegeräts entfernen"
ECHO_HINT = "aus, wenn du ein Headset nutzt"


@dataclass(frozen=True)
class MeetingSources:
    """What the dialog offers; `available` is False when the capture helper is missing."""

    inputs: list[InputDevice]
    outputs: list[InputDevice]
    apps: list[MeetingApp]
    available: bool = True
    message: str | None = None


@dataclass(frozen=True)
class Resolved:
    choice: DeviceChoice  # what the helper gets
    name: str  # the device that really records
    hint: str | None = None


def resolve_device(choice: DeviceChoice, devices: list[InputDevice]) -> Resolved:
    """ID -> name -> Windows-Standard, like the helper does it."""
    default = next((device.name for device in devices if device.is_default), WINDOWS_DEFAULT)
    if choice.is_default:
        return Resolved(DeviceChoice(), default)
    for device in devices:
        if choice.id and device.id == choice.id:
            return Resolved(DeviceChoice(device.id, device.name), device.name)
    for device in devices:
        if choice.name and device.name == choice.name:
            return Resolved(DeviceChoice(device.id, device.name), device.name)
    missing = choice.name or choice.id
    return Resolved(choice, default, f"„{missing}“ fehlt, aufgenommen wird vom Windows-Standard „{default}“")


def _device_entries(devices: list[InputDevice], remembered: DeviceChoice | None) -> list[tuple[str, DeviceChoice]]:
    entries = [(WINDOWS_DEFAULT, DeviceChoice())]
    entries += [(device.name, DeviceChoice(device.id, device.name)) for device in devices]
    if remembered is not None and not remembered.is_default and not any(
        (remembered.id and choice.id == remembered.id) or choice.name == remembered.name
        for _label, choice in entries[1:]
    ):
        entries.append(((remembered.name or remembered.id or "?") + MISSING_SUFFIX, remembered))
    return entries


def microphone_options(
    inputs: list[InputDevice], remembered: DeviceChoice | None
) -> list[tuple[str, DeviceChoice | None]]:
    """„Wie Diktat-Mikrofon“ (None) first, then Windows-Standard and the inputs."""
    return [(SAME_AS_DICTATION, None), *_device_entries(inputs, remembered)]


def counterpart_options(
    apps: list[MeetingApp], outputs: list[InputDevice], remembered: DeviceChoice
) -> list[tuple[str, CounterpartSource]]:
    options = [
        (APP_PREFIX + app.label, CounterpartSource("app", pid=app.pid, label=app.label)) for app in apps
    ]
    options += [
        (DEVICE_PREFIX + label, CounterpartSource("device", device=choice, label=label))
        for label, choice in _device_entries(outputs, remembered)
    ]
    return options


def default_counterpart(
    options: list[tuple[str, CounterpartSource]], apps: list[MeetingApp], remembered: DeviceChoice
) -> int:
    """Teams when it runs, otherwise the last Wiedergabegerät (or the Windows-Standard)."""
    teams = {app.pid for app in apps if app.exe.lower() in TEAMS_EXES}
    for index, (_label, source) in enumerate(options):
        if source.kind == "app" and source.pid in teams:
            return index
    for index, (_label, source) in enumerate(options):
        if source.kind == "device" and source.device == remembered:
            return index
    return next(index for index, (_l, source) in enumerate(options) if source.kind == "device")


def microphone_line(selected: DeviceChoice | None, dictation: DeviceChoice, inputs) -> tuple[Resolved, str]:
    """Resolved Besprechungs-Mikrofon and the line shown under the field."""
    resolved = resolve_device(dictation if selected is None else selected, inputs)
    if resolved.hint:
        return resolved, resolved.hint
    prefix = "wie Diktat-Mikrofon · " if selected is None else ""
    return resolved, f"{prefix}aufgenommen wird: {resolved.name}"


def counterpart_line(source: CounterpartSource, outputs) -> tuple[CounterpartSource, str]:
    """Source for the helper and the line shown under the field."""
    if source.kind == "app":
        return source, f"nur der Ton von {source.label}, ohne andere Systemtöne"
    resolved = resolve_device(source.device, outputs)
    line = resolved.hint or f"aufgenommen wird: {resolved.name}"
    return CounterpartSource("device", device=resolved.choice, label=resolved.name), line


def meeting_title(text: str) -> str | None:
    """Title for the engine: trimmed and cut to its limit; empty means the standard title."""
    return text.strip()[:TITLE_MAX_LENGTH].strip() or None


def start_allowed(consent: bool, sources_ready: bool, busy: bool) -> bool:
    """„Aufnahme starten“ only with Einwilligungsbestätigung."""
    return consent and sources_ready and not busy


class ConsentDialog:
    def __init__(
        self,
        root,
        settings: ClientSettings,
        *,
        load_sources: Callable[[], MeetingSources],
        dispatch: Callable[[Callable[[], None]], None],
        on_start: Callable[[MeetingRequest, DeviceChoice | None, DeviceChoice], None],
        on_close: Callable[[], None],
    ) -> None:
        import tkinter as tk
        import tkinter.font as tkfont

        self._tk = tk
        self._settings = settings
        self._on_start = on_start
        self._on_close = on_close
        self._sources: MeetingSources | None = None
        self._mic_options = microphone_options([], settings.meeting_microphone)
        self._source_options: list[tuple[str, CounterpartSource]] = []
        self._busy = False
        self._colours = c = palette(apps_use_light_theme())
        sans, _mono = font_families(tkfont.families(root))
        self._font = (sans, 10)
        self._bold = (sans, 10, "bold")
        self._title_font = (sans, 12, "bold")
        self._label_font = (sans, 8, "bold")
        self._meta_font = (sans, 9)

        self.window = window = tk.Toplevel(root, bg=c["card"])
        window.title("VOXA – Besprechung starten")
        window.resizable(False, False)
        window.protocol("WM_DELETE_WINDOW", self.close)
        self._build()
        window.bind("<Escape>", lambda _e: self.close())
        window.lift()
        window.focus_force()

        def load() -> None:
            try:
                sources = load_sources()
            except Exception as exc:
                sources = MeetingSources([], [], [], False, f"Geräte nicht lesbar: {exc}")
            dispatch(lambda: self._set_sources(sources))

        threading.Thread(target=load, name="voxa-meeting-sources", daemon=True).start()

    # -- layout -----------------------------------------------------------------

    def _build(self) -> None:
        tk, c, window = self._tk, self._colours, self.window
        body = tk.Frame(window, bg=c["card"], padx=24, pady=20)
        body.pack(fill="both", expand=True)
        tk.Label(body, text="Besprechung starten", font=self._title_font, bg=c["card"],
                 fg=c["fg"]).pack(anchor="w", pady=(0, 4))
        tk.Label(body, text="Aufgenommen werden zwei Spuren: Ich und Gegenüber.", font=self._meta_font,
                 bg=c["card"], fg=c["muted"]).pack(anchor="w")
        tk.Label(body, text=HEADSET_HINT, font=self._meta_font, bg=c["card"], fg=c["muted"],
                 wraplength=400, justify="left").pack(anchor="w", pady=(2, 0))

        self._section(body, "TITEL (OPTIONAL)")
        self._title_var = tk.StringVar()
        tk.Entry(
            body, textvariable=self._title_var, font=self._font, bg=c["input"], fg=c["fg"],
            insertbackground=c["fg"], relief="flat", bd=0, highlightthickness=1,
            highlightbackground=c["input_border"], highlightcolor=c["primary"],
        ).pack(fill="x", ipady=6)
        self._hint(body, tk.StringVar(value=TITLE_HINT))

        self._section(body, "BESPRECHUNGS-MIKROFON")
        self._mic_var = tk.StringVar(value=SAME_AS_DICTATION)
        self._mic_menu = self._option_menu(body, self._mic_var)
        self._mic_line = tk.StringVar()
        self._hint(body, self._mic_line)

        self._section(body, "GEGENÜBER")
        self._source_var = tk.StringVar(value="Geräte werden gelesen …")
        self._source_menu = self._option_menu(body, self._source_var)
        self._source_line = tk.StringVar()
        self._hint(body, self._source_line)

        self._echo_var = tk.BooleanVar(value=self._settings.meeting_echo_cancellation)
        self._checkbox(body, ECHO_TEXT, self._echo_var, None).pack(anchor="w", pady=(18, 0))
        self._hint(body, tk.StringVar(value=ECHO_HINT))

        self._consent_var = tk.BooleanVar(value=False)
        self._checkbox(body, CONSENT_TEXT, self._consent_var, self._update_button).pack(anchor="w", pady=(18, 0))

        self._error_var = tk.StringVar()
        tk.Label(body, textvariable=self._error_var, font=self._bold, bg=c["card"], fg=c["rec"],
                 wraplength=400, justify="left").pack(anchor="w", pady=(10, 0))

        buttons = tk.Frame(body, bg=c["card"])
        buttons.pack(fill="x", pady=(10, 0))
        self._start_button = tk.Button(
            buttons, text="●  Aufnahme starten", command=self._start, font=self._bold,
            relief="flat", bd=0, padx=14, pady=6, cursor="hand2",
        )
        self._start_button.pack(side="right")
        tk.Button(
            buttons, text="Abbrechen", command=self.close, font=self._font, bg=c["chip"], fg=c["fg"],
            activebackground=c["chip"], activeforeground=c["fg"], relief="flat", bd=0, padx=14,
            pady=6, cursor="hand2",
        ).pack(side="right", padx=(0, 8))
        self._mic_var.trace_add("write", lambda *_: self._update_lines())
        self._source_var.trace_add("write", lambda *_: self._update_lines())
        self._render_menus()
        self._update_button()

    def _section(self, parent, text: str) -> None:
        c = self._colours
        self._tk.Label(parent, text=text, font=self._label_font, bg=c["card"],
                       fg=c["label"]).pack(anchor="w", pady=(16, 6))

    def _checkbox(self, parent, text: str, variable, command):
        c = self._colours
        return self._tk.Checkbutton(
            parent, text=text, variable=variable, command=command,
            font=self._font, bg=c["card"], fg=c["fg"], activebackground=c["card"],
            activeforeground=c["fg"], selectcolor=c["input"], anchor="w", bd=0,
            highlightthickness=0, cursor="hand2",
        )

    def _hint(self, parent, variable) -> None:
        c = self._colours
        self._tk.Label(parent, textvariable=variable, font=self._meta_font, bg=c["card"], fg=c["muted"],
                       wraplength=400, justify="left").pack(anchor="w", pady=(4, 0))

    def _option_menu(self, parent, variable):
        c = self._colours
        menu = self._tk.OptionMenu(parent, variable, "")
        menu.configure(
            font=self._font, bg=c["input"], fg=c["fg"], activebackground=c["chip"],
            activeforeground=c["fg"], highlightthickness=1, highlightbackground=c["input_border"],
            relief="flat", anchor="w", bd=0, padx=8, pady=6, width=46,
        )
        menu["menu"].configure(bg=c["card"], fg=c["fg"], font=self._font)
        menu.pack(fill="x")
        return menu

    def _fill(self, menu, variable, labels: list[str]) -> None:
        items = menu["menu"]
        items.delete(0, "end")
        for label in labels:
            items.add_command(label=label, command=lambda value=label: variable.set(value))

    def _render_menus(self) -> None:
        self._fill(self._mic_menu, self._mic_var, [label for label, _ in self._mic_options])
        self._fill(self._source_menu, self._source_var, [label for label, _ in self._source_options])

    # -- state ------------------------------------------------------------------------

    def _set_sources(self, sources: MeetingSources) -> None:
        if not self.window.winfo_exists():
            return
        self._sources = sources
        settings = self._settings
        self._mic_options = microphone_options(sources.inputs, settings.meeting_microphone)
        remembered = settings.meeting_microphone
        self._mic_var.set(next(
            (label for label, choice in self._mic_options
             if choice is not None and remembered is not None
             and (choice == remembered or (remembered.id and choice.id == remembered.id))),
            SAME_AS_DICTATION,
        ))
        self._source_options = counterpart_options(sources.apps, sources.outputs, settings.meeting_playback)
        index = default_counterpart(self._source_options, sources.apps, settings.meeting_playback)
        self._source_var.set(self._source_options[index][0])
        self._render_menus()
        if not sources.available:
            self._error_var.set(sources.message or "Aufnahme-Helfer fehlt.")
        self._update_lines()
        self._update_button()

    def _selected_microphone(self) -> DeviceChoice | None:
        selected = self._mic_var.get()
        return next((choice for label, choice in self._mic_options if label == selected), None)

    def _selected_source(self) -> CounterpartSource | None:
        selected = self._source_var.get()
        return next((source for label, source in self._source_options if label == selected), None)

    def _update_lines(self) -> None:
        if self._sources is None:
            return
        _resolved, line = microphone_line(
            self._selected_microphone(), self._settings.dictation_microphone, self._sources.inputs
        )
        self._mic_line.set(line)
        source = self._selected_source()
        self._source_line.set(counterpart_line(source, self._sources.outputs)[1] if source else "")

    def _update_button(self) -> None:
        c = self._colours
        ready = self._sources is not None and self._sources.available
        if start_allowed(self._consent_var.get(), ready, self._busy):
            self._start_button.configure(state="normal", bg=c["rec"], fg="#FFFFFF",
                                         activebackground=c["rec"], activeforeground="#FFFFFF")
        else:
            self._start_button.configure(state="disabled", bg=c["chip"], disabledforeground=c["muted"])

    def _start(self) -> None:
        ready = self._sources is not None and self._sources.available
        if not start_allowed(self._consent_var.get(), ready, self._busy):
            return
        selected_mic = self._selected_microphone()
        source = self._selected_source()
        if source is None:
            return
        resolved, _line = microphone_line(
            selected_mic, self._settings.dictation_microphone, self._sources.inputs
        )
        helper_source, _ = counterpart_line(source, self._sources.outputs)
        request = MeetingRequest(
            resolved.choice, helper_source, consent=True, titel=meeting_title(self._title_var.get()),
            echo_cancellation=self._echo_var.get(),
        )
        playback = source.device if source.kind == "device" else self._settings.meeting_playback
        self._busy = True
        self._error_var.set("")
        self._start_button.configure(text="Startet …")
        self._update_button()
        self._on_start(request, selected_mic, playback)

    # -- called by the app (Tk thread) ------------------------------------------------

    def failed(self, message: str) -> None:
        if not self.window.winfo_exists():
            return
        self._busy = False
        self._start_button.configure(text="●  Aufnahme starten")
        self._error_var.set(message)
        self._update_button()

    def close(self) -> None:
        if self.window.winfo_exists():
            self.window.destroy()
        self._on_close()
