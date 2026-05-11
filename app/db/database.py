from __future__ import annotations

import sqlite3
from pathlib import Path


SCHEMA_STATEMENTS = (
    """
    CREATE TABLE IF NOT EXISTS sessions (
        id TEXT PRIMARY KEY,
        started_at TEXT NOT NULL,
        stopped_at TEXT,
        transcribed_at TEXT,
        status TEXT NOT NULL,
        recording_duration_ms INTEGER,
        transcription_duration_ms INTEGER,
        end_to_end_duration_ms INTEGER,
        input_device TEXT,
        language TEXT,
        model_name TEXT,
        injection_mode TEXT,
        target_app TEXT,
        target_window_title TEXT,
        text TEXT,
        char_count INTEGER,
        word_count INTEGER,
        error_message TEXT
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS events (
        id TEXT PRIMARY KEY,
        session_id TEXT,
        type TEXT NOT NULL,
        severity TEXT NOT NULL,
        created_at TEXT NOT NULL,
        payload_json TEXT NOT NULL,
        FOREIGN KEY(session_id) REFERENCES sessions(id) ON DELETE SET NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS config (
        key TEXT PRIMARY KEY,
        value TEXT NOT NULL,
        updated_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS transcription_jobs (
        id TEXT PRIMARY KEY,
        source_filename TEXT,
        source_path TEXT NOT NULL,
        audio_stream_index INTEGER,
        language TEXT,
        status TEXT NOT NULL,
        total_duration_ms INTEGER,
        processed_duration_ms INTEGER,
        progress_percent REAL,
        current_chunk_index INTEGER,
        total_chunks INTEGER,
        transcript_text TEXT,
        transcript_path TEXT,
        error_message TEXT,
        created_at TEXT NOT NULL,
        started_at TEXT,
        updated_at TEXT NOT NULL,
        finished_at TEXT
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS transcription_job_chunks (
        id TEXT PRIMARY KEY,
        job_id TEXT NOT NULL,
        chunk_index INTEGER NOT NULL,
        start_seconds REAL NOT NULL,
        duration_seconds REAL NOT NULL,
        audio_path TEXT,
        transcript_text TEXT,
        status TEXT NOT NULL,
        error_message TEXT,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        FOREIGN KEY(job_id) REFERENCES transcription_jobs(id) ON DELETE CASCADE,
        UNIQUE(job_id, chunk_index)
    )
    """,
)


def open_database(database_path: Path | str) -> sqlite3.Connection:
    connection = sqlite3.connect(str(database_path), check_same_thread=False)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    return connection


def _migrate_transcription_jobs(connection: sqlite3.Connection) -> None:
    rows = connection.execute("PRAGMA table_info(transcription_jobs)").fetchall()
    columns = {str(row[1]) for row in rows}
    if "transcript_raw_text" not in columns:
        connection.execute(
            "ALTER TABLE transcription_jobs ADD COLUMN transcript_raw_text TEXT"
        )
    if "refine_error" not in columns:
        connection.execute(
            "ALTER TABLE transcription_jobs ADD COLUMN refine_error TEXT"
        )


def initialize_database(connection: sqlite3.Connection) -> None:
    for statement in SCHEMA_STATEMENTS:
        connection.execute(statement)
    _migrate_transcription_jobs(connection)
    connection.commit()
