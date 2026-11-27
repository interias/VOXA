"""Besprechung: Einwilligung first, then the capture helper, upload and local buffer.

Flow (CONTEXT.md, ADR 0004): only a request with the Einwilligungsbestätigung
creates the Besprechung in the engine and starts `VoxaCapture.exe record`. Each
`abschnitt` event goes to one upload thread, which sends the Abschnitte in
arrival order and deletes a file as soon as the engine confirmed it (202 new,
200 duplicate). While the engine is away the files stay in the work directory
and are delivered later with backoff; the recording goes on. After the helper
ended, the remaining Abschnitte are delivered, then `beenden` is called and the
empty work directory is removed. A Besprechung without any delivered Abschnitt
is deleted instead (the engine refuses `beenden` without Abschnitte).

Engine away at the start: the recording starts anyway under a local id, the
journal keeps `id: null` and the title. On the first contact the upload thread
creates the Besprechung, writes its id into the journal before the first
upload (so it is never created twice) and delivers all Abschnitte.

After `beenden` a `TranscriptWatch` asks for the status every 5 s (at most
30 min) and tells the user „Transkript fertig“ or „Transkript fehlgeschlagen“.

Work directory: %LOCALAPPDATA%\\VOXA\\besprechungen\\<id> (local, not roaming;
an hour is about 600 MB). A small journal (`besprechung.json`) keeps the id,
the engine URL and `start_seconds` of every Abschnitt not yet confirmed, plus
the end of the last reported Abschnitt per Spur. Abschnitte of one Spur are
contiguous (the helper fills gaps with silence), so a file the client never
heard of (client crashed, helper finished on EOF) or a repaired `.part`
continues at that end; its length comes from the WAV header. On the next start
`recover_meetings` delivers such leftovers if the Besprechung still `laeuft`
in the engine. If it no longer takes Abschnitte (`wird_transkribiert`,
`fertig`, `fehler`) or the engine does not know it (404), they go to a new
Besprechung „… (wiederhergestellt)“. Audio the engine has not confirmed is
deleted only when the user discarded the Besprechung in the Web-UI.

Threads: the controller's worker (engine call to create, helper start), one
reader per helper process (stdout events), one upload thread per Besprechung,
one status thread per ended Besprechung, and the recovery thread. The view is
called from these threads.
"""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import subprocess
import threading
import time
import uuid
import wave
from collections import deque
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Protocol

from .audio import CREATE_NO_WINDOW, HELPER, SILENCE_RMS
from .engine import UNREACHABLE, EngineClient, EngineError, EngineRejected, EngineUnavailable
from .settings import DeviceChoice

logger = logging.getLogger(__name__)

TRACKS = ("eigene", "gegenueber")
TRACK_LABELS = {"eigene": "Ich", "gegenueber": "Gegenüber"}
SPUR_NAMES = {"eigene": "Eigene Spur", "gegenueber": "Gegenüber-Spur"}
SECTION_NAME = re.compile(r"^(eigene|gegenueber)-(\d{5,})\.wav$", re.IGNORECASE)
JOURNAL_NAME = "besprechung.json"
JOURNAL_WRITE_TRIES = 20  # about one second

# Besprechungs-Apps found by process name; the first ones are Teams (default source).
MEETING_APPS = {"ms-teams.exe": "Teams", "teams.exe": "Teams (klassisch)", "zoom.exe": "Zoom"}
TEAMS_EXES = ("ms-teams.exe", "teams.exe")

IDLE, STARTING, RECORDING, FINISHING = "idle", "starting", "recording", "finishing"

TITLE_MAX_LENGTH = 200  # as the engine allows
RESTORED_SUFFIX = " (wiederhergestellt)"
# The engine no longer takes Abschnitte, but the user did not discard the Besprechung.
RESTORABLE_STATUS = ("wird_transkribiert", "fertig", "fehler")
GONE = "unbekannt"  # 404 at the recovery: restored as well, so no audio is lost
DISCARDED_TEXT = "Besprechung wurde in der Web-UI verworfen – lokale Dateien entfernt."
LOCAL_START_TEXT = "Engine nicht erreichbar – wird lokal aufgenommen und später übergeben."
NO_AUDIO_TEXT = "Besprechung ohne Ton – nichts übergeben."
LAST_MEETING_HINT = "Im Tray-Menü: „Letzte Besprechung öffnen“."
POLL_INTERVAL_SECONDS = 5.0
POLL_LIMIT_SECONDS = 30 * 60.0


def start_failure(exc: EngineError) -> str:
    """What the user reads when the engine refused or missed the start of a Besprechung."""
    if isinstance(exc, EngineUnavailable):
        action = "Engine starten" if str(exc) == UNREACHABLE else "Engine prüfen"
        return f"{exc}. {action} und erneut versuchen."
    if isinstance(exc, EngineRejected):
        return f"Engine lehnt ab: {str(exc).rstrip('.')}. Engine-URL in den Einstellungen prüfen."
    return f"{str(exc).rstrip('.')}. Engine-URL in den Einstellungen prüfen."


def restored_title(snapshot: dict) -> str:
    """Title of the new Besprechung for Abschnitte the old one no longer takes."""
    base = snapshot.get("titel")
    if not base:  # the engine's standard title, as the Web-UI shows it
        try:
            created = datetime.fromisoformat(str(snapshot["erstellt_am"]).replace("Z", "+00:00")).astimezone()
        except (KeyError, ValueError):
            created = datetime.now()
        base = f"Besprechung vom {created.strftime('%d.%m.%Y')}"
    return base[: TITLE_MAX_LENGTH - len(RESTORED_SUFFIX)].rstrip() + RESTORED_SUFFIX


def transcript_text(snapshot: dict) -> str | None:
    """Notification for a final status after `beenden`; None while it is still running."""
    status = snapshot.get("status")
    if status == "fertig":
        return f"Transkript fertig. {LAST_MEETING_HINT}"
    if status == "fehler":
        reason = str(snapshot.get("fehlergrund") or "").rstrip(".")
        return f"Transkript fehlgeschlagen{': ' + reason if reason else ''}. {LAST_MEETING_HINT}"
    return None


def meetings_root() -> Path:
    base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    return Path(base) / "VOXA" / "besprechungen"


def default_backoff(attempt: int) -> float:
    """Seconds before the next try: 1, 2, 4, 8, 16, then every 30 s."""
    return min(30.0, 2.0 ** (attempt - 1))


def meter_level(rms: float) -> float:
    """Display level 0..1 for an RMS value (same curve as the Diktat-Overlay)."""
    return min(1.0, max(0.0, float(rms)) / 0.244) ** 0.5


# -- Stumm-Warnung ------------------------------------------------------------

# The helper reports `rms` normalised to 0..1; SILENCE_RMS (Diktat check) is in 16-bit sample units.
SILENCE_LEVEL = SILENCE_RMS / 32768.0
SILENT_FROM_START_SECONDS = 180.0  # a Spur that never had sound this long after the start
SILENT_AFTER_SOUND_SECONDS = 600.0  # a Spur quiet this long in a row
SILENCE_TRACK_NAMES = {"eigene": "Eigene Spur", "gegenueber": "Gegenüber-Spur"}
SILENCE_HINTS = {"eigene": "Mikrofon prüfen", "gegenueber": "Quelle prüfen"}


def silence_seconds(last_sound: float | None, now: float) -> float | None:
    """How long a Spur has been silent in the sense of the Stumm-Warnung, None while it is not.

    Silent: no sound 3 min after the start, or 10 min in a row without sound after sound.
    The seconds count from the start resp. from the last sound.
    """
    if last_sound is None:
        return now if now >= SILENT_FROM_START_SECONDS else None
    quiet = now - last_sound
    return quiet if quiet >= SILENT_AFTER_SOUND_SECONDS else None


def silence_text(track: str, seconds: float) -> str:
    return f"{SILENCE_TRACK_NAMES[track]} ohne Ton seit {int(seconds // 60)} min – {SILENCE_HINTS[track]}"


class LevelWatch:
    """Per Besprechung: the Stumm-Warnung state and the seconds with sound of each Spur."""

    def __init__(self) -> None:
        self.last_sound: dict[str, float | None] = {track: None for track in TRACKS}
        self.sound_seconds = {track: 0.0 for track in TRACKS}
        self.silent = {track: False for track in TRACKS}
        self.texts: dict[str, str] = {}
        self._previous = 0.0

    def feed(self, at: float, levels: dict[str, float]) -> dict[str, float | None]:
        """Take one Pegel event; returns the silence seconds per Spur (None: not silent)."""
        span = max(0.0, at - self._previous)
        self._previous = at
        result = {}
        for track in TRACKS:
            if levels[track] > SILENCE_LEVEL:
                self.last_sound[track] = at
                self.sound_seconds[track] += span
            result[track] = silence_seconds(self.last_sound[track], at)
        return result


# -- Gegenüber-Quelle --------------------------------------------------------


@dataclass(frozen=True)
class MeetingApp:
    """A Besprechungs-App with the PID of its main process (the helper takes the tree)."""

    pid: int
    label: str
    exe: str


def main_process(pid: int, processes: Iterable[tuple[int, int, str]]) -> tuple[int, int, str] | None:
    """Main process for an audio-session PID.

    Teams plays through a WebView2 child; the helper needs the top `ms-teams.exe`
    of the chain. Walks up the parents: the topmost known Besprechungs-App wins,
    otherwise the topmost process with the same name (e.g. a browser's main process).
    """
    by_pid = {entry[0]: entry for entry in processes}
    start = by_pid.get(pid)
    if start is None:
        return None
    known = start if start[2].lower() in MEETING_APPS else None
    same = start
    seen = {start[0]}
    current = start
    while current[1] in by_pid and current[1] not in seen:
        current = by_pid[current[1]]
        seen.add(current[0])
        if current[2].lower() in MEETING_APPS:
            known = current
        if current[2].lower() == start[2].lower():
            same = current
    return known or same


def find_meeting_apps(processes: list[tuple[int, int, str]], sessions: Iterable = ()) -> list[MeetingApp]:
    """Running Besprechungs-Apps (Teams first) plus other apps with an audio session."""
    by_pid = {entry[0]: entry for entry in processes}
    found: dict[int, MeetingApp] = {}
    order = list(MEETING_APPS)
    for pid, parent, exe in sorted(processes, key=lambda e: order.index(e[2].lower())
                                   if e[2].lower() in MEETING_APPS else len(order)):
        name = exe.lower()
        if name not in MEETING_APPS:
            continue
        parent_entry = by_pid.get(parent)
        if parent_entry is not None and parent_entry[2].lower() == name:
            continue  # a child of the same app
        found.setdefault(pid, MeetingApp(pid, MEETING_APPS[name], exe))
    for session in sessions:
        if session.pid <= 0:
            continue
        entry = main_process(session.pid, processes)
        if entry is None or entry[0] in found:
            continue
        label = MEETING_APPS.get(entry[2].lower()) or _app_name(entry[2])
        found[entry[0]] = MeetingApp(entry[0], label, entry[2])
    return list(found.values())


def _app_name(exe: str) -> str:
    return exe[:-4] if exe.lower().endswith(".exe") else exe


@dataclass(frozen=True)
class CounterpartSource:
    """Gegenüber-Quelle: a Besprechungs-App (PID) or a Wiedergabegerät."""

    kind: str  # "app" | "device"
    pid: int | None = None
    device: DeviceChoice = field(default_factory=DeviceChoice)
    label: str = ""


@dataclass(frozen=True)
class MeetingRequest:
    microphone: DeviceChoice
    counterpart: CounterpartSource
    consent: bool  # Einwilligungsbestätigung
    titel: str | None = None  # None: the engine's standard title
    echo_cancellation: bool = True  # `--aec on|off` for the capture helper


def helper_arguments(out_dir: Path, request: MeetingRequest, section_seconds: float | None = None) -> list[str]:
    """Arguments for `VoxaCapture.exe record` (without the program itself)."""
    args = ["record", "--out", str(out_dir), "--mic", request.microphone.id or "default"]
    source = request.counterpart
    if source.kind == "app":
        if not source.pid:
            raise ValueError("Besprechungs-App ohne Prozess")
        args += ["--gegenueber", "app", "--pid", str(source.pid)]
    else:
        args += ["--gegenueber", "device", "--device", source.device.id or "default"]
    if section_seconds is not None:
        args += ["--section-seconds", f"{section_seconds:g}"]
    args += ["--aec", "on" if request.echo_cancellation else "off"]
    return args


# -- texts for helper events -------------------------------------------------


def started_devices(event: dict) -> dict[str, str]:
    """Spur -> name of the device or app really used (from `gestartet`)."""
    result = {}
    for track in TRACKS:
        info = (event.get("tracks") or {}).get(track) or {}
        if info.get("source") == "app":
            process = str(info.get("process_name") or "")
            result[track] = MEETING_APPS.get(process.lower() + ".exe") or process or "Besprechungs-App"
        else:
            result[track] = str(info.get("name") or "Windows-Standard")
    return result


def source_log_text(info: dict, device: str) -> str:
    """Source of a Spur for client.log: app with process name and PID, or the device (named `device`)."""
    if info.get("source") == "app":
        return f"App {info.get('process_name') or '?'} (PID {info.get('pid') or '?'})"
    return f"{device} „{info.get('name') or 'Windows-Standard'}“"


def device_change_text(event: dict) -> str:
    label = TRACK_LABELS.get(event.get("track"), str(event.get("track")))
    new, old = event.get("new_name") or "?", event.get("old_name")
    reason = event.get("reason")
    if reason == "geraet_fehlt":
        return f"{label}: gewähltes Gerät fehlt, nutze Windows-Standard „{new}“"
    if reason == "standard_geaendert":
        return f"{label}: Windows-Standard gewechselt, jetzt „{new}“"
    return f"{label}: „{old or '?'}“ getrennt, jetzt „{new}“"


def error_text(event: dict) -> str | None:
    """Short German text for a `fehler` event; None when it needs no display."""
    code, track = event.get("code"), event.get("track")
    spur = SPUR_NAMES.get(track)
    if code == "befehl":
        return None
    if code == "ausgabe":
        return "Schreibfehler, Aufnahme beendet (Platte voll?)"
    if code == "geraet":
        if event.get("fatal"):
            if track == "eigene":
                return "Besprechungs-Mikrofon lässt sich nicht öffnen"
            if track == "gegenueber":
                return "Gegenüber-Quelle lässt sich nicht öffnen"
            return "Gerät lässt sich nicht öffnen"
        if spur:
            return f"{spur}: kein Gerät, die Spur bleibt still"
        return "Gerätewechsel werden nicht erkannt"
    if code == "aec" and not event.get("fatal"):
        return None  # the recording goes on without it; only client.log
    if code == "spur" and spur:
        return f"{spur} ist still: Aufnahme dieser Spur abgebrochen"
    if code == "argumente":
        return "Aufnahme-Helfer: ungültige Argumente"
    return "Fehler im Aufnahme-Helfer"


def aec_summary(aec: dict) -> str:
    """The `aec` block of `beendet` for client.log."""
    def number(key: str, unit: str, digits: int = 1) -> str:
        value = aec.get(key)
        return "?" if value is None else f"{value:.{digits}f} {unit}"

    failed = aec.get("failed_at_seconds")
    return (
        f"Echounterdrückung: Dämpfung {number('erle_db', 'dB')} über {aec.get('windows', 0)} Fenster, "
        f"Versatz {number('delay_ms', 'ms')}, Drift {number('drift_ms_per_min', 'ms/min', 2)}, "
        f"Sprünge {aec.get('delay_jumps', 0)}, Neustarts {aec.get('restarts', 0)}, "
        f"Ausfall {'keiner' if failed is None else f'nach {failed:.0f} s'}"
    )


# -- journal and leftovers -----------------------------------------------------


@dataclass(frozen=True)
class Section:
    track: str
    index: int
    file: Path
    start_seconds: float


class Journal:
    """`besprechung.json` in the work directory; written atomically on each change."""

    def __init__(self, path: Path, data: dict) -> None:
        self.path = path
        self._data = data
        self._lock = threading.Lock()

    @classmethod
    def create(
        cls, directory: Path, meeting_id: str | None, engine_url: str, titel: str | None = None
    ) -> Journal:
        """`meeting_id` None: the engine was away, the upload thread creates the Besprechung."""
        journal = cls(directory / JOURNAL_NAME, {
            "id": meeting_id,
            "engine_url": engine_url,
            "titel": titel,
            "delivered": False,  # an Abschnitt reached the engine
            "tracks": {track: {"next_index": 0, "next_start": 0.0} for track in TRACKS},
            "sections": {},
        })
        journal._write()
        return journal

    @classmethod
    def load(cls, directory: Path) -> Journal | None:
        path = directory / JOURNAL_NAME
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            meeting_id = data.get("id", 0)  # null: not created in the engine yet
            if not (meeting_id is None or isinstance(meeting_id, str)) or not isinstance(data.get("sections"), dict):
                return None
            for track in TRACKS:
                data.setdefault("tracks", {}).setdefault(track, {"next_index": 0, "next_start": 0.0})
            # Older journals: any recorded Abschnitt may have reached the engine.
            data.setdefault("delivered", any(int(info["next_index"]) for info in data["tracks"].values()))
            return cls(path, data)
        except (OSError, ValueError, AttributeError, KeyError, TypeError):
            return None

    @property
    def meeting_id(self) -> str | None:
        return self._data["id"]

    @property
    def engine_url(self) -> str:
        return self._data.get("engine_url") or ""

    @property
    def titel(self) -> str | None:
        return self._data.get("titel")

    @property
    def delivered(self) -> bool:
        return bool(self._data.get("delivered"))

    def assign(self, meeting_id: str) -> None:
        """The engine created the Besprechung; written before the first upload goes there."""
        with self._lock:
            self._data["id"] = meeting_id
            self._data["delivered"] = False
            self._write()

    def restore(self, titel: str) -> None:
        """The Besprechung takes no more Abschnitte: the rest goes to a new one with `titel`."""
        with self._lock:
            self._data.update(id=None, titel=titel, delivered=False)
            self._write()

    def mark_delivered(self) -> None:
        with self._lock:
            if not self._data.get("delivered"):
                self._data["delivered"] = True
                self._write()

    def next_for(self, track: str) -> tuple[int, float]:
        with self._lock:
            info = self._data["tracks"][track]
            return int(info["next_index"]), float(info["next_start"])

    def record(self, section: Section, duration: float) -> None:
        with self._lock:
            self._data["sections"][section.file.name] = {
                "track": section.track, "index": section.index, "start_seconds": section.start_seconds,
            }
            info = self._data["tracks"][section.track]
            if section.index >= int(info["next_index"]):
                info["next_index"] = section.index + 1
                info["next_start"] = round(section.start_seconds + duration, 6)
            self._write()

    def confirm(self, section: Section) -> None:
        with self._lock:
            self._data["sections"].pop(section.file.name, None)
            self._write()

    def pending(self) -> list[Section]:
        """Recorded but unconfirmed Abschnitte whose file still exists, in time order."""
        with self._lock:
            items = [
                Section(entry["track"], int(entry["index"]), self.path.parent / name,
                        float(entry["start_seconds"]))
                for name, entry in self._data["sections"].items()
            ]
        return sorted((s for s in items if s.file.is_file()), key=lambda s: (s.start_seconds, s.track))

    def known(self, name: str) -> bool:
        with self._lock:
            return name in self._data["sections"]

    def remove(self) -> None:
        self.path.unlink(missing_ok=True)

    def _write(self) -> None:
        temporary = self.path.with_name(self.path.name + ".tmp")
        temporary.write_text(json.dumps(self._data, ensure_ascii=False), encoding="utf-8")
        for attempt in range(JOURNAL_WRITE_TRIES):
            try:
                os.replace(temporary, self.path)
                return
            except PermissionError:  # Windows: a reader (virus scanner, indexer) has it open
                if attempt == JOURNAL_WRITE_TRIES - 1:
                    raise
                time.sleep(0.05)


def wav_seconds(path: Path) -> float:
    with wave.open(str(path), "rb") as wav_file:
        return wav_file.getnframes() / float(wav_file.getframerate())


def run_repair(files: list[Path], run: Callable = subprocess.run, helper: Path = HELPER) -> set[Path]:
    """`VoxaCapture.exe repair`; returns the files the helper reported as repaired."""
    if not files or not helper.is_file():
        return set()
    try:
        result = run(
            [str(helper), "repair", *map(str, files)], capture_output=True, text=True,
            encoding="utf-8", timeout=60, creationflags=CREATE_NO_WINDOW,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        logger.warning("Reparatur nicht möglich: %s", exc)
        return set()
    repaired = set()
    for line in result.stdout.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if event.get("event") == "repariert":
            repaired.add(Path(event["file"]))
    return repaired


def collect_leftovers(directory: Path, journal: Journal, repair: Callable[[list[Path]], set[Path]]) -> list[Section]:
    """Abschnitte in `directory` the journal does not know yet, in time order.

    `.part` files are repaired and renamed first. A file continues where the
    previous Abschnitt of its Spur ended (Spuren are contiguous). Files with no
    audio frames are deleted, files older than the journal's last Abschnitt are
    left alone (their position is unknown).
    """
    parts = sorted(directory.glob("*.wav.part"))
    if parts:
        repaired = {path.resolve() for path in repair(parts)}
        for part in parts:
            target = part.with_name(part.name[: -len(".part")])
            if part.resolve() in repaired and not target.exists():
                try:
                    part.replace(target)
                except OSError as exc:
                    logger.warning("%s nicht umbenannt: %s", part, exc)
    found: dict[str, list[tuple[int, Path]]] = {track: [] for track in TRACKS}
    for path in directory.iterdir():
        match = SECTION_NAME.match(path.name)
        if match and not journal.known(path.name):
            found[match.group(1).lower()].append((int(match.group(2)), path))
    sections: list[Section] = []
    for track, files in found.items():
        next_index, next_start = journal.next_for(track)
        for index, path in sorted(files):
            if index < next_index:
                logger.warning("%s: Lage unbekannt, bleibt liegen", path)
                continue
            try:
                duration = wav_seconds(path)
            except (OSError, wave.Error, EOFError, ZeroDivisionError) as exc:
                logger.warning("%s nicht lesbar: %s", path, exc)
                continue
            section = Section(track, index, path, next_start)
            journal.record(section, duration)
            if duration <= 0:
                path.unlink(missing_ok=True)  # no audio in it
                journal.confirm(section)
            else:
                sections.append(section)
            next_index, next_start = journal.next_for(track)
    return sorted(sections, key=lambda s: (s.start_seconds, s.track))


def remove_if_empty(directory: Path, journal: Journal) -> bool:
    """Remove journal and directory when no other file is left; True when gone."""
    try:
        others = [path for path in directory.iterdir() if path.name != JOURNAL_NAME]
    except OSError:
        return not directory.exists()
    if others:
        return False
    try:
        journal.remove()
        directory.rmdir()
    except OSError as exc:
        logger.warning("%s nicht entfernt: %s", directory, exc)
        return False
    return True


# -- upload -------------------------------------------------------------------


@dataclass(frozen=True)
class UploadResult:
    ok: bool
    message: str
    meeting_id: str | None = None  # the ended Besprechung (ok)
    discarded: bool = False  # nothing reached the engine: deleted there, nothing to keep


class _Unreadable(Exception):
    """The file of an Abschnitt cannot be read (OSError while uploading it)."""


class Uploader:
    """One thread: creates the Besprechung if needed, Abschnitte in order, then `beenden`.

    Retries while the engine is away. Without any delivered Abschnitt the
    Besprechung is deleted instead of ended.
    """

    def __init__(
        self,
        engine: Callable[[], EngineClient],
        journal: Journal,
        *,
        on_progress: Callable[[int, bool], None] = lambda pending, offline: None,
        on_done: Callable[[UploadResult], None] = lambda result: None,
        on_created: Callable[[str], None] = lambda meeting_id: None,
        backoff: Callable[[int], float] = default_backoff,
    ) -> None:
        self._engine = engine
        self._journal = journal
        self._on_progress = on_progress
        self._on_done = on_done
        self._on_created = on_created
        self._backoff = backoff
        self._pending: deque[Section] = deque()
        self._cond = threading.Condition()
        self._finishing = False
        self._closed = False
        self._done = False  # `on_done` was called
        self.offline = False  # last try found the engine away
        self.lost = 0
        self._thread = threading.Thread(target=self._run, name="voxa-meeting-upload", daemon=True)
        self._thread.start()

    @property
    def pending(self) -> int:
        with self._cond:
            return len(self._pending)

    def add(self, section: Section) -> None:
        with self._cond:
            self._pending.append(section)
            self._cond.notify_all()

    def finish(self) -> None:
        """Deliver what is queued, then call `beenden`."""
        with self._cond:
            self._finishing = True
            self._cond.notify_all()

    def close(self) -> None:
        """Stop without finishing (client quits); queued files stay for the next start."""
        with self._cond:
            self._closed = True
            self._cond.notify_all()

    def join(self, timeout: float | None = None) -> None:
        self._thread.join(timeout)

    @property
    def running(self) -> bool:
        return self._thread.is_alive()

    def _sleep(self, seconds: float) -> bool:
        """Wait for the next try; True when closed meanwhile."""
        with self._cond:
            return self._cond.wait_for(lambda: self._closed, timeout=seconds)

    def _discard(self, meeting_id: str | None) -> None:
        """No Abschnitt reached the engine: `beenden` would be refused, so delete it."""
        if meeting_id is None:
            return  # never created
        try:
            self._engine().besprechung_loeschen(meeting_id)
        except EngineRejected as exc:  # already gone: nothing to deliver anyway
            logger.warning("Besprechung %s nicht gelöscht: %s", meeting_id, exc)

    def _run(self) -> None:
        """`on_done` comes in any case, except after `close`; journal and files then stay."""
        try:
            self._deliver()
        except Exception as exc:  # e.g. the journal cannot be written
            logger.exception("Upload abgebrochen")
            if not self._closed:
                self._finish(UploadResult(False, f"Upload abgebrochen: {exc}"))

    def _finish(self, result: UploadResult) -> None:
        if self._done:  # a failing result handler must not report a second result
            return
        self._done = True
        self._on_done(result)

    def _deliver(self) -> None:
        attempt = 0
        while True:
            with self._cond:
                self._cond.wait_for(lambda: self._pending or self._finishing or self._closed)
                if self._closed:
                    return
                section = self._pending[0] if self._pending else None
            meeting_id = self._journal.meeting_id
            try:
                if section is None and not self._journal.delivered:
                    self._discard(meeting_id)
                    self._finish(UploadResult(False, NO_AUDIO_TEXT, discarded=True))
                    return
                if meeting_id is None:
                    # Into the journal before the first upload: never created twice.
                    meeting_id = self._engine().besprechung_anlegen(self._journal.titel)
                    self._journal.assign(meeting_id)
                    self._on_created(meeting_id)
                if section is not None:
                    try:
                        self._engine().abschnitt_hochladen(
                            meeting_id, section.track, section.index, section.file, section.start_seconds
                        )
                    except OSError as exc:  # only reading the Abschnitt, never a journal error
                        raise _Unreadable(exc) from exc
                else:
                    self._engine().besprechung_beenden(meeting_id)
            except EngineUnavailable as exc:
                attempt += 1
                self.offline = True
                logger.info("Engine weg (%s), Versuch %d", exc, attempt)
                self._on_progress(self.pending, True)
                if self._sleep(self._backoff(attempt)):
                    return
                continue
            except EngineRejected as exc:
                logger.warning("Engine lehnt ab: %s", exc)
                self._finish(UploadResult(False, f"Engine nimmt die Besprechung nicht an: {exc}"))
                return
            except _Unreadable as exc:  # the file vanished or is unreadable: skip it, never delete it
                logger.warning("Abschnitt %s nicht lesbar: %s", section.file, exc)
                self.lost += 1
                attempt = 0
                with self._cond:
                    self._pending.popleft()
                self._on_progress(self.pending, False)
                continue
            except Exception as exc:
                logger.exception("Upload fehlgeschlagen")  # e.g. the journal: files stay, never discarded
                self._finish(UploadResult(False, f"Upload fehlgeschlagen: {exc}"))
                return
            attempt = 0
            self.offline = False
            if section is None:
                message = "Besprechung übergeben, Transkript wird erstellt."
                if self.lost:
                    message += f" {self.lost} Abschnitt(e) waren lokal nicht mehr lesbar."
                self._finish(UploadResult(True, message, meeting_id))
                return
            self._journal.mark_delivered()  # before the file goes: a crash then never deletes the Besprechung
            try:
                section.file.unlink(missing_ok=True)  # delete first: a crash then never resends stale data
            except OSError as exc:
                logger.warning("%s nicht gelöscht: %s", section.file, exc)
            self._journal.confirm(section)
            with self._cond:
                self._pending.popleft()
            self._on_progress(self.pending, False)


class TranscriptWatch:
    """One thread after `beenden`: asks for the status every 5 s, at most 30 min.

    Ends at `fertig` or `fehler` (with a notification), at `abgebrochen`, when
    the Besprechung is gone (404) or another refusal, at the time limit and on `stop`.
    """

    def __init__(
        self,
        engine: EngineClient,
        meeting_id: str,
        notify: Callable[[str], None],
        *,
        interval: float = POLL_INTERVAL_SECONDS,
        limit: float = POLL_LIMIT_SECONDS,
        clock: Callable[[], float] = time.monotonic,
        wait: Callable[[float], bool] | None = None,
    ) -> None:
        self.engine = engine
        self._meeting_id = meeting_id
        self._notify = notify
        self._interval = interval
        self._limit = limit
        self._clock = clock
        self._stopped = threading.Event()
        self._wait = wait or self._stopped.wait  # True when stopped meanwhile
        self._thread = threading.Thread(target=self._run, name="voxa-meeting-status", daemon=True)
        self._thread.start()

    @property
    def running(self) -> bool:
        return self._thread.is_alive()

    def stop(self) -> None:
        self._stopped.set()

    def join(self, timeout: float | None = None) -> None:
        self._thread.join(timeout)

    def _run(self) -> None:
        started = self._clock()
        while not self._wait(self._interval) and not self._stopped.is_set():
            try:
                snapshot = self.engine.besprechung_abrufen(self._meeting_id)
            except EngineUnavailable:
                snapshot = {}
            except EngineRejected as exc:
                logger.info("Status von %s nicht mehr abrufbar: %s", self._meeting_id, exc)
                return
            except Exception as exc:  # e.g. the engine client was closed meanwhile
                logger.warning("Status von %s nicht abrufbar: %s", self._meeting_id, exc)
                return
            text = transcript_text(snapshot)
            if text is not None:
                self._notify(text)
                return
            if snapshot.get("status") == "abgebrochen":
                return
            if self._clock() - started >= self._limit:
                logger.info("Transkript von %s nach %.0f min nicht fertig, keine Meldung",
                            self._meeting_id, self._limit / 60)
                return


# -- helper process -------------------------------------------------------------


def popen_helper(args: list[str], helper: Path = HELPER):
    """Start `VoxaCapture.exe`; stdin stays open (EOF stops the recording)."""
    if not helper.is_file():
        raise FileNotFoundError(f"Aufnahme-Helfer fehlt: {helper}")
    process = subprocess.Popen(
        [str(helper), *args], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
        stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace", bufsize=1,
        creationflags=CREATE_NO_WINDOW,
    )

    def drain() -> None:
        for line in process.stderr:
            logger.info("VoxaCapture: %s", line.rstrip())

    threading.Thread(target=drain, name="voxa-capture-stderr", daemon=True).start()
    return process


class MeetingView(Protocol):
    """Einwilligungsdialog and Besprechungs-Overlay; callable from any thread."""

    def start_failed(self, message: str) -> None: ...
    def started(self, devices: dict[str, str]) -> None: ...
    def levels(self, me: float, them: float) -> None: ...
    def device_changed(self, track: str, name: str, message: str) -> None: ...
    def silence(self, track: str, text: str | None) -> None: ...
    def problem(self, message: str) -> None: ...
    def upload(self, pending: int, offline: bool) -> None: ...
    def stopping(self) -> None: ...
    def finished(self, ok: bool, message: str) -> None: ...


@dataclass
class _Session:
    directory: Path
    journal: Journal
    uploader: Uploader
    process: object = None
    started: bool = False
    start_error: str | None = None
    exit_code: int | None = None
    problems: list[str] = field(default_factory=list)
    rejected: UploadResult | None = None
    fatal_reported: bool = False  # a fatal `fehler` already told the user
    killed: bool = False  # did not end after `stop`
    done: threading.Event = field(default_factory=threading.Event)  # stdout closed, process waited
    engine: object = None  # client for the journal's engine URL, kept when the settings change
    levels: LevelWatch = field(default_factory=LevelWatch)
    began: float = field(default_factory=time.monotonic)  # clock for Pegel events without `seconds`


# The helper waits up to 10 s for its Spuren after `stop`; give it a bit more.
STOP_TIMEOUT_SECONDS = 15.0
# Recovery leaves a younger `.part` alone: a helper of the crashed client may still write it.
PART_SETTLE_SECONDS = 10.0
PART_WAIT_LIMIT_SECONDS = 60.0  # per Besprechung and start; then it is skipped until the next start


class MeetingController:
    """One Besprechung at a time: idle -> starting -> recording -> finishing -> idle."""

    def __init__(
        self,
        *,
        engine: Callable[[], EngineClient],
        view: MeetingView,
        notify: Callable[[str], None] = lambda message: None,
        on_state: Callable[[], None] = lambda: None,
        start_process: Callable[[list[str]], object] = popen_helper,
        repair: Callable[[list[Path]], set[Path]] = run_repair,
        root: Callable[[], Path] = meetings_root,
        backoff: Callable[[int], float] = default_backoff,
        section_seconds: float | None = None,
        stop_timeout: float = STOP_TIMEOUT_SECONDS,
        watch: Callable[..., TranscriptWatch] = TranscriptWatch,
    ) -> None:
        self._stop_timeout = stop_timeout
        self._watch = watch
        self._watches: list[TranscriptWatch] = []
        self._last: tuple[EngineClient, str] | None = None  # last ended Besprechung
        self._engine = engine
        self._view = view
        self._notify = notify
        self._on_state = on_state
        self._start_process = start_process
        self._repair = repair
        self._root = root
        self._backoff = backoff
        self._section_seconds = section_seconds
        self._lock = threading.Lock()
        self._state = IDLE
        self._session: _Session | None = None
        self._stop_requested = False
        self._shutting_down = False
        self._worker: threading.Thread | None = None

    @property
    def state(self) -> str:
        return self._state

    @property
    def last_meeting_url(self) -> str | None:
        """Web-UI page of the last ended Besprechung; None before the first one."""
        last = self._last
        return last[0].besprechung_url(last[1]) if last is not None else None

    def uses(self, engine: EngineClient) -> bool:
        """The running Besprechung, or a status query, still sends to this engine client."""
        session = self._session
        if session is not None and session.engine is engine:
            return True
        return any(watch.engine is engine and watch.running for watch in self._watches)

    def _set_state(self, state: str) -> None:
        self._state = state
        self._on_state()

    # -- commands (any thread) ---------------------------------------------------

    def start(self, request: MeetingRequest) -> bool:
        """Start a Besprechung; refused without Einwilligungsbestätigung or while one runs."""
        if not request.consent:
            return False
        with self._lock:
            if self._state != IDLE:
                return False
            self._stop_requested = False
            self._set_state(STARTING)
        self._worker = threading.Thread(
            target=self._start, args=(request,), name="voxa-meeting-start", daemon=True
        )
        self._worker.start()
        return True

    def stop(self) -> None:
        with self._lock:
            self._stop_requested = True
            session = self._session
        if session is not None and session.process is not None:
            self._request_stop(session)

    def shutdown(self) -> None:
        """Client quits: stop the helper and wait (bounded) until it closed its Abschnitte.

        Nothing more is uploaded; the recovery at the next start delivers the files.
        """
        self._shutting_down = True
        for watch in self._watches:
            watch.stop()
        session = self._session
        if session is None:
            return
        session.uploader.close()
        if session.process is None:
            return
        self._send_stop(session.process)
        if not session.done.wait(self._stop_timeout):
            self._kill(session)
            session.done.wait(2.0)

    def _request_stop(self, session: _Session) -> None:
        """`stop` plus a watchdog: a helper that does not end in time is killed."""
        self._send_stop(session.process)
        timer = threading.Timer(self._stop_timeout, self._kill_if_hung, args=(session,))
        timer.daemon = True
        timer.start()

    def _kill_if_hung(self, session: _Session) -> None:
        if not session.done.is_set():
            logger.warning("Aufnahme-Helfer endet nicht nach stop, wird beendet")
            self._kill(session)

    @staticmethod
    def _kill(session: _Session) -> None:
        session.killed = True
        try:
            session.process.kill()  # closes stdout: the reader sees EOF
        except OSError:
            pass

    # -- worker ---------------------------------------------------------------------

    def _start(self, request: MeetingRequest) -> None:
        engine = self._engine()
        try:
            helper_arguments(Path("."), request, self._section_seconds)  # validate before the engine call
        except ValueError as exc:
            self._fail_start(str(exc))
            return
        try:
            meeting_id = engine.besprechung_anlegen(request.titel)
        except EngineUnavailable as exc:
            # Recorded locally under a local id; the upload thread creates it later.
            logger.info("%s: Besprechung wird lokal aufgenommen", exc)
            meeting_id = None
        except EngineError as exc:
            self._fail_start(start_failure(exc))
            return
        directory = self._root() / (meeting_id or uuid.uuid4().hex)
        try:
            directory.mkdir(parents=True, exist_ok=True)
            journal = Journal.create(directory, meeting_id, engine.base_url, request.titel)
        except OSError as exc:
            self._abandon(engine, meeting_id, directory)
            self._fail_start(f"Arbeitsverzeichnis nicht nutzbar: {exc}")
            return
        # The whole Besprechung goes to this engine, even if the URL changes meanwhile.
        uploader = Uploader(
            lambda: engine, journal, on_progress=self._view.upload,
            on_done=self._uploaded, on_created=self._created, backoff=self._backoff,
        )
        session = _Session(directory, journal, uploader, engine=engine)
        try:
            process = self._start_process(helper_arguments(directory, request, self._section_seconds))
        except OSError as exc:
            uploader.close()
            journal.remove()
            self._abandon(engine, meeting_id, directory)
            self._fail_start(str(exc) if isinstance(exc, FileNotFoundError) else
                             f"Aufnahme-Helfer nicht startbar: {exc}")
            return
        session.process = process
        with self._lock:
            self._session = session
            stop_now = self._stop_requested
        if stop_now:
            self._request_stop(session)
        self._read(session)

    def _fail_start(self, message: str) -> None:
        with self._lock:
            self._session = None
            self._set_state(IDLE)
        self._view.start_failed(message)

    def _abandon(
        self, engine: EngineClient, meeting_id: str | None, directory: Path, recorded: bool = False
    ) -> None:
        """Start failed: without audio the Besprechung is deleted, so no „Abgebrochen“ stays.

        If the helper already reported an Abschnitt, it is only discarded (`abbrechen`).
        Without an id it was never created in the engine.
        """
        try:
            if meeting_id is None:
                pass
            elif recorded:
                engine.besprechung_abbrechen(meeting_id)
            else:
                engine.besprechung_loeschen(meeting_id)
        except EngineError as exc:
            logger.warning("Besprechung %s nicht verworfen: %s", meeting_id, exc)
        try:
            directory.rmdir()
        except OSError:
            pass

    @staticmethod
    def _send_stop(process) -> None:
        try:
            process.stdin.write("stop\n")
            process.stdin.flush()
        except (OSError, ValueError):
            pass  # helper already gone

    def _read(self, session: _Session) -> None:
        for line in session.process.stdout:
            line = line.strip()
            if not line:
                continue
            try:
                event = json.loads(line)
            except ValueError:
                logger.warning("Unlesbare Zeile vom Aufnahme-Helfer: %s", line[:200])
                continue
            try:
                self._handle(session, event)
            except Exception:
                logger.exception("Ereignis des Aufnahme-Helfers nicht verarbeitet: %s", line[:200])
        code = session.process.wait()
        if session.exit_code is None:
            session.exit_code = code
        session.done.set()
        self._ended(session)

    def _handle(self, session: _Session, event: dict) -> None:
        kind = event.get("event")
        if kind == "gestartet":
            session.started = True
            self._set_state(RECORDING)
            self._view.started(started_devices(event))
            tracks = event.get("tracks") or {}
            logger.info("Besprechung gestartet: Gegenüber-Quelle %s, Besprechungs-Mikrofon %s, Echounterdrückung %s",
                        source_log_text(tracks.get("gegenueber") or {}, "Wiedergabegerät"),
                        source_log_text(tracks.get("eigene") or {}, "Gerät"),
                        "an" if (tracks.get("eigene") or {}).get("aec") else "aus")
            if session.journal.meeting_id is None:
                self._view.problem(LOCAL_START_TEXT)
                self._notify(LOCAL_START_TEXT)
        elif kind == "pegel":
            me = (event.get("eigene") or {}).get("rms", 0.0)
            them = (event.get("gegenueber") or {}).get("rms", 0.0)
            self._view.levels(meter_level(me), meter_level(them))
            at = event.get("seconds")
            at = float(at) if at is not None else time.monotonic() - session.began
            self._watch_silence(session, at, {"eigene": me, "gegenueber": them})
        elif kind == "abschnitt":
            section = Section(
                str(event["track"]), int(event["index"]), Path(event["file"]), float(event["start_seconds"])
            )
            session.journal.record(section, float(event.get("duration_seconds") or 0.0))
            session.uploader.add(section)
            self._view.upload(session.uploader.pending, session.uploader.offline)
        elif kind == "geraet_gewechselt":
            logger.info("Besprechung: %s", device_change_text(event))
            self._view.device_changed(
                str(event.get("track")), str(event.get("new_name") or "?"), device_change_text(event)
            )
        elif kind == "fehler":
            text = error_text(event)
            logger.warning("VoxaCapture fehler: %s", event)
            if event.get("fatal"):
                session.fatal_reported = True
            if text is None:
                return
            if not session.started:
                session.start_error = session.start_error or text
            else:
                session.problems.append(text)
                self._view.problem(text)
        elif kind == "beendet":
            session.exit_code = int(event.get("exit_code") or 0)
            aec = ((event.get("tracks") or {}).get("eigene") or {}).get("aec")
            if aec:
                logger.info("Besprechung: %s", aec_summary(aec))

    def _watch_silence(self, session: _Session, at: float, levels: dict[str, float]) -> None:
        state = session.levels
        for track, seconds in state.feed(at, levels).items():
            if seconds is None:
                if state.silent[track]:
                    state.silent[track] = False
                    state.texts.pop(track, None)
                    logger.info("Besprechung: %s wieder mit Ton (Stumm-Warnung Ende)", SILENCE_TRACK_NAMES[track])
                    self._view.silence(track, None)
                continue
            text = silence_text(track, seconds)
            if not state.silent[track]:
                state.silent[track] = True
                logger.warning("Besprechung: Stumm-Warnung Beginn: %s", text)
            if text != state.texts.get(track):
                state.texts[track] = text
                self._view.silence(track, text)

    def _log_levels(self, session: _Session) -> None:
        logger.info("Besprechung beendet, Sekunden mit Ton über der Stille-Schwelle: %s", ", ".join(
            f"{SILENCE_TRACK_NAMES[track]} {session.levels.sound_seconds[track]:.0f} s" for track in TRACKS))

    def _ended(self, session: _Session) -> None:
        if session.started:
            self._log_levels(session)
        if self._shutting_down:
            return
        if not session.started:
            session.uploader.close()
            recorded = any(session.journal.next_for(track)[0] for track in TRACKS)
            session.journal.remove()
            self._abandon(session.engine, session.journal.meeting_id, session.directory, recorded)
            code = session.exit_code
            self._fail_start(session.start_error or f"Aufnahme-Helfer beendet (Exit {code})")
            return
        with self._lock:
            rejected = session.rejected
            if rejected is None:
                self._set_state(FINISHING)
        if rejected is not None:
            self._complete(session, rejected)
            return
        self._view.stopping()
        if session.killed:
            self._report(session, "Aufnahme-Helfer reagierte nicht und wurde beendet")
        elif session.exit_code and not session.fatal_reported:
            self._report(session, f"Aufnahme-Helfer mit Fehler beendet (Code {session.exit_code})")
        # Leftover .part files (write error, crash, kill) are repaired and delivered.
        for section in collect_leftovers(session.directory, session.journal, self._repair):
            session.uploader.add(section)
        self._view.upload(session.uploader.pending, session.uploader.offline)
        session.uploader.finish()

    def _report(self, session: _Session, text: str) -> None:
        session.problems.append(text)
        self._view.problem(text)
        self._notify(text)

    def _created(self, meeting_id: str) -> None:
        """The upload thread created the Besprechung after a start without engine."""
        logger.info("Besprechung %s in der Engine angelegt", meeting_id)
        session = self._session
        if session is not None and session.started:
            self._view.problem(session.problems[-1] if session.problems else "")  # drop the local-start hint

    def _uploaded(self, result: UploadResult) -> None:
        session = self._session
        if session is None:
            return
        with self._lock:
            if self._state != FINISHING:
                # Rejected while recording: the helper keeps running until the user stops it.
                session.rejected = result
        if session.rejected is result:
            text = f"{result.message} Lokale Dateien bleiben liegen."
            self._view.problem(text)
            self._notify(text)
            return
        self._complete(session, result)

    def _complete(self, session: _Session, result: UploadResult) -> None:
        message = result.message
        if not (result.ok or result.discarded) or not remove_if_empty(session.directory, session.journal):
            message += f" Lokale Dateien bleiben in {session.directory}."
        if result.ok and session.problems:
            message += f" Hinweis: {session.problems[-1]}."
        with self._lock:
            if result.ok and result.meeting_id is not None:
                self._last = (session.engine, result.meeting_id)
            self._session = None
            self._set_state(IDLE)
        self._view.finished(result.ok, message)
        self._notify(message)
        if result.ok and result.meeting_id is not None and not self._shutting_down:
            self._watches = [watch for watch in self._watches if watch.running]
            self._watches.append(self._watch(session.engine, result.meeting_id, self._notify))


# -- recovery after a crash ----------------------------------------------------------


def recover_meetings(
    *,
    root: Path,
    engine_for: Callable[[str], EngineClient],
    notify: Callable[[str], None],
    repair: Callable[[list[Path]], set[Path]] = run_repair,
    backoff: Callable[[int], float] = default_backoff,
    sleep: Callable[[float], None] | None = None,
    clock: Callable[[], float] = time.time,
) -> None:
    """Deliver Abschnitte left behind by a crash; runs once at client start (blocking).

    A Besprechung that still `laeuft` (or was never created) gets its Abschnitte
    and is ended; one in `RESTORABLE_STATUS` or unknown to the engine (404)
    hands them to a new Besprechung „… (wiederhergestellt)“; without any
    delivered Abschnitt it is deleted. One discarded in the Web-UI
    (`abgebrochen`) loses its local files, with one notification. For any other
    case the user is told where the files are. Waits for the
    engine with backoff (it may start after the client at logon), and for
    `.part` files younger than `PART_SETTLE_SECONDS`.
    """
    sleep = sleep or threading.Event().wait
    try:
        directories = sorted(path for path in root.iterdir() if path.is_dir())
    except OSError:
        return
    for directory in directories:
        try:
            _recover_one(directory, engine_for, notify, repair, backoff, sleep, clock)
        except Exception:
            logger.exception("Wiederaufnahme von %s fehlgeschlagen", directory)
            notify(f"Nicht gelieferte Besprechung in {directory}")


def _created_at(directory: Path) -> str:
    """When the work directory was made (Windows: creation time), for the standard title."""
    try:
        stamp = directory.stat().st_ctime
    except OSError:
        stamp = time.time()
    return datetime.fromtimestamp(stamp, timezone.utc).isoformat()


def _part_wait(directory: Path, now: float) -> float:
    """Seconds until every `.part` in `directory` is `PART_SETTLE_SECONDS` old; 0 when none is younger."""
    wait = 0.0
    for part in directory.glob("*.wav.part"):
        try:
            wait = max(wait, PART_SETTLE_SECONDS - (now - part.stat().st_mtime))
        except OSError:
            continue  # gone meanwhile
    return wait


def _recover_one(directory, engine_for, notify, repair, backoff, sleep, clock) -> None:
    journal = Journal.load(directory)
    if journal is None:
        try:
            directory.rmdir()  # empty leftover of a failed start
        except OSError:
            notify(f"Unbekannte Besprechungsdateien in {directory}")
        return
    engine = engine_for(journal.engine_url)
    attempt, waiting_told = 0, False
    snapshot: dict = {}
    # Without an id (engine away at the start) the Uploader creates the Besprechung.
    status = "laeuft" if journal.meeting_id is None else None
    while status is None:
        try:
            snapshot = engine.besprechung_abrufen(journal.meeting_id)
            status = snapshot.get("status")
        except EngineUnavailable:
            attempt += 1
            if not waiting_told:
                notify("Nicht gelieferte Besprechung gefunden, warte auf die Engine.")
                waiting_told = True
            sleep(backoff(attempt))
        except EngineRejected as exc:
            if exc.status == 404:  # the engine no longer knows it (e.g. database reset): keep the audio
                status = GONE
                snapshot = {"titel": journal.titel, "erstellt_am": _created_at(directory)}
            else:
                status = f"unbekannt ({exc})"
    restored = None
    if status != "laeuft":
        has_audio = any(SECTION_NAME.match(p.name) or p.name.endswith(".part") for p in directory.iterdir())
        if not has_audio and remove_if_empty(directory, journal):
            return  # the crash came after the last confirmation: nothing lost
        if status == "abgebrochen":  # the user discarded it in the Web-UI
            try:
                shutil.rmtree(directory)
            except OSError as exc:
                logger.warning("%s nicht entfernt: %s", directory, exc)
                notify(f"Besprechung wurde in der Web-UI verworfen. Lokale Dateien liegen noch in {directory}.")
                return
            notify(DISCARDED_TEXT)
            return
        if status not in RESTORABLE_STATUS + (GONE,):
            notify(f"Besprechung nicht nachgeliefert (Engine: {status}). Audiodateien liegen in {directory}.")
            return
        # It takes no more Abschnitte: they go to a new Besprechung (kept in the journal).
        restored = restored_title(snapshot)
        journal.restore(restored)
    # A young `.part` may still be written (the helper finishes on EOF): skip it, try later.
    # A file touched all the time (or dated in the future) waits only up to a limit.
    waited = 0.0
    while (wait := _part_wait(directory, clock())) > 0:
        if waited >= PART_WAIT_LIMIT_SECONDS:
            logger.warning("%s: .part wird noch geschrieben, nächster Start versucht es erneut", directory)
            return  # journal and files stay
        wait = min(wait, PART_WAIT_LIMIT_SECONDS - waited)
        sleep(wait)
        waited += wait
    sections = journal.pending() + collect_leftovers(directory, journal, repair)
    done = threading.Event()
    outcome: list[UploadResult] = []

    def finished(result: UploadResult) -> None:
        outcome.append(result)
        done.set()

    def progress(pending: int, offline: bool) -> None:
        nonlocal waiting_told
        if offline and not waiting_told:  # once per Besprechung, also without an id
            notify("Nicht gelieferte Besprechung gefunden, warte auf die Engine.")
            waiting_told = True

    uploader = Uploader(lambda: engine, journal, on_progress=progress, on_done=finished, backoff=backoff)
    for section in sorted(sections, key=lambda s: (s.start_seconds, s.track)):
        uploader.add(section)
    uploader.finish()
    while not done.wait(1.0):
        if not uploader.running:  # ended without a result: journal and files stay
            done.wait(1.0)
            break
    if not outcome:
        notify(f"Besprechung nicht nachgeliefert. Audiodateien liegen in {directory}.")
        return
    result = outcome[0]
    if (result.ok or result.discarded) and remove_if_empty(directory, journal):
        if result.discarded:
            notify(result.message)
        elif restored is not None:
            notify(f"Abgebrochene Besprechung als „{restored}“ nachgeliefert, Transkript wird erstellt.")
        else:
            notify("Abgebrochene Besprechung nachgeliefert, Transkript wird erstellt.")
    else:
        notify(f"{result.message} Audiodateien liegen in {directory}.")
