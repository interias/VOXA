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

