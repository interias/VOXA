from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from app.db import SessionRepository
from app.db.models import SessionRecord


@dataclass(frozen=True, slots=True)
class MetricsSummary:
    total_sessions: int
    sessions_today: int
    sessions_this_week: int
    average_recording_duration_ms: int | None
    average_transcription_duration_ms: int | None
    average_end_to_end_duration_ms: int | None
    success_rate: float
    fallback_injection_rate: float
    error_count: int


class MetricsService:
    def __init__(self, session_repository: SessionRepository) -> None:
        self._session_repository = session_repository

    def summary(self) -> MetricsSummary:
        sessions = self._session_repository.list(limit=10_000)
        if not sessions:
            return MetricsSummary(
                total_sessions=0,
                sessions_today=0,
                sessions_this_week=0,
                average_recording_duration_ms=None,
                average_transcription_duration_ms=None,
                average_end_to_end_duration_ms=None,
                success_rate=0.0,
                fallback_injection_rate=0.0,
                error_count=0,
            )

        now = datetime.now(timezone.utc)
        today_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
        week_start = today_start - timedelta(days=today_start.weekday())

        sessions_today = 0
        sessions_this_week = 0
        successes = 0
        fallback_uses = 0
        error_count = 0
        recording_durations: list[int] = []
        transcription_durations: list[int] = []
        end_to_end_durations: list[int] = []

        for session in sessions:
            started_at = _parse_timestamp(session.started_at)
            if started_at >= today_start:
                sessions_today += 1
            if started_at >= week_start:
                sessions_this_week += 1

            if session.status == "completed":
                successes += 1
            if session.error_message:
                error_count += 1
            if session.injection_mode and session.injection_mode != "paste":
                fallback_uses += 1

            if session.recording_duration_ms is not None:
                recording_durations.append(session.recording_duration_ms)
            if session.transcription_duration_ms is not None:
                transcription_durations.append(session.transcription_duration_ms)
            if session.end_to_end_duration_ms is not None:
                end_to_end_durations.append(session.end_to_end_duration_ms)

        total_sessions = len(sessions)
        return MetricsSummary(
            total_sessions=total_sessions,
            sessions_today=sessions_today,
            sessions_this_week=sessions_this_week,
            average_recording_duration_ms=_average(recording_durations),
            average_transcription_duration_ms=_average(transcription_durations),
            average_end_to_end_duration_ms=_average(end_to_end_durations),
            success_rate=round(successes / total_sessions, 4),
            fallback_injection_rate=round(fallback_uses / total_sessions, 4),
            error_count=error_count,
        )


def _average(values: list[int]) -> int | None:
    if not values:
        return None
    return int(sum(values) / len(values))


def _parse_timestamp(value: str) -> datetime:
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)
