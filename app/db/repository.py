from __future__ import annotations

from dataclasses import asdict
import sqlite3
from threading import RLock

from .models import (
    EventRecord,
    SessionRecord,
    TranscriptionJobChunkRecord,
    TranscriptionJobRecord,
)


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


class TranscriptionJobRepository:
    def __init__(self, connection: sqlite3.Connection) -> None:
        self._connection = connection
        self._lock = RLock()

    def upsert(self, record: TranscriptionJobRecord) -> None:
        with self._lock:
            self._connection.execute(
                """
                INSERT INTO transcription_jobs (
                    id, source_filename, source_path, audio_stream_index, language, status,
                    total_duration_ms, processed_duration_ms, progress_percent,
                    current_chunk_index, total_chunks, transcript_text,
                    transcript_raw_text, refine_error,
                    transcript_path, error_message, created_at, started_at,
                    updated_at, finished_at
                ) VALUES (
                    :id, :source_filename, :source_path, :audio_stream_index, :language, :status,
                    :total_duration_ms, :processed_duration_ms, :progress_percent,
                    :current_chunk_index, :total_chunks, :transcript_text,
                    :transcript_raw_text, :refine_error,
                    :transcript_path, :error_message, :created_at, :started_at,
                    :updated_at, :finished_at
                )
                ON CONFLICT(id) DO UPDATE SET
                    source_filename=excluded.source_filename,
                    source_path=excluded.source_path,
                    audio_stream_index=excluded.audio_stream_index,
                    language=excluded.language,
                    status=excluded.status,
                    total_duration_ms=excluded.total_duration_ms,
                    processed_duration_ms=excluded.processed_duration_ms,
                    progress_percent=excluded.progress_percent,
                    current_chunk_index=excluded.current_chunk_index,
                    total_chunks=excluded.total_chunks,
                    transcript_text=excluded.transcript_text,
                    transcript_raw_text=excluded.transcript_raw_text,
                    refine_error=excluded.refine_error,
                    transcript_path=excluded.transcript_path,
                    error_message=excluded.error_message,
                    created_at=excluded.created_at,
                    started_at=excluded.started_at,
                    updated_at=excluded.updated_at,
                    finished_at=excluded.finished_at
                """,
                asdict(record),
            )
            self._connection.commit()

    def get(self, job_id: str) -> TranscriptionJobRecord | None:
        with self._lock:
            row = self._connection.execute(
                "SELECT * FROM transcription_jobs WHERE id = ?",
                (job_id,),
            ).fetchone()
        if row is None:
            return None
        return TranscriptionJobRecord(**dict(row))

    def list(self, *, limit: int = 50, offset: int = 0) -> list[TranscriptionJobRecord]:
        with self._lock:
            rows = self._connection.execute(
                "SELECT * FROM transcription_jobs ORDER BY created_at DESC LIMIT ? OFFSET ?",
                (limit, offset),
            ).fetchall()
        return [TranscriptionJobRecord(**dict(row)) for row in rows]


class TranscriptionJobChunkRepository:
    def __init__(self, connection: sqlite3.Connection) -> None:
        self._connection = connection
        self._lock = RLock()

    def upsert(self, record: TranscriptionJobChunkRecord) -> None:
        with self._lock:
            self._connection.execute(
                """
                INSERT INTO transcription_job_chunks (
                    id, job_id, chunk_index, start_seconds, duration_seconds,
                    audio_path, transcript_text, status, error_message,
                    created_at, updated_at
                ) VALUES (
                    :id, :job_id, :chunk_index, :start_seconds, :duration_seconds,
                    :audio_path, :transcript_text, :status, :error_message,
                    :created_at, :updated_at
                )
                ON CONFLICT(job_id, chunk_index) DO UPDATE SET
                    audio_path=excluded.audio_path,
                    transcript_text=excluded.transcript_text,
                    status=excluded.status,
                    error_message=excluded.error_message,
                    updated_at=excluded.updated_at
                """,
                asdict(record),
            )
            self._connection.commit()

    def list_for_job(self, job_id: str) -> list[TranscriptionJobChunkRecord]:
        with self._lock:
            rows = self._connection.execute(
                """
                SELECT * FROM transcription_job_chunks
                WHERE job_id = ?
                ORDER BY chunk_index ASC
                """,
                (job_id,),
            ).fetchall()
        return [TranscriptionJobChunkRecord(**dict(row)) for row in rows]
