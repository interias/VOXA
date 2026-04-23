from __future__ import annotations

from app.db.database import initialize_database, open_database
from app.db.models import EventRecord, SessionRecord
from app.db.repository import ConfigRepository, EventRepository, SessionRepository


def make_connection(tmp_path):
    connection = open_database(tmp_path / "voxa.sqlite3")
    initialize_database(connection)
    return connection


def test_initialize_database_creates_expected_tables(tmp_path):
    connection = make_connection(tmp_path)

    rows = connection.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name"
    ).fetchall()

    assert [row["name"] for row in rows] == [
        "config",
        "events",
        "sessions",
        "transcription_job_chunks",
        "transcription_jobs",
    ]


def test_session_repository_round_trips_record(tmp_path):
    connection = make_connection(tmp_path)
    repository = SessionRepository(connection)

    record = SessionRecord(
        id="session-1",
        started_at="2026-04-22T10:00:00Z",
        stopped_at="2026-04-22T10:01:00Z",
        transcribed_at="2026-04-22T10:01:05Z",
        status="completed",
        recording_duration_ms=60000,
        transcription_duration_ms=5000,
        end_to_end_duration_ms=65000,
        input_device="Mic 1",
        language="de",
        model_name="ggml-base.bin",
        injection_mode="paste",
        target_app="Code",
        target_window_title="main.py - VS Code",
        text="Hallo Welt",
        char_count=10,
        word_count=2,
        error_message=None,
    )

    repository.upsert(record)

    loaded = repository.get("session-1")

    assert loaded == record


def test_event_repository_inserts_record(tmp_path):
    connection = make_connection(tmp_path)
    session_repository = SessionRepository(connection)
    event_repository = EventRepository(connection)

    session_repository.upsert(
        SessionRecord(
            id="session-2",
            started_at="2026-04-22T10:10:00Z",
            stopped_at=None,
            transcribed_at=None,
            status="recording",
            recording_duration_ms=None,
            transcription_duration_ms=None,
            end_to_end_duration_ms=None,
            input_device=None,
            language=None,
            model_name=None,
            injection_mode=None,
            target_app=None,
            target_window_title=None,
            text=None,
            char_count=None,
            word_count=None,
            error_message=None,
        )
    )

    event_repository.insert(
        EventRecord(
            id="event-1",
            session_id="session-2",
            type="recording.started",
            severity="info",
            created_at="2026-04-22T10:10:01Z",
            payload_json='{"source":"hotkey"}',
        )
    )

    row = connection.execute("SELECT * FROM events WHERE id = ?", ("event-1",)).fetchone()

    assert row["session_id"] == "session-2"
    assert row["type"] == "recording.started"
    assert row["payload_json"] == '{"source":"hotkey"}'


def test_config_repository_round_trips_value(tmp_path):
    connection = make_connection(tmp_path)
    repository = ConfigRepository(connection)

    repository.set("language", "de", "2026-04-22T10:15:00Z")
    repository.set("language", "en", "2026-04-22T10:16:00Z")

    assert repository.get("language") == "en"
