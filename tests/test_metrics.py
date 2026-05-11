from __future__ import annotations

from datetime import datetime, timedelta, timezone

from app.db.database import initialize_database, open_database
from app.db.models import SessionRecord
from app.db.repository import SessionRepository
import app.services.metrics_service as metrics_module
from app.services.metrics_service import MetricsService


def _make_connection(tmp_path):
    connection = open_database(tmp_path / "voxa.sqlite3")
    initialize_database(connection)
    return connection


def _timestamp(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat()


def test_metrics_summary_aggregates_sessions(tmp_path, monkeypatch):
    connection = _make_connection(tmp_path)
    repository = SessionRepository(connection)
    now = datetime(2026, 5, 13, 12, 0, tzinfo=timezone.utc)

    class FixedDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            if tz is None:
                return now.replace(tzinfo=None)
            return now.astimezone(tz)

    monkeypatch.setattr(metrics_module, "datetime", FixedDatetime)
    today = now.replace(hour=10, minute=0, second=0, microsecond=0)
    week = today - timedelta(days=1)
    previous_week = today - timedelta(days=8)

    repository.upsert(
        SessionRecord(
            id="s1",
            started_at=_timestamp(today),
            stopped_at=_timestamp(today + timedelta(seconds=30)),
            transcribed_at=_timestamp(today + timedelta(seconds=35)),
            status="completed",
            recording_duration_ms=30000,
            transcription_duration_ms=5000,
            end_to_end_duration_ms=35000,
            input_device="Mic",
            language="de",
            model_name="base",
            injection_mode="paste",
            target_app="Code",
            target_window_title="File",
            text="Hallo",
            char_count=5,
            word_count=1,
            error_message=None,
        )
    )
    repository.upsert(
        SessionRecord(
            id="s2",
            started_at=_timestamp(week),
            stopped_at=_timestamp(week + timedelta(seconds=20)),
            transcribed_at=_timestamp(week + timedelta(seconds=25)),
            status="completed",
            recording_duration_ms=20000,
            transcription_duration_ms=4000,
            end_to_end_duration_ms=24000,
            input_device="Mic",
            language="de",
            model_name="base",
            injection_mode="unicode",
            target_app="Code",
            target_window_title="File",
            text="Welt",
            char_count=4,
            word_count=1,
            error_message=None,
        )
    )
    repository.upsert(
        SessionRecord(
            id="s3",
            started_at=_timestamp(previous_week),
            stopped_at=_timestamp(previous_week + timedelta(seconds=10)),
            transcribed_at=None,
            status="error",
            recording_duration_ms=10000,
            transcription_duration_ms=None,
            end_to_end_duration_ms=None,
            input_device="Mic",
            language="de",
            model_name="base",
            injection_mode="paste",
            target_app=None,
            target_window_title=None,
            text=None,
            char_count=None,
            word_count=None,
            error_message="boom",
        )
    )

    summary = MetricsService(repository).summary()

    assert summary.total_sessions == 3
    assert summary.sessions_today == 1
    assert summary.sessions_this_week == 2
    assert summary.average_recording_duration_ms == 20000
    assert summary.average_transcription_duration_ms == 4500
    assert summary.average_end_to_end_duration_ms == 29500
    assert summary.success_rate == 0.6667
    assert summary.fallback_injection_rate == 0.3333
    assert summary.error_count == 1
