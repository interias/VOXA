"""Local settings: defaults, round trip, broken file, exclusions."""

from __future__ import annotations

import json

import pytest

from voxa_client.settings import (
    DEFAULT_ENGINE_URL,
    ClientSettings,
    DeviceChoice,
    default_path,
    load_settings,
    matches_exclusion,
    normalize_engine_url,
    save_settings,
)


def test_defaults_without_file(tmp_path):
    settings, hint = load_settings(tmp_path / "client.json")
    assert hint is None
    assert settings.hotkey == "Ctrl+D"
    assert settings.exclusions == ()
    assert settings.dictation_microphone.is_default
    assert settings.engine_url == DEFAULT_ENGINE_URL == "http://127.0.0.1:8080"


def test_default_path_is_in_appdata(monkeypatch, tmp_path):
    monkeypatch.setenv("APPDATA", str(tmp_path))
    assert default_path() == tmp_path / "VOXA" / "client.json"


def test_save_and_load_round_trip(tmp_path):
    path = tmp_path / "VOXA" / "client.json"
    settings = ClientSettings(
        hotkey="Ctrl+Shift+Space",
        exclusions=("STEFAN", "code.exe"),
        dictation_microphone=DeviceChoice("{0.0.1.00000000}.{abc}", "Headset (Jabra)"),
        engine_url="http://voxa.firma.local:8080",
    )
    save_settings(settings, path)
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["dictation_microphone"] == {"id": "{0.0.1.00000000}.{abc}", "name": "Headset (Jabra)"}
    assert load_settings(path) == (settings, None)
    assert not (path.parent / "client.json.tmp").exists()


@pytest.mark.parametrize("content", ["{kaputt", "[1, 2]", ""])
def test_broken_file_gives_defaults_and_hint(tmp_path, content):
    path = tmp_path / "client.json"
    path.write_text(content, encoding="utf-8")
    settings, hint = load_settings(path)
    assert settings == ClientSettings()
    assert "Standardwerte" in hint
    assert path.read_text(encoding="utf-8") == content  # left for the user to inspect


def test_invalid_field_falls_back_to_its_default(tmp_path):
    path = tmp_path / "client.json"
    path.write_text(json.dumps({
        "hotkey": "Shift+D",
        "exclusions": ["STEFAN", " ", "stefan"],
        "dictation_microphone": "Headset",
        "engine_url": "http://localhost:9000/",
        "unknown": 1,
    }), encoding="utf-8")
    settings, hint = load_settings(path)
    assert settings.hotkey == "Ctrl+D"
    assert settings.exclusions == ("STEFAN",)
    assert settings.dictation_microphone.is_default
    assert settings.engine_url == "http://localhost:9000"
    assert "Diktat-Hotkey" in hint and "Diktat-Mikrofon" in hint


def test_engine_url_validation():
    assert normalize_engine_url(" https://voxa/ ") == "https://voxa"
    with pytest.raises(ValueError):
        normalize_engine_url("127.0.0.1:8080")


@pytest.mark.parametrize(
    "process, title, entries, expected",
    [
        ("stefan.exe", "irgendwas", ["stefan.exe"], True),
        ("Stefan.exe", "", ["STEFAN"], True),
        ("pythonw.exe", "STEFAN – Sprechmodus", ["stefan"], True),
        ("chrome.exe", "Neuer Tab - Google Chrome", ["STEFAN"], False),
        ("code.exe", "main.py - VOXA", [], False),
        ("code.exe", "main.py", ["  "], False),
    ],
)
def test_matches_exclusion(process, title, entries, expected):
    assert matches_exclusion(process, title, entries) is expected
