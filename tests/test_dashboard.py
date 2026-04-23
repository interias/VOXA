from __future__ import annotations

from fastapi.testclient import TestClient

from app.api import create_app
from app.db import (
    TranscriptionJobChunkRecord,
    TranscriptionJobChunkRepository,
    TranscriptionJobRecord,
    TranscriptionJobRepository,
    initialize_database,
    open_database,
)


def test_dashboard_pages_render(tmp_path, monkeypatch):
    work_dir = tmp_path / "work"
    work_dir.mkdir()
    (work_dir / "whisper-cli.exe").write_text("stub", encoding="utf-8")
    (work_dir / "ggml-base.bin").write_text("stub", encoding="utf-8")
    (work_dir / "ffmpeg.exe").write_text("stub", encoding="utf-8")

    monkeypatch.setenv("DICTATE_WORKDIR", str(work_dir))
    monkeypatch.setenv("DICTATE_AUDIO_DEVICE", "Mic")
    monkeypatch.setenv("DICTATE_WHISPER_EXE", str(work_dir / "whisper-cli.exe"))
    monkeypatch.setenv("DICTATE_MODEL_FILE", str(work_dir / "ggml-base.bin"))
    monkeypatch.setenv("DICTATE_FFMPEG", str(work_dir / "ffmpeg.exe"))

    app = create_app(database_path=tmp_path / "voxa.sqlite3", device_probe=lambda _config: ["Mic"])
    client = TestClient(app)

    for path, needle in [
        ("/", "VOXA"),
        ("/transcriptions", "MP4 transkribieren"),
        ("/sessions", "Sessions"),
        ("/metrics", "Metrics"),
        ("/diagnostics", "Diagnostik"),
        ("/settings", "Settings"),
    ]:
        response = client.get(path)
        assert response.status_code == 200
        assert needle in response.text

    overview = client.get("/")
    assert '/static/favicon.ico' in overview.text
    assert '/static/voxa-icon-32.png' in overview.text

    favicon = client.get("/static/favicon.ico")
    assert favicon.status_code == 200

    icon_192 = client.get("/static/voxa-icon-192.png")
    assert icon_192.status_code == 200


def test_dashboard_transcription_detail_page_renders_sqlite_job(tmp_path, monkeypatch):
    work_dir = tmp_path / "work"
    work_dir.mkdir()
    (work_dir / "whisper-cli.exe").write_text("stub", encoding="utf-8")
    (work_dir / "ggml-base.bin").write_text("stub", encoding="utf-8")
    (work_dir / "ffmpeg.exe").write_text("stub", encoding="utf-8")

    monkeypatch.setenv("DICTATE_WORKDIR", str(work_dir))
    monkeypatch.setenv("DICTATE_AUDIO_DEVICE", "Mic")
    monkeypatch.setenv("DICTATE_WHISPER_EXE", str(work_dir / "whisper-cli.exe"))
    monkeypatch.setenv("DICTATE_MODEL_FILE", str(work_dir / "ggml-base.bin"))
    monkeypatch.setenv("DICTATE_FFMPEG", str(work_dir / "ffmpeg.exe"))

    db_path = tmp_path / "voxa.sqlite3"
    connection = open_database(db_path)
    initialize_database(connection)
    job_repository = TranscriptionJobRepository(connection)
    chunk_repository = TranscriptionJobChunkRepository(connection)
    job_repository.upsert(
        TranscriptionJobRecord(
            id="job-1",
            source_filename="lecture.mp4",
            source_path="C:/tmp/lecture.mp4",
            audio_stream_index=1,
            language="de",
            status="completed",
            total_duration_ms=123000,
            processed_duration_ms=123000,
            progress_percent=100.0,
            current_chunk_index=3,
            total_chunks=3,
            transcript_text="Hallo Welt",
            transcript_path="C:/tmp/transcript.txt",
            error_message=None,
            created_at="2026-04-23T10:00:00Z",
            started_at="2026-04-23T10:00:01Z",
            updated_at="2026-04-23T10:02:01Z",
            finished_at="2026-04-23T10:02:01Z",
        )
    )
    chunk_repository.upsert(
        TranscriptionJobChunkRecord(
            id="chunk-1",
            job_id="job-1",
            chunk_index=1,
            start_seconds=0.0,
            duration_seconds=30.0,
            audio_path="C:/tmp/chunk-0001.wav",
            transcript_text="Hallo",
            status="completed",
            error_message=None,
            created_at="2026-04-23T10:00:01Z",
            updated_at="2026-04-23T10:00:02Z",
        )
    )
    connection.close()

    app = create_app(database_path=db_path, device_probe=lambda _config: ["Mic"])
    client = TestClient(app)

    response = client.get("/transcriptions/job-1")

    assert response.status_code == 200
    assert "lecture.mp4" in response.text
    assert "Hallo Welt" in response.text
    assert "Chunk-Übersicht" in response.text
    assert "Hallo" in response.text


def test_dashboard_transcription_detail_page_returns_404_for_missing_job(tmp_path, monkeypatch):
    work_dir = tmp_path / "work"
    work_dir.mkdir()
    (work_dir / "whisper-cli.exe").write_text("stub", encoding="utf-8")
    (work_dir / "ggml-base.bin").write_text("stub", encoding="utf-8")
    (work_dir / "ffmpeg.exe").write_text("stub", encoding="utf-8")

    monkeypatch.setenv("DICTATE_WORKDIR", str(work_dir))
    monkeypatch.setenv("DICTATE_AUDIO_DEVICE", "Mic")
    monkeypatch.setenv("DICTATE_WHISPER_EXE", str(work_dir / "whisper-cli.exe"))
    monkeypatch.setenv("DICTATE_MODEL_FILE", str(work_dir / "ggml-base.bin"))
    monkeypatch.setenv("DICTATE_FFMPEG", str(work_dir / "ffmpeg.exe"))

    app = create_app(database_path=tmp_path / "voxa.sqlite3", device_probe=lambda _config: ["Mic"])
    client = TestClient(app)

    response = client.get("/transcriptions/missing-job")

    assert response.status_code == 404
    assert "nicht mehr in SQLite vorhanden" in response.text
