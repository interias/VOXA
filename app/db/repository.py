from __future__ import annotations

from dataclasses import asdict
import sqlite3
from threading import RLock

from .models import EventRecord, SessionRecord


class SessionRepository:
    def __init__(self, connection: sqlite3.Connection) -> None:
        self._connection = connection
        self._lock = RLock()

    def upsert(self, record: SessionRecord) -> None:
        with self._lock:
            self._connection.execute(
                """
                INSERT INTO sessions (
                    id, started_at, stopped_at, transcribed_at, status,
                    recording_duration_ms, transcription_duration_ms, end_to_end_duration_ms,
                    input_device, language, model_name, injection_mode,
                    target_app, target_window_title, text, char_count, word_count, error_message
                ) VALUES (
                    :id, :started_at, :stopped_at, :transcribed_at, :status,
                    :recording_duration_ms, :transcription_duration_ms, :end_to_end_duration_ms,
                    :input_device, :language, :model_name, :injection_mode,
                    :target_app, :target_window_title, :text, :char_count, :word_count, :error_message
                )
                ON CONFLICT(id) DO UPDATE SET
                    started_at=excluded.started_at,
                    stopped_at=excluded.stopped_at,
                    transcribed_at=excluded.transcribed_at,
                    status=excluded.status,
                    recording_duration_ms=excluded.recording_duration_ms,
                    transcription_duration_ms=excluded.transcription_duration_ms,
                    end_to_end_duration_ms=excluded.end_to_end_duration_ms,
                    input_device=excluded.input_device,
                    language=excluded.language,
                    model_name=excluded.model_name,
                    injection_mode=excluded.injection_mode,
                    target_app=excluded.target_app,
                    target_window_title=excluded.target_window_title,
                    text=excluded.text,
                    char_count=excluded.char_count,
                    word_count=excluded.word_count,
                    error_message=excluded.error_message
                """,
                asdict(record),
            )
            self._connection.commit()

    def get(self, session_id: str) -> SessionRecord | None:
        with self._lock:
            row = self._connection.execute(
                "SELECT * FROM sessions WHERE id = ?",
                (session_id,),
            ).fetchone()
        if row is None:
            return None
        return SessionRecord(**dict(row))

    def list(self, *, limit: int = 50, offset: int = 0) -> list[SessionRecord]:
        with self._lock:
            rows = self._connection.execute(
                "SELECT * FROM sessions ORDER BY started_at DESC LIMIT ? OFFSET ?",
                (limit, offset),
            ).fetchall()
        return [SessionRecord(**dict(row)) for row in rows]


class EventRepository:
    def __init__(self, connection: sqlite3.Connection) -> None:
        self._connection = connection
        self._lock = RLock()

    def insert(self, record: EventRecord) -> None:
        with self._lock:
            self._connection.execute(
                """
                INSERT INTO events (id, session_id, type, severity, created_at, payload_json)
                VALUES (:id, :session_id, :type, :severity, :created_at, :payload_json)
                """,
                asdict(record),
            )
            self._connection.commit()


class ConfigRepository:
    def __init__(self, connection: sqlite3.Connection) -> None:
        self._connection = connection
        self._lock = RLock()

    def set(self, key: str, value: str, updated_at: str) -> None:
        with self._lock:
            self._connection.execute(
                """
                INSERT INTO config (key, value, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET
                    value=excluded.value,
                    updated_at=excluded.updated_at
                """,
                (key, value, updated_at),
            )
            self._connection.commit()

    def get(self, key: str) -> str | None:
        with self._lock:
            row = self._connection.execute(
                "SELECT value FROM config WHERE key = ?",
                (key,),
            ).fetchone()
        if row is None:
            return None
        return str(row["value"])

    def list(self) -> dict[str, str]:
        with self._lock:
            rows = self._connection.execute(
                "SELECT key, value FROM config ORDER BY key"
            ).fetchall()
        return {str(row["key"]): str(row["value"]) for row in rows}
