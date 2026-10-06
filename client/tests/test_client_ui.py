"""Overlay texts, tray logo and menu, settings dialog helpers (no window is opened)."""

from __future__ import annotations

from pathlib import Path

from voxa_client.audio import InputDevice
from voxa_client.hotkey import parse_hotkey
from voxa_client.overlay import (
    INSERTED_HIDE_MS,
    NOTICE_HIDE_MS,
    REPLACED_HIDE_MS,
    cancelled_content,
    copied_content,
    error_content,
    format_duration,
    inserted_content,
    listening_content,
    nothing_heard_content,
    transcribing_content,
)
from voxa_client.settings import DeviceChoice
from voxa_client.settings_dialog import MISSING_SUFFIX, device_options, hotkey_from_tk
from voxa_client.theme import DARK, LIGHT, font_families
from voxa_client.tray import LOGO_HEIGHTS, logo_image


def test_overlay_states_follow_design():
    assert listening_content("Ctrl+D", False, None).subtitle == "Strg+D loslassen zum Einfügen"
    assert listening_content("Ctrl+D", True, None).subtitle == "Strg+D antippen zum Einfügen"
    assert listening_content("Ctrl+Shift+Space", False, None).subtitle == (
        "Strg+Umschalt+Space loslassen zum Einfügen"
    )
    assert listening_content("Ctrl+D", False, "Hinweis").subtitle == "Hinweis"
    assert transcribing_content(75.4).subtitle == "Aufnahme 1:15 · Wartezeit 0:00"
    inserted = inserted_content("Code", 1)
    assert (inserted.title, inserted.subtitle, inserted.hide_after_ms) == ("Eingefügt", "Code · 1 Wort", 1500)
    assert INSERTED_HIDE_MS == 1500
    error = error_content("Engine nicht erreichbar")
    assert (error.title, error.hide_after_ms) == ("Nicht eingefügt", None)  # stays until clicked
    assert listening_content("Ctrl+D", False, None).hide_after_ms is None


def test_format_duration():
    assert format_duration(0.2) == "0:00"
    assert format_duration(9.6) == "0:10"
    assert format_duration(600) == "10:00"


def test_logo_has_five_spectrum_columns():
    image = logo_image(light=True, size=28)
    assert image.size == (28, 28) and image.mode == "RGBA"
    middle_row = [image.getpixel((x, 14)) for x in range(28)]
    colours = []
    for pixel in middle_row:
        hex_colour = "#{:02X}{:02X}{:02X}".format(*pixel[:3])
        if pixel[3] and hex_colour not in colours:
            colours.append(hex_colour)
    assert colours == list(LIGHT["spectrum"])
    assert len(LOGO_HEIGHTS) == 5
    assert logo_image(light=False).getpixel((32, 32))[:3] == tuple(
        int(DARK["spectrum"][2][i:i + 2], 16) for i in (1, 3, 5)
    )


def test_tray_menu_entries():
    from voxa_client.app import ClientApp

    app = ClientApp.__new__(ClientApp)
    labels = [entry.text() for entry in ClientApp.menu_entries(app)]
    assert labels == [
        "Einstellungen", "Letztes Diktat erneut senden", "Web-UI öffnen", "Log-Ordner öffnen",
        "Letzte Besprechung öffnen", "Besprechung starten…", "Beenden",
    ]


def test_hotkey_from_tk_events():
    assert hotkey_from_tk("d", 0x0004) == "Strg+D"
    assert hotkey_from_tk("space", 0x0004 | 0x0001) == "Strg+Umschalt+Space"
    assert hotkey_from_tk("F9", 0x20000) == "Alt+F9"
    assert hotkey_from_tk("Control_L", 0x0004) is None
    assert hotkey_from_tk("adiaeresis", 0x0004) is None
    assert str(parse_hotkey(hotkey_from_tk("d", 0x0004))) == "Ctrl+D"  # stored as before


def test_settings_dialog_has_no_personal_suggestion():
    import voxa_client.settings as settings
    import voxa_client.settings_dialog as dialog

    source = Path(dialog.__file__).read_text(encoding="utf-8")
    assert "stefan" not in source.lower()
    assert not hasattr(settings, "EXCLUSION_SUGGESTION")


def test_device_options_put_windows_default_first_and_keep_missing_device():
    devices = [InputDevice("{a}", "Webcam", True), InputDevice("{b}", "Headset")]
    options = device_options(devices, DeviceChoice("{b}", "Headset"))
    assert [label for label, _ in options] == ["Windows-Standard", "Webcam", "Headset"]
    assert options[0][1].is_default
    missing = device_options(devices, DeviceChoice("{c}", "USB-Mikrofon"))
    assert missing[-1] == ("USB-Mikrofon" + MISSING_SUFFIX, DeviceChoice("{c}", "USB-Mikrofon"))


def test_fonts_fall_back_to_windows():
    assert font_families(["Segoe UI", "Consolas"]) == ("Segoe UI", "Consolas")
    assert font_families(["Geist", "Geist Mono"]) == ("Geist", "Geist Mono")


def test_waiting_time_counts_up_and_says_when_the_engine_is_slow():
    assert transcribing_content(3.2, 1.4).subtitle == "Aufnahme 0:03 · Wartezeit 0:01"
    assert transcribing_content(3.2, 4.4).subtitle == "Aufnahme 0:03 · Wartezeit 0:04"
    slow = transcribing_content(3.2, 5.0)
    assert slow.subtitle == "Wartezeit 0:05 · Engine langsam – Modell wird ggf. geladen"
    assert slow.title == "Transkribiert" and slow.hide_after_ms is None


def test_notices_and_clipboard_results():
    cancelled = cancelled_content()
    assert (cancelled.title, cancelled.hide_after_ms) == ("Diktat verworfen", NOTICE_HIDE_MS)
    nothing = nothing_heard_content()
    assert (nothing.title, nothing.hide_after_ms) == ("Nichts gehört", NOTICE_HIDE_MS)
    copied = copied_content(3)
    assert (copied.title, copied.subtitle) == ("In der Zwischenablage", "3 Wörter")
    replaced = inserted_content("Code", 2, replaced=True)
    assert replaced.subtitle == "Code · 2 Wörter · Zwischenablage überschrieben"
    assert replaced.hide_after_ms == REPLACED_HIDE_MS > INSERTED_HIDE_MS
