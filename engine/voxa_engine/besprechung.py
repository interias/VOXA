"""Transkript pipeline for a Besprechung.

The client uploads finished Abschnitte of each Spur while the Besprechung runs.
A single worker thread transcribes them in arrival order (speaches is serial on
one GPU anyway). `beenden` queues the final step behind all Abschnitte received
so far: interleave the segments of all Spuren by time, store the Transkript and
delete all audio of the Besprechung.

An uploaded recording (`hochladen.py`) runs through the same pipeline: its
Umwandlung registers here, so the snapshot reports its progress and
`abbrechen` stops it.
"""

from __future__ import annotations

import json
import logging
import math
import queue
import re
import shutil
import sqlite3
import threading
import uuid
from collections.abc import Iterable
from pathlib import Path
from typing import Protocol

from .db import fachbegriffe_prompt, read_fachbegriffe
from .huellkurve import SCHRITT_SEKUNDEN, berechne_huellkurve
from .transcriber import Transcriber, TranscriberError

logger = logging.getLogger(__name__)

SPRECHER = {"eigene": "Ich", "gegenueber": "Gegenüber", "gemischt": None}
SPUREN = tuple(SPRECHER)
AUFGENOMMENE_SPUREN = ("eigene", "gegenueber")
TERMINAL_STATUS = ("fertig", "fehler", "abgebrochen")
TITEL_MAX = 200

_SUFFIX = re.compile(r"\.[A-Za-z0-9]{1,5}")
_BESPRECHUNG_ID = re.compile(r"[0-9a-f]{32}")  # uuid4().hex, see `anlegen`


class BesprechungError(Exception):
    """A request the pipeline rejects; `status_code` maps it to HTTP."""

    def __init__(self, status_code: int, detail: str) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


class Umwandlungsstand(Protocol):
    """An Umwandlung of an uploaded file as the pipeline sees it (see `hochladen.Umwandlung`)."""

    @property
    def aktiv(self) -> bool: ...

    def zustand(self) -> dict: ...

    def abbrechen(self) -> None: ...


class BesprechungPipeline:
    def __init__(
        self,
        connection: sqlite3.Connection,
        lock: threading.RLock,
        transcriber: Transcriber,
        audio_dir: Path,
        *,
        language: str,
        user_id: str,
    ) -> None:
        self._db = connection
        self._lock = lock
        self._transcriber = transcriber
        self._audio_dir = Path(audio_dir)
        self._language = language
        self._user_id = user_id
        self._jobs: queue.Queue[tuple[str, object] | None] = queue.Queue()
        self._subscribers: dict[str, list[queue.Queue[dict]]] = {}
        self._worker: threading.Thread | None = None
        self._umwandlungen: dict[str, Umwandlungsstand] = {}

    # -- lifecycle -----------------------------------------------------------

    def start(self) -> None:
        """Start the worker and resume work left over from a previous run.

        Audio left behind by a deletion that failed (e.g. a file still open) is
        removed now: of `fertig`, `abgebrochen` and deleted Besprechungen.
        """
        with self._lock:
            self._verwaistes_audio_loeschen()
            pending = self._db.execute(
                """SELECT a.id FROM abschnitte a
                   JOIN spuren s ON s.id = a.spur_id
                   JOIN besprechungen b ON b.id = s.besprechung_id
                   WHERE a.status = 'wartet'
                     AND b.status IN ('laeuft', 'wird_transkribiert')
                   ORDER BY a.id"""
            ).fetchall()
            closing = self._db.execute(
                "SELECT id FROM besprechungen WHERE status = 'wird_transkribiert'"
            ).fetchall()
        for row in pending:
            self._jobs.put(("abschnitt", row["id"]))
        for row in closing:
            self._jobs.put(("abschliessen", row["id"]))
        self._worker = threading.Thread(
            target=self._run, name="besprechung-worker", daemon=True
        )
        self._worker.start()

    def close(self, timeout: float = 5.0) -> None:
        if self._worker is not None:
            self._jobs.put(None)
            self._worker.join(timeout)
            self._worker = None

    def wait_idle(self) -> None:
        """Block until every queued job is done (for tests)."""
        self._jobs.join()

    # -- API operations ------------------------------------------------------

    def anlegen(self, titel: str | None = None, spuren: Iterable[str] | None = None) -> dict:
        spuren = list(spuren) if spuren is not None else list(AUFGENOMMENE_SPUREN)
        for art in spuren:
            if art not in SPUREN:
                raise BesprechungError(400, f"Unbekannte Spur: {art}")
        # Recorded: Eigene + Gegenüber-Spur; uploaded: one Gemischte Spur (CONTEXT.md).
        if sorted(spuren) not in (sorted(AUFGENOMMENE_SPUREN), ["gemischt"]):
            raise BesprechungError(400, "Ungültige Spuren.")
        titel = _titel(titel) if titel and titel.strip() else None
        besprechung_id = uuid.uuid4().hex
        with self._lock, self._db:
            self._db.execute(
                "INSERT INTO besprechungen (id, user_id, titel) VALUES (?, ?, ?)",
                (besprechung_id, self._user_id, titel),
            )
            self._db.executemany(
                "INSERT INTO spuren (besprechung_id, art) VALUES (?, ?)",
                [(besprechung_id, art) for art in spuren],
            )
            return self._snapshot(besprechung_id)

    def liste(self, suche: str = "") -> list[dict]:
        """Newest first; `suche` matches the stored title or any Transkript segment."""
        # `%` and `_` are literal; `casefold` (db.py) makes it case-insensitive beyond ASCII.
        muster = "%" + re.sub(r"[!%_]", lambda zeichen: "!" + zeichen.group(), suche.casefold()) + "%"
        with self._lock:
            rows = self._db.execute(
                """SELECT id FROM besprechungen b WHERE user_id = ? AND (
                       ? = '' OR casefold(titel) LIKE ? ESCAPE '!'
                       OR EXISTS (
                           SELECT 1 FROM transkript_segmente t
                           JOIN transkripte k ON k.id = t.transkript_id
                           WHERE k.besprechung_id = b.id AND casefold(t.text) LIKE ? ESCAPE '!'))
                   ORDER BY erstellt_am DESC, rowid DESC""",
                (self._user_id, suche, muster, muster),
            ).fetchall()
            return [self._snapshot(row["id"]) for row in rows]

    def abrufen(self, besprechung_id: str) -> dict:
        with self._lock:
            self._require(besprechung_id)
            return self._snapshot(besprechung_id)

    def umbenennen(self, besprechung_id: str, titel: str) -> dict:
        """Set the title in any status; empty or longer than `TITEL_MAX` is refused (422)."""
        titel = _titel(titel)
        with self._lock:
            self._require(besprechung_id)
            with self._db:
                self._db.execute(
                    "UPDATE besprechungen SET titel = ? WHERE id = ?", (titel, besprechung_id)
                )
            self._notify(besprechung_id)
            return self._snapshot(besprechung_id)

    def abschnitt_annehmen(
        self,
        besprechung_id: str,
        art: str,
        nummer: int,
        start_seconds: float,
        audio: bytes,
        filename: str | None = None,
        *,
        aus_datei: bool = False,
    ) -> tuple[dict, bool]:
        """Store an Abschnitt and queue it; return (abschnitt, created).

        Uploading the same (Besprechung, Spur, Nummer) again is a no-op. A
        Besprechung with an uploaded file takes Abschnitte only from its
        Umwandlung (`aus_datei`).
        """
        if not audio:
            raise BesprechungError(400, "Leere Audiodatei.")
        if nummer < 0 or start_seconds < 0:
            raise BesprechungError(400, "Nummer und start_seconds dürfen nicht negativ sein.")
        with self._lock:
            besprechung = self._require(besprechung_id)
            spur = self._db.execute(
                "SELECT id FROM spuren WHERE besprechung_id = ? AND art = ?",
                (besprechung_id, art),
            ).fetchone()
            if spur is None:
                raise BesprechungError(404, f"Spur {art} gehört nicht zu dieser Besprechung.")
            if besprechung_id in self._umwandlungen and not aus_datei:
                raise BesprechungError(
                    409, "Das Audio dieser Besprechung kommt aus einer hochgeladenen Datei."
                )
            existing = self._db.execute(
                "SELECT * FROM abschnitte WHERE spur_id = ? AND nummer = ?",
                (spur["id"], nummer),
            ).fetchone()
            if existing is not None:
                return _abschnitt_json(existing, besprechung_id, art), False
            if besprechung["status"] != "laeuft":
                raise BesprechungError(
                    409, f"Besprechung nimmt keine Abschnitte mehr an ({besprechung['status']})."
                )
            suffix = Path(filename or "").suffix
            name = f"{art}-{nummer:05d}{suffix if _SUFFIX.fullmatch(suffix) else '.wav'}"
            directory = self._audio_dir / besprechung_id
            directory.mkdir(parents=True, exist_ok=True)
            partial = directory / (name + ".part")
            partial.write_bytes(audio)
            partial.replace(directory / name)
            with self._db:
                cursor = self._db.execute(
                    """INSERT INTO abschnitte (spur_id, nummer, start_seconds, datei)
                       VALUES (?, ?, ?, ?)""",
                    (spur["id"], nummer, float(start_seconds), name),
                )
            row = self._db.execute(
                "SELECT * FROM abschnitte WHERE id = ?", (cursor.lastrowid,)
            ).fetchone()
            self._jobs.put(("abschnitt", row["id"]))
            self._notify(besprechung_id)
            return _abschnitt_json(row, besprechung_id, art), True

    def beenden(self, besprechung_id: str) -> dict:
        """Queue the Transkript behind all received Abschnitte.

        Failed Abschnitte and those still `wartet` are (re)queued, so one whose
        job got lost is not stuck; duplicate jobs are skipped by the worker.
        """
        with self._lock:
            status = self._require(besprechung_id)["status"]
            if status == "abgebrochen":
                raise BesprechungError(409, "Besprechung wurde abgebrochen.")
            if status in ("wird_transkribiert", "fertig"):
                return self._snapshot(besprechung_id)
            if status == "fehler" and not self._wiederholbar(besprechung_id):
                # e.g. a failed upload: no audio left, a retry would give an empty Transkript
                raise BesprechungError(409, "Es gibt kein Audio mehr, das transkribiert werden kann.")
            umwandlung = self._umwandlungen.get(besprechung_id)
            if umwandlung is not None and umwandlung.aktiv:
                raise BesprechungError(409, "Die hochgeladene Datei wird noch umgewandelt.")
            if not self._abschnitte_vorhanden(besprechung_id):
                # would give an empty "fertig"
                raise BesprechungError(
                    409, "Die Besprechung hat keine Abschnitte – verwerfen statt beenden."
                )
            with self._db:
                retry = self._db.execute(
                    """SELECT a.id FROM abschnitte a JOIN spuren s ON s.id = a.spur_id
                       WHERE s.besprechung_id = ? AND a.status IN ('fehler', 'wartet')
                       ORDER BY a.id""",
                    (besprechung_id,),
                ).fetchall()
                self._db.executemany(
                    "UPDATE abschnitte SET status = 'wartet', fehlergrund = NULL WHERE id = ?",
                    [(row["id"],) for row in retry],
                )
                self._db.execute(
                    """UPDATE besprechungen SET status = 'wird_transkribiert', fehlergrund = NULL,
                       beendet_am = COALESCE(beendet_am, strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
                       WHERE id = ?""",
                    (besprechung_id,),
                )
            for row in retry:
                self._jobs.put(("abschnitt", row["id"]))
            self._jobs.put(("abschliessen", besprechung_id))
            self._notify(besprechung_id)
            return self._snapshot(besprechung_id)

    def abbrechen(self, besprechung_id: str) -> dict:
        """Discard the Besprechung: no Transkript, all audio deleted.

        Never waits for the worker; a transcription in flight is dropped when it returns.
        The status is set under the lock; stopping ffmpeg (up to seconds) comes after it.
        """
        with self._lock:
            status = self._require(besprechung_id)["status"]
            if status == "fertig":
                raise BesprechungError(409, "Das Transkript liegt bereits vor.")
            if status == "abgebrochen":
                return self._snapshot(besprechung_id)
            umwandlung = self._umwandlungen.get(besprechung_id)
            with self._db:
                self._db.execute(
                    """UPDATE besprechungen SET status = 'abgebrochen', fehlergrund = NULL,
                       beendet_am = COALESCE(beendet_am, strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
                       WHERE id = ?""",
                    (besprechung_id,),
                )
                for table in ("abschnitt_segmente", "abschnitt_huellkurven"):
                    self._db.execute(
                        f"""DELETE FROM {table} WHERE abschnitt_id IN (
                               SELECT a.id FROM abschnitte a JOIN spuren s ON s.id = a.spur_id
                               WHERE s.besprechung_id = ?)""",
                        (besprechung_id,),
                    )
                self._db.execute(
                    """UPDATE abschnitte SET status = 'verworfen', datei = NULL
                       WHERE spur_id IN (SELECT id FROM spuren WHERE besprechung_id = ?)""",
                    (besprechung_id,),
                )
            self._notify(besprechung_id)
            snapshot = self._snapshot(besprechung_id)
        # Outside the lock, so other requests answer meanwhile; `abgebrochen`
        # already refuses new Abschnitte, nothing else writes into the directory.
        if umwandlung is not None:
            umwandlung.abbrechen()  # stops ffmpeg before its files are deleted
        self._delete_audio(besprechung_id)
        with self._lock:
            if self._db.execute(
                "SELECT 1 FROM besprechungen WHERE id = ?", (besprechung_id,)
            ).fetchone() is None:
                return snapshot  # deleted meanwhile: abbrechen itself succeeded
            return self._snapshot(besprechung_id)

    def loeschen(self, besprechung_id: str) -> None:
        """Delete the Besprechung for good: rows, Transkript, envelopes and remaining audio.

        A running Umwandlung or transcription is stopped first via `abbrechen`.
        """
        with self._lock:
            status = self._require(besprechung_id)["status"]
        if status not in TERMINAL_STATUS:
            self.abbrechen(besprechung_id)  # takes the lock itself, not while ffmpeg stops
        with self._lock:
            self._require(besprechung_id)
            with self._db:
                # Spuren, Abschnitte, segments, envelopes and the Transkript go by ON DELETE CASCADE.
                self._db.execute("DELETE FROM besprechungen WHERE id = ?", (besprechung_id,))
            self._umwandlungen.pop(besprechung_id, None)
            self._subscribers.pop(besprechung_id, None)
            self._delete_audio(besprechung_id)

    def erneut_transkribierbar(self, besprechung_id: str) -> bool:
        """`fehler` with audio left: `beenden` transcribes it again."""
        with self._lock:
            status = self._require(besprechung_id)["status"]
            return status == "fehler" and self._wiederholbar(besprechung_id)

    def transkript(self, besprechung_id: str) -> dict:
        with self._lock:
            self._require(besprechung_id)
            transkript = self._db.execute(
                "SELECT * FROM transkripte WHERE besprechung_id = ?", (besprechung_id,)
            ).fetchone()
            if transkript is None:
                raise BesprechungError(409, "Das Transkript liegt noch nicht vor.")
            rows = self._db.execute(
                """SELECT s.art, t.sprecher, t.start, t.end, t.text
                   FROM transkript_segmente t JOIN spuren s ON s.id = t.spur_id
                   WHERE t.transkript_id = ? ORDER BY t.position""",
                (transkript["id"],),
            ).fetchall()
        return {
            "besprechung_id": besprechung_id,
            "erstellt_am": transkript["erstellt_am"],
            "segmente": [
                {
                    "spur": row["art"],
                    "sprecher": row["sprecher"],
                    "start": row["start"],
                    "end": row["end"],
                    "text": row["text"],
                }
                for row in rows
            ],
        }

    def wellenform(self, besprechung_id: str) -> dict:
        """Envelope of every Spur on the Besprechung timeline, one value per `schritt`.

        Built from the stored Abschnitt envelopes, so it outlives the audio.
        Abschnitte without an envelope (not WAV, not yet transcribed) stay silent.
        """
        with self._lock:
            self._require(besprechung_id)
            spuren = self._db.execute(
                "SELECT id, art FROM spuren WHERE besprechung_id = ? ORDER BY id",
                (besprechung_id,),
            ).fetchall()
            rows = self._db.execute(
                """SELECT a.spur_id, a.start_seconds, h.schritt, h.werte
                   FROM abschnitt_huellkurven h JOIN abschnitte a ON a.id = h.abschnitt_id
                   JOIN spuren s ON s.id = a.spur_id WHERE s.besprechung_id = ?""",
                (besprechung_id,),
            ).fetchall()
            dauer = self._dauer(besprechung_id)
        length = math.ceil(dauer / SCHRITT_SEKUNDEN) if dauer else 0
        werte = {spur["id"]: [0.0] * length for spur in spuren}
        for row in rows if length else ():
            target = werte[row["spur_id"]]
            offset = row["start_seconds"] / SCHRITT_SEKUNDEN
            step = row["schritt"] / SCHRITT_SEKUNDEN
            for index, value in enumerate(json.loads(row["werte"])):
                position = min(length - 1, int(offset + index * step))
                target[position] = max(target[position], value)
        return {
            "besprechung_id": besprechung_id,
            "schritt": SCHRITT_SEKUNDEN,
            "dauer_sekunden": dauer,
            "spuren": [
                {"spur": spur["art"], "sprecher": SPRECHER[spur["art"]], "werte": werte[spur["id"]]}
                for spur in spuren
            ],
        }

    def subscribe(self, besprechung_id: str) -> queue.Queue[dict]:
        """Queue that receives a status snapshot on every change, starting with the current one."""
        with self._lock:
            self._require(besprechung_id)
            events: queue.Queue[dict] = queue.Queue()
            events.put(self._snapshot(besprechung_id))
            self._subscribers.setdefault(besprechung_id, []).append(events)
            return events

    def unsubscribe(self, besprechung_id: str, events: queue.Queue[dict]) -> None:
        with self._lock:
            listeners = self._subscribers.get(besprechung_id, [])
            if events in listeners:
                listeners.remove(events)
            if not listeners:
                self._subscribers.pop(besprechung_id, None)

    # -- uploaded recordings (hochladen.py) ----------------------------------

    def umwandlung_anmelden(self, besprechung_id: str, umwandlung: Umwandlungsstand) -> None:
        """Accept the uploaded file of a Besprechung with a Gemischte Spur, at most once."""
        with self._lock:
            besprechung = self._require(besprechung_id)
            arten = [
                row["art"]
                for row in self._db.execute(
                    "SELECT art FROM spuren WHERE besprechung_id = ?", (besprechung_id,)
                )
            ]
            if arten != ["gemischt"]:
                raise BesprechungError(
                    409, "Nur eine Besprechung mit Gemischter Spur nimmt eine Datei an."
                )
            if besprechung["status"] != "laeuft":
                raise BesprechungError(
                    409, f"Besprechung nimmt keine Datei mehr an ({besprechung['status']})."
                )
            eingegangen = self._db.execute(
                """SELECT COUNT(*) FROM abschnitte a JOIN spuren s ON s.id = a.spur_id
                   WHERE s.besprechung_id = ?""",
                (besprechung_id,),
            ).fetchone()[0]
            if besprechung_id in self._umwandlungen or eingegangen:
                raise BesprechungError(409, "Für diese Besprechung liegt schon Audio vor.")
            self._umwandlungen[besprechung_id] = umwandlung
            self._notify(besprechung_id)

    def umwandlung_melden(self, besprechung_id: str) -> None:
        """Push the current snapshot (with the Umwandlung progress) to the subscribers."""
        with self._lock:
            self._notify(besprechung_id)

    def umwandlung_fehlgeschlagen(self, besprechung_id: str, grund: str) -> None:
        """The upload could not be turned into Abschnitte: `fehler`, all audio deleted.

        Unlike a failed transcription there is nothing worth keeping: the file is
        unreadable, or it has to be uploaded again anyway.
        """
        with self._lock:
            row = self._db.execute(
                "SELECT status FROM besprechungen WHERE id = ?", (besprechung_id,)
            ).fetchone()
            if row is None or row["status"] != "laeuft":
                return
            with self._db:
                self._db.execute(
                    """UPDATE besprechungen SET status = 'fehler', fehlergrund = ?,
                       beendet_am = COALESCE(beendet_am, strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
                       WHERE id = ?""",
                    (grund, besprechung_id),
                )
                self._db.execute(
                    """UPDATE abschnitte SET status = 'verworfen', datei = NULL
                       WHERE spur_id IN (SELECT id FROM spuren WHERE besprechung_id = ?)""",
                    (besprechung_id,),
                )
            self._delete_audio(besprechung_id)
            self._notify(besprechung_id)

    # -- worker --------------------------------------------------------------

    def _run(self) -> None:
        while True:
            job = self._jobs.get()
            try:
                if job is None:
                    return
                kind, key = job
                if kind == "abschnitt":
                    self._transkribieren(int(key))
                else:
                    self._abschliessen(str(key))
            except Exception:
                logger.exception("Besprechung job %r failed", job)
            finally:
                self._jobs.task_done()

    def _transkribieren(self, abschnitt_id: int) -> None:
        with self._lock:
            row = self._db.execute(
                """SELECT a.*, s.art, s.besprechung_id, b.status AS besprechung_status
                   FROM abschnitte a JOIN spuren s ON s.id = a.spur_id
                   JOIN besprechungen b ON b.id = s.besprechung_id WHERE a.id = ?""",
                (abschnitt_id,),
            ).fetchone()
            if (
                row is None
                or row["status"] != "wartet"
                or row["besprechung_status"] not in ("laeuft", "wird_transkribiert")
            ):
                return
            besprechung_id = row["besprechung_id"]
            try:
                audio = (self._audio_dir / besprechung_id / row["datei"]).read_bytes()
            except (OSError, TypeError) as exc:
                self._abschnitt_fehler(abschnitt_id, besprechung_id, f"Audio fehlt: {exc}")
                return
            prompt = fachbegriffe_prompt(read_fachbegriffe(self._db))

        # The audio is deleted with the Transkript; keep its envelope for the waveform.
        try:
            huellkurve = berechne_huellkurve(audio)
        except Exception:  # the waveform must never fail the Transkript
            logger.warning("No envelope for Abschnitt %s", abschnitt_id, exc_info=True)
            huellkurve = None
        error: str | None = None
        try:
            result = self._transcriber.transcribe(
                audio, row["datei"], language=self._language, prompt=prompt
            )
        except TranscriberError as exc:
            error = str(exc) if exc.model_missing else f"Spracherkennung fehlgeschlagen: {exc}"
        except Exception as exc:  # keep the worker alive
            error = f"{type(exc).__name__}: {exc}"

        with self._lock:
            status = self._db.execute(
                "SELECT status FROM besprechungen WHERE id = ?", (besprechung_id,)
            ).fetchone()
            if status is None or status["status"] not in ("laeuft", "wird_transkribiert"):
                return  # abgebrochen meanwhile: drop the result
            if error is not None:
                self._abschnitt_fehler(abschnitt_id, besprechung_id, error)
                return
            with self._db:
                self._db.execute(
                    "DELETE FROM abschnitt_segmente WHERE abschnitt_id = ?", (abschnitt_id,)
                )
                self._db.executemany(
                    """INSERT INTO abschnitt_segmente (abschnitt_id, position, start, end, text)
                       VALUES (?, ?, ?, ?, ?)""",
                    [
                        (abschnitt_id, position, segment.start, segment.end, segment.text)
                        for position, segment in enumerate(result.segments)
                        if segment.text.strip()
                    ],
                )
                if huellkurve is not None:
                    self._db.execute(
                        """INSERT OR REPLACE INTO abschnitt_huellkurven
                           (abschnitt_id, schritt, dauer, werte) VALUES (?, ?, ?, ?)""",
                        (
                            abschnitt_id,
                            huellkurve.schritt,
                            huellkurve.dauer,
                            json.dumps(huellkurve.werte),
                        ),
                    )
                self._db.execute(
                    "UPDATE abschnitte SET status = 'transkribiert', fehlergrund = NULL WHERE id = ?",
                    (abschnitt_id,),
                )
            self._notify(besprechung_id)

    def _abschnitt_fehler(self, abschnitt_id: int, besprechung_id: str, grund: str) -> None:
        with self._db:
            self._db.execute(
                "UPDATE abschnitte SET status = 'fehler', fehlergrund = ? WHERE id = ?",
                (grund, abschnitt_id),
            )
        self._notify(besprechung_id)

    def _abschliessen(self, besprechung_id: str) -> None:
        with self._lock:
            besprechung = self._db.execute(
                "SELECT status FROM besprechungen WHERE id = ?", (besprechung_id,)
            ).fetchone()
            if besprechung is None or besprechung["status"] != "wird_transkribiert":
                return
            failed = self._db.execute(
                """SELECT a.fehlergrund FROM abschnitte a JOIN spuren s ON s.id = a.spur_id
                   WHERE s.besprechung_id = ? AND a.status != 'transkribiert'
                   ORDER BY a.id""",
                (besprechung_id,),
            ).fetchall()
            if failed:
                # Keep the audio: without a Transkript it would be lost for good.
                grund = (
                    f"{len(failed)} Abschnitt(e) nicht transkribiert: "
                    f"{failed[-1]['fehlergrund'] or 'unbekannt'}"
                )
                with self._db:
                    self._db.execute(
                        "UPDATE besprechungen SET status = 'fehler', fehlergrund = ? WHERE id = ?",
                        (grund, besprechung_id),
                    )
                self._notify(besprechung_id)
                return

            segments = self._db.execute(
                """SELECT s.id AS spur_id, s.art, a.nummer, g.position,
                          a.start_seconds + g.start AS start,
                          a.start_seconds + g.end AS end, g.text
                   FROM abschnitt_segmente g
                   JOIN abschnitte a ON a.id = g.abschnitt_id
                   JOIN spuren s ON s.id = a.spur_id
                   WHERE s.besprechung_id = ?""",
                (besprechung_id,),
            ).fetchall()
            ordered = sorted(
                segments,
                key=lambda r: (r["start"], SPUREN.index(r["art"]), r["nummer"], r["position"]),
            )
            with self._db:
                cursor = self._db.execute(
                    "INSERT INTO transkripte (besprechung_id) VALUES (?)", (besprechung_id,)
                )
                self._db.executemany(
                    """INSERT INTO transkript_segmente
                       (transkript_id, position, spur_id, sprecher, start, end, text)
                       VALUES (?, ?, ?, ?, ?, ?, ?)""",
                    [
                        (
                            cursor.lastrowid,
                            position,
                            row["spur_id"],
                            SPRECHER[row["art"]],
                            round(row["start"], 3),
                            round(row["end"], 3),
                            row["text"],
                        )
                        for position, row in enumerate(ordered)
                    ],
                )
                self._db.execute(
                    """UPDATE abschnitte SET datei = NULL
                       WHERE spur_id IN (SELECT id FROM spuren WHERE besprechung_id = ?)""",
                    (besprechung_id,),
                )
                self._db.execute(
                    """UPDATE besprechungen SET status = 'fertig',
                       transkript_fertig_am = strftime('%Y-%m-%dT%H:%M:%SZ', 'now')
                       WHERE id = ?""",
                    (besprechung_id,),
                )
            self._delete_audio(besprechung_id)
            self._notify(besprechung_id)

    # -- helpers (call with the lock held) -----------------------------------

    def _require(self, besprechung_id: str) -> sqlite3.Row:
        row = self._db.execute(
            "SELECT * FROM besprechungen WHERE id = ? AND user_id = ?",
            (besprechung_id, self._user_id),
        ).fetchone()
        if row is None:
            raise BesprechungError(404, "Besprechung nicht gefunden.")
        return row

    def _wiederholbar(self, besprechung_id: str) -> bool:
        """Some Abschnitt still has its audio (not `verworfen`)."""
        return (
            self._db.execute(
                """SELECT 1 FROM abschnitte a JOIN spuren s ON s.id = a.spur_id
                   WHERE s.besprechung_id = ? AND a.status != 'verworfen' LIMIT 1""",
                (besprechung_id,),
            ).fetchone()
            is not None
        )

    def _abschnitte_vorhanden(self, besprechung_id: str) -> bool:
        return (
            self._db.execute(
                """SELECT 1 FROM abschnitte a JOIN spuren s ON s.id = a.spur_id
                   WHERE s.besprechung_id = ? LIMIT 1""",
                (besprechung_id,),
            ).fetchone()
            is not None
        )

    def _verwaistes_audio_loeschen(self) -> None:
        """Audio directories of `fertig`, `abgebrochen` and deleted Besprechungen."""
        try:
            directories = [path for path in self._audio_dir.iterdir() if path.is_dir()]
        except OSError:
            return  # no audio directory yet
        for directory in directories:
            if not _BESPRECHUNG_ID.fullmatch(directory.name):
                continue  # not ours: the work directory is configurable
            row = self._db.execute(
                "SELECT status FROM besprechungen WHERE id = ?", (directory.name,)
            ).fetchone()
            if row is None or row["status"] in ("fertig", "abgebrochen"):
                self._delete_audio(directory.name)

    def _delete_audio(self, besprechung_id: str) -> None:
        directory = self._audio_dir / besprechung_id
        shutil.rmtree(directory, ignore_errors=True)
        if directory.exists():
            logger.warning("Could not delete audio of Besprechung %s", besprechung_id)

    def _dauer(self, besprechung_id: str) -> float | None:
        """End of the last Abschnitt with an envelope, in seconds since the start."""
        row = self._db.execute(
            """SELECT MAX(a.start_seconds + h.dauer) AS dauer
               FROM abschnitt_huellkurven h JOIN abschnitte a ON a.id = h.abschnitt_id
               JOIN spuren s ON s.id = a.spur_id WHERE s.besprechung_id = ?""",
            (besprechung_id,),
        ).fetchone()
        return round(row["dauer"], 3) if row["dauer"] is not None else None

    def _notify(self, besprechung_id: str) -> None:
        listeners = self._subscribers.get(besprechung_id)
        if listeners:
            snapshot = self._snapshot(besprechung_id)
            for events in listeners:
                events.put(snapshot)

    def _snapshot(self, besprechung_id: str) -> dict:
        besprechung = self._db.execute(
            "SELECT * FROM besprechungen WHERE id = ?", (besprechung_id,)
        ).fetchone()
        spuren = self._db.execute(
            """SELECT s.art,
                      COUNT(a.id) AS eingegangen,
                      COALESCE(SUM(a.status = 'transkribiert'), 0) AS transkribiert,
                      COALESCE(SUM(a.status = 'fehler'), 0) AS fehler
               FROM spuren s LEFT JOIN abschnitte a ON a.spur_id = s.id
               WHERE s.besprechung_id = ? GROUP BY s.id ORDER BY s.id""",
            (besprechung_id,),
        ).fetchall()
        umwandlung = self._umwandlungen.get(besprechung_id)
        return {
            "id": besprechung["id"],
            "titel": besprechung["titel"],
            "status": besprechung["status"],
            "fehlergrund": besprechung["fehlergrund"],
            "erstellt_am": besprechung["erstellt_am"],
            "beendet_am": besprechung["beendet_am"],
            "transkript_fertig_am": besprechung["transkript_fertig_am"],
            "dauer_sekunden": self._dauer(besprechung_id),
            "abschnitte_eingegangen": sum(row["eingegangen"] for row in spuren),
            "abschnitte_transkribiert": sum(row["transkribiert"] for row in spuren),
            "abschnitte_fehler": sum(row["fehler"] for row in spuren),
            "spuren": [
                {
                    "spur": row["art"],
                    "sprecher": SPRECHER[row["art"]],
                    "abschnitte_eingegangen": row["eingegangen"],
                    "abschnitte_transkribiert": row["transkribiert"],
                    "abschnitte_fehler": row["fehler"],
                }
                for row in spuren
            ],
            "umwandlung": umwandlung.zustand() if umwandlung is not None else None,
        }


def _titel(titel: str) -> str:
    titel = titel.strip()
    if not titel:
        raise BesprechungError(422, "Der Titel darf nicht leer sein.")
    if len(titel) > TITEL_MAX:
        raise BesprechungError(422, f"Der Titel darf höchstens {TITEL_MAX} Zeichen lang sein.")
    return titel


def _abschnitt_json(row: sqlite3.Row, besprechung_id: str, art: str) -> dict:
    return {
        "besprechung_id": besprechung_id,
        "spur": art,
        "nummer": row["nummer"],
        "start_seconds": row["start_seconds"],
        "status": row["status"],
    }
