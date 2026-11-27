"""Local client settings as JSON in the user profile (%APPDATA%\\VOXA\\client.json).

Every field has a default; a missing file gives the defaults silently, an
unreadable file or an invalid field gives the default plus a hint. To add a
setting, add a field to `ClientSettings` and a reader to `_FIELD_READERS`.
"""

from __future__ import annotations

import json
import os
from collections.abc import Callable
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from urllib.parse import urlparse

from .hotkey import DEFAULT_HOTKEY, HotkeyError, parse_hotkey

DEFAULT_ENGINE_URL = "http://127.0.0.1:8080"


@dataclass(frozen=True)
class DeviceChoice:
    """A chosen input device. Both empty means Windows-Standard."""

    id: str | None = None
    name: str | None = None

    @property
    def is_default(self) -> bool:
        return not self.id and not self.name


@dataclass(frozen=True)
class ClientSettings:
    hotkey: str = DEFAULT_HOTKEY
    exclusions: tuple[str, ...] = ()
    dictation_microphone: DeviceChoice = field(default_factory=DeviceChoice)
    engine_url: str = DEFAULT_ENGINE_URL
    # Last choice in the Einwilligungsdialog; None means „wie Diktat-Mikrofon“.
    meeting_microphone: DeviceChoice | None = None
    # Last Wiedergabegerät chosen as Gegenüber-Quelle (both empty = Windows-Standard).
    meeting_playback: DeviceChoice = field(default_factory=DeviceChoice)
    # Last choice of „Echo des Wiedergabegeräts entfernen“ in the Einwilligungsdialog.
    meeting_echo_cancellation: bool = True

    def with_changes(self, **changes) -> ClientSettings:
        return replace(self, **changes)

    def to_json(self) -> dict:
        data = asdict(self)
        data["exclusions"] = list(self.exclusions)
        return data


def default_path() -> Path:
    base = os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming")
    return Path(base) / "VOXA" / "client.json"


def normalize_engine_url(text: str) -> str:
    """Validated engine URL without trailing slash; ValueError with a German message."""
    url = (text or "").strip().rstrip("/")
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ValueError("Die Engine-URL muss mit http:// oder https:// beginnen, z. B. http://127.0.0.1:8080.")
    return url


def normalize_exclusions(items) -> tuple[str, ...]:
    result: list[str] = []
    for item in items:
        text = str(item).strip()
        if text and text.lower() not in (existing.lower() for existing in result):
            result.append(text)
    return tuple(result)


def matches_exclusion(process_name: str, title: str, exclusions) -> bool:
    """An entry matches the process name (with or without .exe) or a part of the window title."""
    process = process_name.lower()
    stem = process[:-4] if process.endswith(".exe") else process
    title = title.lower()
    for entry in exclusions:
        needle = entry.strip().lower()
        if not needle:
            continue
        if needle in (process, stem) or needle in title:
            return True
    return False


def _read_hotkey(value) -> str:
    return str(parse_hotkey(str(value)))


def _read_exclusions(value) -> tuple[str, ...]:
    if not isinstance(value, list):
        raise ValueError
    return normalize_exclusions(value)


def _read_device(value) -> DeviceChoice:
    if value is None:
        return DeviceChoice()
    if not isinstance(value, dict):
        raise ValueError
    device_id, name = value.get("id"), value.get("name")
    if not all(item is None or isinstance(item, str) for item in (device_id, name)):
        raise ValueError
    return DeviceChoice(device_id or None, name or None)


def _read_optional_device(value) -> DeviceChoice | None:
    return None if value is None else _read_device(value)


def _read_bool(value) -> bool:
    if not isinstance(value, bool):
        raise ValueError
    return value


_FIELD_READERS: dict[str, Callable] = {
    "hotkey": _read_hotkey,
    "exclusions": _read_exclusions,
    "dictation_microphone": _read_device,
    "engine_url": normalize_engine_url,
    "meeting_microphone": _read_optional_device,
    "meeting_playback": _read_device,
    "meeting_echo_cancellation": _read_bool,
}
_FIELD_LABELS = {
    "hotkey": "Diktat-Hotkey",
    "exclusions": "Ausnahmen",
    "dictation_microphone": "Diktat-Mikrofon",
    "engine_url": "Engine-URL",
    "meeting_microphone": "Besprechungs-Mikrofon",
    "meeting_playback": "Wiedergabegerät",
    "meeting_echo_cancellation": "Echounterdrückung",
}


def load_settings(path: Path | None = None) -> tuple[ClientSettings, str | None]:
    """Settings plus an optional hint for the user; never raises."""
    path = path or default_path()
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return ClientSettings(), None
    except OSError:
        return ClientSettings(), "Einstellungen nicht lesbar, Standardwerte aktiv."
    try:
        data = json.loads(raw)
    except ValueError:
        return ClientSettings(), "Einstellungsdatei beschädigt, Standardwerte aktiv."
    if not isinstance(data, dict):
        return ClientSettings(), "Einstellungsdatei beschädigt, Standardwerte aktiv."
    values: dict = {}
    invalid: list[str] = []
    for name, reader in _FIELD_READERS.items():
        if name not in data:
            continue
        try:
            values[name] = reader(data[name])
        except (ValueError, HotkeyError, TypeError):
            invalid.append(_FIELD_LABELS[name])
    hint = None
    if invalid:
        hint = f"Ungültig in den Einstellungen: {', '.join(invalid)}. Standardwert aktiv."
    return ClientSettings(**values), hint


def save_settings(settings: ClientSettings, path: Path | None = None) -> None:
    """Atomic write (temp file, then replace)."""
    path = path or default_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(
        json.dumps(settings.to_json(), ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    os.replace(temporary, path)
