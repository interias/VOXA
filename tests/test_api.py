from __future__ import annotations

from fastapi.testclient import TestClient

from app.api import create_app
from app.db.database import initialize_database, open_database
from app.db.models import SessionRecord
from app.db.repository import SessionRepository


def test_api_exposes_health_status_and_sessions(tmp_path, monkeypatch):
    config_dir = tmp_path / "work"
    config_dir.mkdir()
    (config_dir / "whisper-cli.exe").write_text("stub", encoding="utf-8")
    (config_dir / "ggml-base.bin").write_text("stub", encoding="utf-8")
    (config_dir / "ffmpeg.exe").write_text("stub", encoding="utf-8")

    monkeypatch.setenv("DICTATE_WORKDIR", str(config_dir))
    monkeypatch.setenv("DICTATE_AUDIO_DEVICE", "Mic")
    monkeypatch.setenv("DICTATE_WHISPER_EXE", str(config_dir / "whisper-cli.exe"))
    monkeypatch.setenv("DICTATE_MODEL_FILE", str(config_dir / "ggml-base.bin"))
    monkeypatch.setenv("DICTATE_FFMPEG", str(config_dir / "ffmpeg.exe"))

    db_path = tmp_path / "voxa.sqlite3"
    connection = open_database(db_path)
    initialize_database(connection)
    session_repository = SessionRepository(connection)
    session_repository.upsert(
        SessionRecord(
            id="session-1",
            started_at="2026-04-22T10:00:00Z",
            stopped_at=None,
            transcribed_at=None,
            status="recording",
            recording_duration_ms=None,
            transcription_duration_ms=None,
            end_to_end_duration_ms=None,
            input_device="Mic",
            language="de",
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
    connection.close()

    app = create_app(database_path=db_path, device_probe=lambda _config: ["Mic"])
    client = TestClient(app)

    health = client.get("/api/health")
    status = client.get("/api/status")
    config = client.get("/api/config")
    metrics = client.get("/api/metrics/summary")
    sessions = client.get("/api/sessions")
    session = client.get("/api/sessions/session-1")

    assert health.status_code == 200
    assert status.status_code == 200
    assert config.status_code == 200
    assert metrics.status_code == 200
    assert sessions.status_code == 200
    assert session.status_code == 200
    assert sessions.json()[0]["id"] == "session-1"
    assert session.json()["status"] == "recording"
    assert metrics.json()["total_sessions"] == 1


def test_api_put_config_persists_override(tmp_path, monkeypatch):
    config_dir = tmp_path / "work"
    config_dir.mkdir()
    (config_dir / "whisper-cli.exe").write_text("stub", encoding="utf-8")
    (config_dir / "ggml-base.bin").write_text("stub", encoding="utf-8")
    (config_dir / "ffmpeg.exe").write_text("stub", encoding="utf-8")

    monkeypatch.setenv("DICTATE_WORKDIR", str(config_dir))
    monkeypatch.setenv("DICTATE_AUDIO_DEVICE", "Mic")
    monkeypatch.setenv("DICTATE_WHISPER_EXE", str(config_dir / "whisper-cli.exe"))
    monkeypatch.setenv("DICTATE_MODEL_FILE", str(config_dir / "ggml-base.bin"))
    monkeypatch.setenv("DICTATE_FFMPEG", str(config_dir / "ffmpeg.exe"))

    app = create_app(database_path=tmp_path / "voxa.sqlite3", device_probe=lambda _config: ["Mic"])
    client = TestClient(app)

    response = client.put("/api/config", json={"language": "en"})

    assert response.status_code == 200
    assert response.json()["overrides"]["language"] == "en"

    config_response = client.get("/api/config")
    assert config_response.json()["language"] == "en"


def test_api_recording_flow_persists_session_and_events(tmp_path, monkeypatch):
    config_dir = tmp_path / "work"
    config_dir.mkdir()
    (config_dir / "whisper-cli.exe").write_text("stub", encoding="utf-8")
    (config_dir / "ggml-base.bin").write_text("stub", encoding="utf-8")
    (config_dir / "ffmpeg.exe").write_text("stub", encoding="utf-8")

    monkeypatch.setenv("DICTATE_WORKDIR", str(config_dir))
    monkeypatch.setenv("DICTATE_AUDIO_DEVICE", "Mic")
    monkeypatch.setenv("DICTATE_WHISPER_EXE", str(config_dir / "whisper-cli.exe"))
    monkeypatch.setenv("DICTATE_MODEL_FILE", str(config_dir / "ggml-base.bin"))
    monkeypatch.setenv("DICTATE_FFMPEG", str(config_dir / "ffmpeg.exe"))

    db_path = tmp_path / "voxa.sqlite3"
    app = create_app(database_path=db_path, device_probe=lambda _config: ["Mic"], enable_hotkey=False)

    agent = app.state.agent_service
    agent._process_starter = lambda _config: object()
    agent._process_stopper = lambda _process, _config: None
    agent._transcribe = lambda _config, update_clipboard=True, clipboard_setter=None: "Hallo Dashboard"
    agent._paste = lambda _hwnd: None
    agent._type = lambda _text, _hwnd: None
    agent._sound = lambda _event: None
    agent._get_target_window = lambda: 999
    agent._sleep = lambda _seconds: None
    agent._session_id_factory = lambda: "session-api"

    client = TestClient(app)

    start = client.post("/api/recording/start")
    stop = client.post("/api/recording/start")
    sessions = client.get("/api/sessions")
    metrics = client.get("/api/metrics/summary")

    assert start.status_code == 200
    assert stop.status_code == 200
    assert sessions.status_code == 200
    assert metrics.status_code == 200
    assert sessions.json()[0]["id"] == "session-api"
    assert sessions.json()[0]["status"] == "completed"
    assert sessions.json()[0]["text"] == "Hallo Dashboard"
    assert metrics.json()["total_sessions"] == 1

    connection = open_database(db_path)
    event_types = [
        row["type"]
        for row in connection.execute(
            "SELECT type FROM events WHERE session_id = ? ORDER BY created_at",
            ("session-api",),
        ).fetchall()
    ]
    assert event_types == [
        "recording.started",
        "recording.stopped",
        "transcription.completed",
        "recording.completed",
    ]
