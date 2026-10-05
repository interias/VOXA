"""Minimal SQLite data model. Every record will belong to a user (no login yet)."""

from __future__ import annotations

import sqlite3
from pathlib import Path

DEFAULT_USER_ID = "local"

_SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
);
"""


def open_database(path: Path) -> sqlite3.Connection:
    path = Path(path)
    if str(path) != ":memory:":
        path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(str(path), check_same_thread=False)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    return connection


def initialize_database(connection: sqlite3.Connection) -> str:
    """Create the schema and the default user; return the default user id."""
    with connection:
        connection.executescript(_SCHEMA)
        connection.execute(
            "INSERT OR IGNORE INTO users (id, name) VALUES (?, ?)",
            (DEFAULT_USER_ID, "Standardbenutzer"),
        )
    return DEFAULT_USER_ID
