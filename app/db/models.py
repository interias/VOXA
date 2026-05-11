from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class SessionRecord:
    id: str
    started_at: str
    stopped_at: str | None
    transcribed_at: str | None
    status: str
    recording_duration_ms: int | None
    transcription_duration_ms: int | None
    end_to_end_duration_ms: int | None
    input_device: str | None
    language: str | None
    model_name: str | None
    injection_mode: str | None
    target_app: str | None
    target_window_title: str | None
    text: str | None
    char_count: int | None
    word_count: int | None
    error_message: str | None


@dataclass(frozen=True, slots=True)
class EventRecord:
    id: str
    session_id: str | None
    type: str
    severity: str
    created_at: str
    payload_json: str


@dataclass(frozen=True, slots=True)
class TranscriptionJobRecord:
    id: str
    source_filename: str | None
    source_path: str
    audio_stream_index: int | None
    language: str | None
    status: str
    total_duration_ms: int | None
    processed_duration_ms: int | None
    progress_percent: float | None
    current_chunk_index: int | None
    total_chunks: int | None
    transcript_text: str | None
    transcript_raw_text: str | None
    refine_error: str | None
    transcript_path: str | None
    error_message: str | None
    created_at: str
    started_at: str | None
    updated_at: str
    finished_at: str | None


@dataclass(frozen=True, slots=True)
class TranscriptionJobChunkRecord:
    id: str
    job_id: str
    chunk_index: int
    start_seconds: float
    duration_seconds: float
    audio_path: str | None
    transcript_text: str | None
    status: str
    error_message: str | None
    created_at: str
    updated_at: str
