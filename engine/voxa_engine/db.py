"""Minimal SQLite data model. Every record will belong to a user (no login yet)."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterable
from pathlib import Path

DEFAULT_USER_ID = "local"

FACHBEGRIFFE_KEY = "fachbegriffe"

_SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
);

-- Engine-wide settings (e.g. the Fachbegriff list), JSON-encoded values.
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS besprechungen (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL REFERENCES users(id),
    titel TEXT,
    status TEXT NOT NULL DEFAULT 'laeuft' CHECK (
        status IN ('laeuft', 'wird_transkribiert', 'fertig', 'fehler', 'abgebrochen')
    ),
    fehlergrund TEXT,
    erstellt_am TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    beendet_am TEXT,
    transkript_fertig_am TEXT
);

CREATE TABLE IF NOT EXISTS spuren (
    id INTEGER PRIMARY KEY,
    besprechung_id TEXT NOT NULL REFERENCES besprechungen(id) ON DELETE CASCADE,
    art TEXT NOT NULL CHECK (art IN ('eigene', 'gegenueber', 'gemischt')),
    UNIQUE (besprechung_id, art)
);

-- One uploaded piece of a Spur; `datei` is NULL once its audio is deleted.
CREATE TABLE IF NOT EXISTS abschnitte (
    id INTEGER PRIMARY KEY,
    spur_id INTEGER NOT NULL REFERENCES spuren(id) ON DELETE CASCADE,
    nummer INTEGER NOT NULL,
    start_seconds REAL NOT NULL,
    datei TEXT,
    status TEXT NOT NULL DEFAULT 'wartet' CHECK (
        status IN ('wartet', 'transkribiert', 'fehler', 'verworfen')
    ),
    fehlergrund TEXT,
    eingegangen_am TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    UNIQUE (spur_id, nummer)
);

-- Recognised segments of one Abschnitt, times relative to the Abschnitt start.
-- The confidence values of the recognition are NULL for older rows (see `_NEUE_SPALTEN`).
CREATE TABLE IF NOT EXISTS abschnitt_segmente (
    id INTEGER PRIMARY KEY,
    abschnitt_id INTEGER NOT NULL REFERENCES abschnitte(id) ON DELETE CASCADE,
    position INTEGER NOT NULL,
    start REAL NOT NULL,
    end REAL NOT NULL,
    text TEXT NOT NULL,
    avg_logprob REAL,
    compression_ratio REAL,
    no_speech_prob REAL
);

-- Coarse level envelope of one Abschnitt (WAV only), kept after the audio is
-- deleted: `werte` is a JSON list of peak levels 0..1, one per `schritt` seconds.
CREATE TABLE IF NOT EXISTS abschnitt_huellkurven (
    abschnitt_id INTEGER PRIMARY KEY REFERENCES abschnitte(id) ON DELETE CASCADE,
    schritt REAL NOT NULL,
    dauer REAL NOT NULL,
    werte TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS transkripte (
    id INTEGER PRIMARY KEY,
    besprechung_id TEXT NOT NULL UNIQUE REFERENCES besprechungen(id) ON DELETE CASCADE,
    erstellt_am TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
);

-- Segments of all Spuren interleaved; times in seconds since the Besprechung start.
CREATE TABLE IF NOT EXISTS transkript_segmente (
    id INTEGER PRIMARY KEY,
    transkript_id INTEGER NOT NULL REFERENCES transkripte(id) ON DELETE CASCADE,
    position INTEGER NOT NULL,
    spur_id INTEGER NOT NULL REFERENCES spuren(id) ON DELETE CASCADE,
    sprecher TEXT,
    start REAL NOT NULL,
    end REAL NOT NULL,
    text TEXT NOT NULL,
    avg_logprob REAL,
    compression_ratio REAL,
    no_speech_prob REAL
);
"""

# Columns added after the first release: a database created before gets them
# on start, its rows keep NULL.
_KONFIDENZ = ("avg_logprob", "compression_ratio", "no_speech_prob")
_NEUE_SPALTEN = {"abschnitt_segmente": _KONFIDENZ, "transkript_segmente": _KONFIDENZ}


def open_database(path: Path) -> sqlite3.Connection:
    path = Path(path)
    if str(path) != ":memory:":
        path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(str(path), check_same_thread=False)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    # SQLite's LIKE folds ASCII only; the Besprechung search needs Ä/ä too.
    connection.create_function(
        "casefold", 1, lambda text: text.casefold() if text is not None else None, deterministic=True
    )
    return connection


def initialize_database(
    connection: sqlite3.Connection, vocabulary: Iterable[str] = ()
) -> str:
    """Create the schema and the default user; return the default user id.

    `vocabulary` seeds the Fachbegriff list on the first start only.
    """
    with connection:
        connection.executescript(_SCHEMA)
        for table, columns in _NEUE_SPALTEN.items():
            vorhanden = {row["name"] for row in connection.execute(f"PRAGMA table_info({table})")}
            for column in columns:
                if column not in vorhanden:
                    connection.execute(f"ALTER TABLE {table} ADD COLUMN {column} REAL")
        connection.execute(
            "INSERT OR IGNORE INTO users (id, name) VALUES (?, ?)",
            (DEFAULT_USER_ID, "Standardbenutzer"),
        )
        connection.execute(
            "INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)",
            (FACHBEGRIFFE_KEY, json.dumps(normalize_fachbegriffe(vocabulary))),
        )
    return DEFAULT_USER_ID


def normalize_fachbegriffe(terms: Iterable[str]) -> list[str]:
    """Strip terms, drop empty ones and duplicates, keep the order."""
    result: list[str] = []
    for term in terms:
        term = term.strip()
        if term and term not in result:
            result.append(term)
    return result


def read_fachbegriffe(connection: sqlite3.Connection) -> list[str]:
    row = connection.execute(
        "SELECT value FROM settings WHERE key = ?", (FACHBEGRIFFE_KEY,)
    ).fetchone()
    return json.loads(row["value"]) if row else []


def replace_fachbegriffe(
    connection: sqlite3.Connection, terms: Iterable[str]
) -> list[str]:
    terms = normalize_fachbegriffe(terms)
    with connection:
        connection.execute(
            "INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)",
            (FACHBEGRIFFE_KEY, json.dumps(terms)),
        )
    return terms


def fachbegriffe_prompt(terms: Iterable[str]) -> str:
    """Fachbegriff list as the `prompt` for the transcription server."""
    return ", ".join(terms)
