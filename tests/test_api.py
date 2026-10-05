from __future__ import annotations

from fastapi.testclient import TestClient

from app.api import create_app
from app.db.database import initialize_database, open_database
from app.db.models import SessionRecord, TranscriptionJobRecord
from app.db.repository import SessionRepository
import app.services as app_services
from app.services import TranscriptionJobStatus


def test_api_exposes_health_status_and_sessions(tmp_path, monkeypatch):
    config_dir = tmp_path / "work"
    config_dir.mkdir()
    (config_dir / "ffmpeg.exe").write_text("stub", encoding="utf-8")

    monkeypatch.setenv("DICTATE_WORKDIR", str(config_dir))
    monkeypatch.setenv("DICTATE_AUDIO_DEVICE", "Mic")
    monkeypatch.setenv("DICTATE_FFMPEG", str(config_dir / "ffmpeg.exe"))
    monkeypatch.setenv("VOXA_REFINE_ENABLED", "0")
    monkeypatch.setenv("VOXA_RECORDING_OVERLAY", "0")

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


def test_api_starts_when_hotkey_registration_is_unavailable(tmp_path, monkeypatch):
    config_dir = tmp_path / "work"
    config_dir.mkdir()
    (config_dir / "ffmpeg.exe").write_text("stub", encoding="utf-8")

    monkeypatch.setenv("DICTATE_WORKDIR", str(config_dir))
    monkeypatch.setenv("DICTATE_AUDIO_DEVICE", "Mic")
    monkeypatch.setenv("DICTATE_FFMPEG", str(config_dir / "ffmpeg.exe"))
    monkeypatch.setenv("VOXA_REFINE_ENABLED", "0")
    monkeypatch.setenv("VOXA_RECORDING_OVERLAY", "0")

    instances = []

    class FailingHotkeyService:
        def __init__(self, _config, *, agent_service):
            self.agent_service = agent_service
            self.stopped = False
            self.joined = False
            instances.append(self)

        def start(self):
            raise app_services.HotkeyRegistrationError("hotkey busy")

        def stop(self):
            self.stopped = True

        def join(self, timeout=None):
            self.joined = True

    monkeypatch.setattr(app_services, "HotkeyService", FailingHotkeyService)

    app = create_app(
        database_path=tmp_path / "voxa.sqlite3",
        device_probe=lambda _config: ["Mic"],
        enable_hotkey=True,
    )

    with TestClient(app) as client:
        response = client.get("/api/health")

    hotkey_check = next(
        check for check in response.json()["checks"] if check["name"] == "hotkey"
    )
    assert response.status_code == 200
    assert app.state.hotkey_startup_error == "hotkey busy"
    assert hotkey_check == {
        "name": "hotkey",
        "healthy": False,
        "message": "hotkey busy",
    }
    assert instances[0].stopped is True
    assert instances[0].joined is True


def test_api_put_config_persists_override(tmp_path, monkeypatch):
    config_dir = tmp_path / "work"
    config_dir.mkdir()
    (config_dir / "ffmpeg.exe").write_text("stub", encoding="utf-8")

    monkeypatch.setenv("DICTATE_WORKDIR", str(config_dir))
    monkeypatch.setenv("DICTATE_AUDIO_DEVICE", "Mic")
    monkeypatch.setenv("DICTATE_FFMPEG", str(config_dir / "ffmpeg.exe"))

    app = create_app(database_path=tmp_path / "voxa.sqlite3", device_probe=lambda _config: ["Mic"])
    client = TestClient(app)

    response = client.put(
        "/api/config",
        json={
            "language": "en",
            "transcription_profile": "quality",
            "whisper_threads": 8,
            "whisper_prompt": "VOXA GitHub",
            "media_vad_enabled": False,
            "whisper_vad_model_file": "C:/models/ggml-silero.bin",
            "faster_whisper_model": "distil-large-v3",
            "faster_whisper_device": "cpu",
            "faster_whisper_compute_type": "int8",
            "media_batch_size": 6,
            "preload_transcription_model": True,
            "transcription_runtime_mode": "warm_process",
        },
    )

    assert response.status_code == 200
    assert response.json()["overrides"]["language"] == "en"
    assert response.json()["transcription_profile"] == "quality"
    assert response.json()["whisper_threads"] == 8
    assert response.json()["whisper_prompt"] == "VOXA GitHub"
    assert response.json()["media_vad_enabled"] is False
    assert response.json()["faster_whisper_model"] == "distil-large-v3"
    assert response.json()["media_batch_size"] == 6
    assert response.json()["preload_transcription_model"] is True
    assert response.json()["transcription_runtime_mode"] == "warm_process"

    config_response = client.get("/api/config")
    assert config_response.json()["language"] == "en"
    assert config_response.json()["whisper_vad_model_file"] == "C:/models/ggml-silero.bin"
    assert config_response.json()["faster_whisper_compute_type"] == "int8"


def test_api_recording_flow_persists_session_and_events(tmp_path, monkeypatch):
    config_dir = tmp_path / "work"
    config_dir.mkdir()
    (config_dir / "ffmpeg.exe").write_text("stub", encoding="utf-8")

    monkeypatch.setenv("DICTATE_WORKDIR", str(config_dir))
    monkeypatch.setenv("DICTATE_AUDIO_DEVICE", "Mic")
    monkeypatch.setenv("DICTATE_FFMPEG", str(config_dir / "ffmpeg.exe"))
    monkeypatch.setenv("VOXA_REFINE_ENABLED", "0")
    monkeypatch.setenv("VOXA_RECORDING_OVERLAY", "0")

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
    assert sessions.json()[0]["model_name"] == "large-v3-turbo"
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


def test_api_transcription_upload_creates_job_and_lists_it(tmp_path, monkeypatch):
    work_dir = tmp_path / "work"
    work_dir.mkdir()
    (work_dir / "ffmpeg.exe").write_text("stub", encoding="utf-8")

    monkeypatch.setenv("DICTATE_WORKDIR", str(work_dir))
    monkeypatch.setenv("DICTATE_AUDIO_DEVICE", "Mic")
    monkeypatch.setenv("DICTATE_FFMPEG", str(work_dir / "ffmpeg.exe"))

    app = create_app(database_path=tmp_path / "voxa.sqlite3", device_probe=lambda _config: ["Mic"])

    staged_sources = []

    def fake_submit(source_path, *, source_filename=None, audio_stream_index=0, language=None):
        staged_sources.append((source_path, source_filename, audio_stream_index, language))
        return TranscriptionJobStatus(
            id="job-123",
            source_filename=source_filename,
            source_path=str(source_path),
            audio_stream_index=0,
            language=language,
            status="queued",
            total_duration_ms=None,
            processed_duration_ms=0,
            progress_percent=0.0,
            current_chunk_index=None,
            total_chunks=None,
            transcript_text=None,
            transcript_raw_text=None,
            refine_error=None,
            transcript_path=None,
            error_message=None,
            created_at="2026-04-23T00:00:00Z",
            started_at=None,
            updated_at="2026-04-23T00:00:00Z",
            finished_at=None,
        )

    app.state.transcription_job_service.submit_media_file = fake_submit
    client = TestClient(app)

    response = client.post(
        "/api/transcriptions",
        files={"file": ("video.mp4", b"video-data", "video/mp4")},
        data={"language": "en"},
    )

    assert response.status_code == 200
    assert response.json()["id"] == "job-123"
    assert staged_sources[0][1] == "video.mp4"
    assert staged_sources[0][2] == 0
    assert staged_sources[0][3] == "en"

    app.state.transcription_job_service._repository.upsert(
        TranscriptionJobRecord(
            id="job-123",
            source_filename="video.mp4",
            source_path="C:/tmp/video.mp4",
            audio_stream_index=0,
            language="en",
            status="queued",
            total_duration_ms=None,
            processed_duration_ms=0,
            progress_percent=0.0,
            current_chunk_index=None,
            total_chunks=None,
            transcript_text=None,
            transcript_raw_text=None,
            refine_error=None,
            transcript_path=None,
            error_message=None,
            created_at="2026-04-23T00:00:00Z",
            started_at=None,
            updated_at="2026-04-23T00:00:00Z",
            finished_at=None,
        )
    )

    jobs = client.get("/api/transcriptions")
    job = client.get("/api/transcriptions/job-123")
    cancelled = client.post("/api/transcriptions/job-123/cancel")

    assert jobs.status_code == 200
    assert job.status_code == 200
    assert cancelled.status_code == 200
    assert jobs.json()[0]["id"] == "job-123"
    assert job.json()["source_filename"] == "video.mp4"


def test_api_transcription_event_stream_emits_updates(tmp_path, monkeypatch):
    work_dir = tmp_path / "work"
    work_dir.mkdir()
    (work_dir / "ffmpeg.exe").write_text("stub", encoding="utf-8")

    monkeypatch.setenv("DICTATE_WORKDIR", str(work_dir))
    monkeypatch.setenv("DICTATE_AUDIO_DEVICE", "Mic")
    monkeypatch.setenv("DICTATE_FFMPEG", str(work_dir / "ffmpeg.exe"))

    app = create_app(database_path=tmp_path / "voxa.sqlite3", device_probe=lambda _config: ["Mic"])

    from queue import Queue

    def fake_subscribe():
        queue = Queue()
        queue.put(None)
        return queue

    app.state.transcription_job_service.subscribe = fake_subscribe
    app.state.transcription_job_service.unsubscribe = lambda _queue: None
    client = TestClient(app)

    response = client.get("/api/transcriptions/events")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
