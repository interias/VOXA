"""Transkript pipeline for a Besprechung.

The client uploads finished Abschnitte of each Spur while the Besprechung runs.
A single worker thread transcribes them in arrival order (speaches is serial on
one GPU anyway). `beenden` queues the final step behind all Abschnitte received
so far: interleave the segments of all Spuren by time and store the Transkript.
The audio is deleted with it, or kept for the retention (`audio_aufbewahrung_tage`).
While it is kept, `neu_transkribieren` runs the Besprechung through again.

Reading a Transkript marks unsichere segments (likely made up by the
recognition), then doppelte Ich segments: without a headset the
Besprechungs-Mikrofon picks up the Gegenüber from the Wiedergabegerät. They are
only filtered when read; the stored segments stay as transcribed.

An uploaded recording (`hochladen.py`) runs through the same pipeline: its
Umwandlung registers here, so the snapshot reports its progress and
`abbrechen` stops it.
"""

from __future__ import annotations

import bisect
import itertools
import json
import logging
import math
import queue
import re
import shutil
import sqlite3
import threading
import uuid
from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from datetime import datetime, timedelta, timezone
from difflib import SequenceMatcher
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

# An Ich segment is doppelt when the Gegenüber says the same at the same time.
# An echo from the Wiedergabegerät is only milliseconds late, an answer follows
# the Gegenüber: at least DOPPELT_UEBERDECKUNG of the Ich segment's duration
# must lie within Gegenüber segments.
DOPPELT_UEBERDECKUNG = 0.5
# Each Spur is cut into segments on its own, so their boundaries differ a little.
DOPPELT_RAND_SEKUNDEN = 0.3
# At least DOPPELT_AEHNLICHKEIT of its normalized words stand in the same order
# within a stretch of those Gegenüber segments.
DOPPELT_AEHNLICHKEIT = 0.8
# Shorter Ich segments ("Ja, genau.") are too common to call them doppelt.
DOPPELT_MINDEST_WOERTER = 3
# An Ich segment that adds one of these words says the opposite, it stays.
DOPPELT_VERNEINUNGEN = frozenset(
    ("nicht", "kein", "keine", "keinen", "keinem", "keiner", "keines", "nie", "niemals", "nein", "ohne")
)
# It also stays when a word differs from one of the Gegenüber only by one of these
# Vorsilben (morgen, übermorgen) and the shorter word has at least
# DOPPELT_MINDEST_STAMM letters. Endings and other slips of the recognition
# (Kunde/Kunden, das/dass, Post/Posten) do not count.
DOPPELT_VORSILBEN = frozenset(("über", "vor", "nach", "un", "miss", "gegen", "wieder", "nicht"))
DOPPELT_MINDEST_STAMM = 4

# A segment is unsicher when the recognition likely made it up. Unsichere
# segments are hidden like doppelte ones, but stay stored.
# A loop: the second and later of at least UNSICHER_SCHLEIFE segments in a row of
# one Spur with the same normalized text.
UNSICHER_SCHLEIFE = 3
# A compression ratio above this means the text repeats itself (the threshold
# faster-whisper uses to detect repetitions).
UNSICHER_KOMPRESSION = 2.4
# No speech: no_speech_prob above UNSICHER_KEINE_SPRACHE together with an
# avg_logprob below UNSICHER_LOGPROB (the combination faster-whisper uses).
UNSICHER_KEINE_SPRACHE = 0.6
UNSICHER_LOGPROB = -1.0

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
        audio_aufbewahrung_tage: int = 0,
        aufraeum_intervall: float = 3600.0,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._db = connection
        self._lock = lock
        self._transcriber = transcriber
        self._audio_dir = Path(audio_dir)
        self._language = language
        self._user_id = user_id
        # Days the audio of a `fertig` Besprechung is kept after its Transkript; 0 = delete at once.
        self.audio_aufbewahrung_tage = max(0, audio_aufbewahrung_tage)
        self._aufraeum_intervall = aufraeum_intervall
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        self._aufraeumer: threading.Thread | None = None
        self._beendet = threading.Event()
        self._jobs: queue.Queue[tuple[str, object] | None] = queue.Queue()
        self._subscribers: dict[str, list[queue.Queue[dict]]] = {}
        self._worker: threading.Thread | None = None
        self._umwandlungen: dict[str, Umwandlungsstand] = {}
        # Unsichere and doppelte segments per stored Transkript; `_abschliessen` drops
        # them when it replaces the Transkript of a Besprechung transcribed again.
        self._unsichere: dict[str, frozenset[int]] = {}
        self._doppelte: dict[str, frozenset[int]] = {}
        # The live Transkript of the last running Besprechung asked for, valid while
        # the number of its transcribed Abschnitte stays the same. Separate from
        # `_doppelte`: it never holds a stored Transkript.
        self._live: tuple[tuple[str, int], list[dict], float | None] | None = None

    # -- lifecycle -----------------------------------------------------------

    def start(self) -> None:
        """Start the worker and resume work left over from a previous run.

        Audio left behind by a deletion that failed (e.g. a file still open) or
        kept past its retention is removed now, and then every `aufraeum_intervall`.
        """
        with self._lock:
            self.audio_aufraeumen()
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
        if self.audio_aufbewahrung_tage > 0:
            self._aufraeumer = threading.Thread(
                target=self._aufraeumen_regelmaessig, name="audio-aufraeumer", daemon=True
            )
            self._aufraeumer.start()

    def close(self, timeout: float = 5.0) -> None:
        self._beendet.set()
        if self._aufraeumer is not None:
            self._aufraeumer.join(timeout)
            self._aufraeumer = None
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

    def neu_transkribieren(self, besprechung_id: str) -> dict:
        """Transcribe a `fertig` Besprechung again from its kept audio, with the current Fachbegriffe.

        Every Abschnitt goes back to `wartet` without its segments, so status and
        progress run as the first time; the title stays. The stored Transkript
        stays until `_abschliessen` replaces it, and if that fails, it is kept.
        """
        with self._lock:
            status = self._require(besprechung_id)["status"]
            if status != "fertig":
                raise BesprechungError(
                    409, f"Nur eine fertige Besprechung lässt sich neu transkribieren ({status})."
                )
            if self.audio_bis(besprechung_id) is None:
                raise BesprechungError(409, "Das Audio dieser Besprechung ist gelöscht.")
            with self._db:
                abschnitte = self._db.execute(
                    """SELECT a.id FROM abschnitte a JOIN spuren s ON s.id = a.spur_id
                       WHERE s.besprechung_id = ? ORDER BY a.id""",
                    (besprechung_id,),
                ).fetchall()
                self._db.executemany(
                    "DELETE FROM abschnitt_segmente WHERE abschnitt_id = ?",
                    [(row["id"],) for row in abschnitte],
                )
                self._db.executemany(
                    "UPDATE abschnitte SET status = 'wartet', fehlergrund = NULL WHERE id = ?",
                    [(row["id"],) for row in abschnitte],
                )
                self._db.execute(
                    """UPDATE besprechungen SET status = 'wird_transkribiert', fehlergrund = NULL
                       WHERE id = ?""",
                    (besprechung_id,),
                )
            if self._live is not None and self._live[0][0] == besprechung_id:
                self._live = None  # its key (Abschnitte transcribed) is reached again
            for row in abschnitte:
                self._jobs.put(("abschnitt", row["id"]))
            self._jobs.put(("abschliessen", besprechung_id))
            self._notify(besprechung_id)
            return self._snapshot(besprechung_id)

    def abbrechen(self, besprechung_id: str) -> dict:
        """Discard the Besprechung: no Transkript, all audio deleted.

        Never waits for the worker; a transcription in flight is dropped when it returns.
        The status is set under the lock; stopping ffmpeg (up to seconds) comes after it.
        A Besprechung that is transcribed again keeps its Transkript: it cannot be discarded.
        """
        with self._lock:
            status = self._require(besprechung_id)["status"]
            if status == "fertig" or self._hat_transkript(besprechung_id):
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

        A running Umwandlung or transcription is stopped first via `abbrechen`; one
        that transcribes a Transkript again drops its result when it finds the row gone.
        """
        with self._lock:
            status = self._require(besprechung_id)["status"]
            neu = self._hat_transkript(besprechung_id)
        if status not in TERMINAL_STATUS and not neu:
            self.abbrechen(besprechung_id)  # takes the lock itself, not while ffmpeg stops
        with self._lock:
            self._require(besprechung_id)
            with self._db:
                # Spuren, Abschnitte, segments, envelopes and the Transkript go by ON DELETE CASCADE.
                self._db.execute("DELETE FROM besprechungen WHERE id = ?", (besprechung_id,))
            self._umwandlungen.pop(besprechung_id, None)
            self._subscribers.pop(besprechung_id, None)
            self._unsichere.pop(besprechung_id, None)
            self._doppelte.pop(besprechung_id, None)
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
                """SELECT s.art, t.spur_id, t.sprecher, t.start, t.end, t.text,
                          t.avg_logprob, t.compression_ratio, t.no_speech_prob
                   FROM transkript_segmente t JOIN spuren s ON s.id = t.spur_id
                   WHERE t.transkript_id = ? ORDER BY t.position""",
                (transkript["id"],),
            ).fetchall()
            segmente = [
                {
                    "spur": row["art"],
                    "sprecher": row["sprecher"],
                    "start": row["start"],
                    "end": row["end"],
                    "text": row["text"],
                }
                for row in rows
            ]
            # Under the lock, so `loeschen` cannot drop an entry while it is computed.
            unsichere = self._unsichere.get(besprechung_id)
            doppelte = self._doppelte.get(besprechung_id)
            if unsichere is None or doppelte is None:
                merkmale = [
                    {**segment, **_konfidenz(row), "abschnitt_ende": ende}
                    for segment, row, ende in zip(
                        segmente, rows, self._abschnitt_enden(besprechung_id, rows)
                    )
                ]
                unsichere, doppelte = map(frozenset, markieren(merkmale))
                self._unsichere[besprechung_id] = unsichere
                self._doppelte[besprechung_id] = doppelte
        for index, segment in enumerate(segmente):
            segment["doppelt"] = index in doppelte
            segment["unsicher"] = index in unsichere
        return {
            "besprechung_id": besprechung_id,
            "erstellt_am": transkript["erstellt_am"],
            "segmente": segmente,
        }

    def live_transkript(self, besprechung_id: str) -> dict:
        """The Transkript of a running Besprechung as far as it is transcribed.

        The same segments as `transkript` once the Besprechung is `fertig`: built
        with `verzahnen` and `markieren`, times rounded as `_abschliessen`
        stores them. `stand_sekunden` is how far into the Besprechung every Spur is
        transcribed (None while no Spur has a transcribed Abschnitt). Not stored; it
        is computed again only when another Abschnitt has been transcribed.
        """
        with self._lock:
            besprechung = self._require(besprechung_id)
            if besprechung["status"] not in ("laeuft", "wird_transkribiert"):
                raise BesprechungError(409, "Die Besprechung läuft nicht mehr.")
            spuren = self._db.execute(
                """SELECT COUNT(a.id) AS eingegangen,
                          COALESCE(SUM(a.status = 'transkribiert'), 0) AS transkribiert,
                          MAX(CASE WHEN a.status = 'transkribiert' THEN a.start_seconds + COALESCE(
                              h.dauer,
                              (SELECT MAX(g.end) FROM abschnitt_segmente g WHERE g.abschnitt_id = a.id),
                              0) END) AS ende
                   FROM spuren s LEFT JOIN abschnitte a ON a.spur_id = s.id
                   LEFT JOIN abschnitt_huellkurven h ON h.abschnitt_id = a.id
                   WHERE s.besprechung_id = ? GROUP BY s.id""",
                (besprechung_id,),
            ).fetchall()
            transkribiert = sum(row["transkribiert"] for row in spuren)
            if self._live is None or self._live[0] != (besprechung_id, transkribiert):
                rows = verzahnen(self._db, besprechung_id)
                segmente = [
                    {
                        "spur": row["spur"],
                        "sprecher": SPRECHER[row["spur"]],
                        "start": round(row["start"], 3),
                        "end": round(row["end"], 3),
                        "text": row["text"],
                    }
                    for row in rows
                ]
                unsichere, doppelte = markieren(
                    [
                        {**segment, **_konfidenz(row), "abschnitt_ende": row["abschnitt_ende"]}
                        for segment, row in zip(segmente, rows)
                    ]
                )
                for index, segment in enumerate(segmente):
                    segment["doppelt"] = index in doppelte
                    segment["unsicher"] = index in unsichere
                # A Spur that has sent nothing yet does not hold the Stand back.
                enden = [row["ende"] or 0.0 for row in spuren if row["eingegangen"]]
                stand = round(min(enden, default=0.0), 3) or None
                self._live = ((besprechung_id, transkribiert), segmente, stand)
            _, segmente, stand = self._live
            return {
                "besprechung_id": besprechung_id,
                "abschnitte_transkribiert": transkribiert,
                "stand_sekunden": stand,
                "segmente": [dict(segment) for segment in segmente],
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

        # The audio is deleted sooner or later; keep its envelope for the waveform.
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
                    """INSERT INTO abschnitt_segmente (abschnitt_id, position, start, end, text,
                           avg_logprob, compression_ratio, no_speech_prob)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                    [
                        (
                            abschnitt_id,
                            position,
                            segment.start,
                            segment.end,
                            segment.text,
                            segment.avg_logprob,
                            segment.compression_ratio,
                            segment.no_speech_prob,
                        )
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
                # Transcribed again: back to `fertig` with the stored Transkript and
                # its retention, the reason stays as a hint until the next try.
                status = "fertig" if self._hat_transkript(besprechung_id) else "fehler"
                with self._db:
                    self._db.execute(
                        "UPDATE besprechungen SET status = ?, fehlergrund = ? WHERE id = ?",
                        (status, grund, besprechung_id),
                    )
                self._notify(besprechung_id)
                return

            ordered = verzahnen(self._db, besprechung_id)
            with self._db:
                # Transcribed again: the new Transkript replaces the old one in this transaction.
                self._db.execute(
                    "DELETE FROM transkripte WHERE besprechung_id = ?", (besprechung_id,)
                )
                cursor = self._db.execute(
                    "INSERT INTO transkripte (besprechung_id) VALUES (?)", (besprechung_id,)
                )
                self._db.executemany(
                    """INSERT INTO transkript_segmente
                       (transkript_id, position, spur_id, sprecher, start, end, text,
                        avg_logprob, compression_ratio, no_speech_prob)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    [
                        (
                            cursor.lastrowid,
                            position,
                            row["spur_id"],
                            SPRECHER[row["spur"]],
                            round(row["start"], 3),
                            round(row["end"], 3),
                            row["text"],
                            row["avg_logprob"],
                            row["compression_ratio"],
                            row["no_speech_prob"],
                        )
                        for position, row in enumerate(ordered)
                    ],
                )
                if self.audio_aufbewahrung_tage == 0:
                    self._abschnitt_dateien_vergessen(besprechung_id)
                # The retention starts again with the new Transkript.
                self._db.execute(
                    """UPDATE besprechungen SET status = 'fertig', fehlergrund = NULL,
                       transkript_fertig_am = strftime('%Y-%m-%dT%H:%M:%SZ', 'now')
                       WHERE id = ?""",
                    (besprechung_id,),
                )
            # Their marks belong to the Transkript just replaced.
            self._unsichere.pop(besprechung_id, None)
            self._doppelte.pop(besprechung_id, None)
            if self.audio_aufbewahrung_tage == 0:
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

    def _hat_transkript(self, besprechung_id: str) -> bool:
        return (
            self._db.execute(
                "SELECT 1 FROM transkripte WHERE besprechung_id = ?", (besprechung_id,)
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

    def audio_aufraeumen(self, jetzt: datetime | None = None) -> None:
        """Delete audio directories that are no longer wanted (call with the lock held).

        Of deleted and `abgebrochen` Besprechungen at once; of `fertig` ones once
        `transkript_fertig_am` plus the retention is reached at `jetzt`.
        """
        jetzt = jetzt or self._clock()
        try:
            directories = [path for path in self._audio_dir.iterdir() if path.is_dir()]
        except OSError:
            return  # no audio directory yet
        for directory in directories:
            if not _BESPRECHUNG_ID.fullmatch(directory.name):
                continue  # not ours: the work directory is configurable
            row = self._db.execute(
                "SELECT status, transkript_fertig_am FROM besprechungen WHERE id = ?",
                (directory.name,),
            ).fetchone()
            if row is None or row["status"] == "abgebrochen":
                self._delete_audio(directory.name)
            elif row["status"] == "fertig":
                bis = self._audio_bis(row["transkript_fertig_am"])
                if bis is None or jetzt >= bis:
                    with self._db:
                        self._abschnitt_dateien_vergessen(directory.name)
                    self._delete_audio(directory.name)

    def _aufraeumen_regelmaessig(self) -> None:
        while not self._beendet.wait(self._aufraeum_intervall):
            try:
                with self._lock:
                    self.audio_aufraeumen()
            except Exception:  # the next round tries again
                logger.exception("Cleaning up audio failed")

    def _audio_bis(self, transkript_fertig_am: str | None) -> datetime | None:
        """End of the retention of a Transkript done at the given time; None = no retention."""
        if self.audio_aufbewahrung_tage == 0 or not transkript_fertig_am:
            return None
        fertig = datetime.strptime(transkript_fertig_am, "%Y-%m-%dT%H:%M:%SZ").replace(
            tzinfo=timezone.utc
        )
        return fertig + timedelta(days=self.audio_aufbewahrung_tage)

    def audio_bis(self, besprechung_id: str) -> str | None:
        """`YYYY-MM-DDTHH:MM:SSZ` until which the audio of a `fertig` Besprechung is kept.

        None when there is no audio any more (decided by the file system: a
        directory that is gone, or empty, holds nothing a Transkript could be
        made from) or the retention is 0. Also tells whether audio exists at all.
        """
        with self._lock:
            row = self._require(besprechung_id)
            if row["status"] != "fertig":
                return None
            directory = self._audio_dir / besprechung_id
            try:
                vorhanden = any(directory.iterdir())
            except OSError:
                return None
            bis = self._audio_bis(row["transkript_fertig_am"])
            if not vorhanden or bis is None:
                return None
            return bis.strftime("%Y-%m-%dT%H:%M:%SZ")

    def _abschnitt_dateien_vergessen(self, besprechung_id: str) -> None:
        self._db.execute(
            """UPDATE abschnitte SET datei = NULL
               WHERE spur_id IN (SELECT id FROM spuren WHERE besprechung_id = ?)""",
            (besprechung_id,),
        )

    def _delete_audio(self, besprechung_id: str) -> None:
        directory = self._audio_dir / besprechung_id
        shutil.rmtree(directory, ignore_errors=True)
        if directory.exists():
            logger.warning("Could not delete audio of Besprechung %s", besprechung_id)

    def _abschnitt_enden(
        self, besprechung_id: str, rows: Sequence[sqlite3.Row]
    ) -> list[float | None]:
        """End of the Abschnitt of each stored Transkript segment, None where it is unknown.

        The Transkript keeps no reference to its Abschnitte. `_abschliessen` stores
        the rows of `verzahnen` in their order and the Abschnitt segments stay, so
        they still match position by position, also for a Transkript stored before.
        If they do not (`spur_id`, `text`), no end is known.
        """
        quellen = verzahnen(self._db, besprechung_id)
        if len(quellen) != len(rows) or any(
            quelle["spur_id"] != row["spur_id"] or quelle["text"] != row["text"]
            for quelle, row in zip(quellen, rows)
        ):
            return [None] * len(rows)
        return [quelle["abschnitt_ende"] for quelle in quellen]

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


def verzahnen(connection: sqlite3.Connection, besprechung_id: str) -> list[sqlite3.Row]:
    """The transcribed segments of all Spuren of a Besprechung, interleaved by time.

    Each row has `spur_id`, `spur` (its art), `nummer` (of the Abschnitt),
    `position`, `start` and `end` in seconds since the start of the Besprechung,
    `text`, the confidence values (`avg_logprob`, `compression_ratio`,
    `no_speech_prob`, NULL when not stored) and `abschnitt_ende` (end of its
    Abschnitt from the envelope, NULL without one). Equal starts follow the
    order of `SPUREN`, then Abschnitt and position. Reads only what is
    transcribed so far, so it also serves a running Besprechung. Call with the
    lock held.
    """
    rows = connection.execute(
        """SELECT s.id AS spur_id, s.art AS spur, a.nummer, g.position,
                  a.start_seconds + g.start AS start,
                  a.start_seconds + g.end AS end, g.text,
                  g.avg_logprob, g.compression_ratio, g.no_speech_prob,
                  a.start_seconds + h.dauer AS abschnitt_ende
           FROM abschnitt_segmente g
           JOIN abschnitte a ON a.id = g.abschnitt_id
           JOIN spuren s ON s.id = a.spur_id
           LEFT JOIN abschnitt_huellkurven h ON h.abschnitt_id = a.id
           WHERE s.besprechung_id = ?""",
        (besprechung_id,),
    ).fetchall()
    return sorted(
        rows, key=lambda r: (r["start"], SPUREN.index(r["spur"]), r["nummer"], r["position"])
    )


def markieren(segmente: Sequence[Mapping]) -> tuple[set[int], set[int]]:
    """Indices of the unsichere and of the doppelte segments, in this order.

    An unsicher segment counts only as unsicher: the doppelte Ich segments are
    found among the others, so an Ich segment is only doppelt by a Gegenüber
    segment that is shown.
    """
    unsichere = unsichere_segmente(segmente)
    sichtbar = [index for index in range(len(segmente)) if index not in unsichere]
    doppelte = doppelte_ich_segmente([segmente[index] for index in sichtbar])
    return unsichere, {sichtbar[index] for index in doppelte}


def unsichere_segmente(segmente: Sequence[Mapping]) -> set[int]:
    """Indices of the segments the recognition likely made up.

    `segmente` have `spur`, `start` and `text`, optionally the confidence values
    `compression_ratio`, `no_speech_prob`, `avg_logprob` and `abschnitt_ende`;
    a rule whose values are missing (None) does not apply. A segment is unsicher
    when it repeats the same text in a loop of its Spur (UNSICHER_SCHLEIFE), its
    text repeats itself (UNSICHER_KOMPRESSION), it holds no speech
    (UNSICHER_KEINE_SPRACHE with UNSICHER_LOGPROB), or it starts after the end
    of its Abschnitt; one that only reaches beyond the end stays.
    """
    unsichere = set()
    letzte: dict[str, tuple[str, list[int]]] = {}  # per Spur: text and indices of the run
    for index, segment in enumerate(segmente):
        text = " ".join(_woerter(segment["text"]))
        vorher = letzte.get(segment["spur"])
        if vorher is not None and vorher[0] == text:
            vorher[1].append(index)
            if len(vorher[1]) >= UNSICHER_SCHLEIFE:
                unsichere.update(vorher[1][1:])
        else:
            letzte[segment["spur"]] = (text, [index])
        kompression = segment.get("compression_ratio")
        keine_sprache = segment.get("no_speech_prob")
        logprob = segment.get("avg_logprob")
        ende = segment.get("abschnitt_ende")
        if (
            (kompression is not None and kompression > UNSICHER_KOMPRESSION)
            or (
                keine_sprache is not None
                and logprob is not None
                and keine_sprache > UNSICHER_KEINE_SPRACHE
                and logprob < UNSICHER_LOGPROB
            )
            or (ende is not None and segment["start"] > ende)
        ):
            unsichere.add(index)
    return unsichere


def _konfidenz(row: Mapping) -> dict:
    """The confidence values of a segment row, for `unsichere_segmente`."""
    return {key: row[key] for key in ("avg_logprob", "compression_ratio", "no_speech_prob")}


def doppelte_ich_segmente(segmente: Sequence[Mapping]) -> set[int]:
    """Indices of the Ich segments that repeat what the Gegenüber said at that time.

    `segmente` have `spur`, `start`, `end` and `text` (the segments of a
    Transkript, or rows of `verzahnen`). An Ich segment of at least
    DOPPELT_MINDEST_WOERTER words counts when Gegenüber segments cover at least
    DOPPELT_UEBERDECKUNG of its duration and a stretch of their words holds at
    least DOPPELT_AEHNLICHKEIT of its words in order, also when it is only part
    of a longer Gegenüber segment or spans several. It stays when it adds a word
    of DOPPELT_VERNEINUNGEN or a word that contains a word of the stretch or is
    contained in one ("übermorgen", "morgen"). Gegenüber segments are never
    marked.
    """
    gegenueber = sorted(
        (segment for segment in segmente if segment["spur"] == "gegenueber"),
        key=lambda segment: segment["start"],
    )
    anfaenge = [segment["start"] for segment in gegenueber]
    # Latest end up to each Gegenüber segment: walking back from a start, all
    # earlier segments end before an Ich segment once this does.
    spaeteste_enden = list(itertools.accumulate((s["end"] for s in gegenueber), max))
    woerter: dict[int, list[str]] = {}
    doppelte = set()
    for index, segment in enumerate(segmente):
        if segment["spur"] != "eigene":
            continue
        ich = _woerter(segment["text"])
        if len(ich) < DOPPELT_MINDEST_WOERTER:
            continue
        start, end = segment["start"], segment["end"]
        bereiche = []  # (Gegenüber index, covered part of the Ich segment)
        k = bisect.bisect_right(anfaenge, end + DOPPELT_RAND_SEKUNDEN) - 1
        while k >= 0 and spaeteste_enden[k] + DOPPELT_RAND_SEKUNDEN >= start:
            von = max(start, gegenueber[k]["start"] - DOPPELT_RAND_SEKUNDEN)
            bis = min(end, gegenueber[k]["end"] + DOPPELT_RAND_SEKUNDEN)
            if bis > von or (bis == von and end <= start):
                bereiche.append((k, von, bis))
            k -= 1
        bereiche.reverse()
        if not bereiche or _ueberdeckt(start, end, bereiche) < DOPPELT_UEBERDECKUNG:
            continue
        kontext = []
        for k, _, _ in bereiche:
            if k not in woerter:
                woerter[k] = _woerter(gegenueber[k]["text"])
            kontext += woerter[k]
        stueck = _passendes_stueck(ich, kontext)
        if stueck is not None and not _bedeutung_anders(ich, stueck):
            doppelte.add(index)
    return doppelte


def _woerter(text: str) -> list[str]:
    """Lower case words without punctuation."""
    return re.sub(r"[\W_]+", " ", text.casefold()).split()


def _ueberdeckt(start: float, end: float, bereiche: list[tuple[int, float, float]]) -> float:
    """Share of `start`..`end` within the union of `bereiche` (sorted by their start)."""
    if end <= start:
        return 1.0  # a point: it lies within the Gegenüber segment that reaches it
    summe, bis_hier = 0.0, start
    for _, von, bis in bereiche:
        if bis > bis_hier:
            summe += bis - max(von, bis_hier)
            bis_hier = bis
    return summe / (end - start)


def _passendes_stueck(ich: list[str], kontext: list[str]) -> list[str] | None:
    """The stretch of `kontext` that holds at least DOPPELT_AEHNLICHKEIT of `ich` in order.

    The stretch is at most len(ich) / DOPPELT_AEHNLICHKEIT words long, so words
    scattered over a longer Gegenüber segment do not add up. None if there is none.
    """
    # Cheap bound first: no order can match more words than both have in common.
    gemeinsam = sum((Counter(ich) & Counter(kontext)).values())
    if gemeinsam < DOPPELT_AEHNLICHKEIT * len(ich):
        return None
    laenge = int(len(ich) / DOPPELT_AEHNLICHKEIT)
    matcher = SequenceMatcher(None, autojunk=False)
    matcher.set_seq2(ich)
    if len(kontext) <= laenge:
        kandidaten = {0}
    else:
        # Each matching run anchors a stretch: aligned to the start of `ich` and to itself.
        matcher.set_seq1(kontext)
        letzter = len(kontext) - laenge
        kandidaten = {
            min(max(0, anfang), letzter)
            for a, b, n in matcher.get_matching_blocks()
            if n
            for anfang in (a - b, a)
        }
    bestes, beste_treffer = None, 0
    for anfang in sorted(kandidaten):
        stueck = kontext[anfang : anfang + laenge]
        matcher.set_seq1(stueck)
        treffer = sum(n for _, _, n in matcher.get_matching_blocks())
        if treffer > beste_treffer:
            bestes, beste_treffer = stueck, treffer
    if beste_treffer < DOPPELT_AEHNLICHKEIT * len(ich):
        return None
    return bestes


def _bedeutung_anders(ich: list[str], stueck: list[str]) -> bool:
    """Whether `ich` adds a Verneinung, or a word that differs from one of `stueck` by a Vorsilbe."""
    vorhanden = set(stueck)
    neu = set(ich) - vorhanden
    if neu & DOPPELT_VERNEINUNGEN:
        return True
    return any(
        _mit_vorsilbe(wort, anderes) or _mit_vorsilbe(anderes, wort)
        for wort in neu
        for anderes in vorhanden
    )


def _mit_vorsilbe(lang: str, kurz: str) -> bool:
    """Whether `lang` is `kurz` with one of DOPPELT_VORSILBEN in front (übermorgen, unwichtig)."""
    return (
        len(kurz) >= DOPPELT_MINDEST_STAMM
        and lang.endswith(kurz)
        and lang[: len(lang) - len(kurz)] in DOPPELT_VORSILBEN
    )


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
