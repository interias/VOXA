from __future__ import annotations

from pathlib import Path
from app.core.config import DictationConfig
from app.db import (
    TranscriptionJobChunkRepository,
    TranscriptionJobRepository,
    initialize_database,
    open_database,
)
from app.services import TranscriptionJobService


def make_config(tmp_path: Path) -> DictationConfig:
    return DictationConfig(
        work_dir=tmp_path,
        raw_recording_file=tmp_path / "recording.raw",
        recording_file=tmp_path / "recording.wav",
        pid_file=tmp_path / "ffmpeg.pid",
        transcript_file=tmp_path / "transcript.txt",
        whisper_exe=tmp_path / "whisper-cli.exe",
        model_file=tmp_path / "ggml-base.bin",
        audio_device="Test Microphone",
        language="de",
        ffmpeg_exe="ffmpeg",
    )


def test_transcription_job_service_processes_chunks_and_updates_progress(tmp_path):
    config = make_config(tmp_path)
    config.whisper_exe.write_text("stub", encoding="utf-8")
    config.model_file.write_text("stub", encoding="utf-8")
    source_file = tmp_path / "input.mp4"
    source_file.write_bytes(b"video-data")

    connection = open_database(tmp_path / "jobs.sqlite3")
    initialize_database(connection)
    repository = TranscriptionJobRepository(connection)
    chunk_repository = TranscriptionJobChunkRepository(connection)

    chunks: list[str] = []
    transcriber_calls: list[tuple[bool, str | None]] = []

    def fake_probe(_ffmpeg_exe: str, _media_path: Path) -> float:
        return 12.0

    def fake_extract(
        _ffmpeg_exe: str,
        _media_path: Path,
        *,
        start_seconds: float,
        duration_seconds: float,
        output_path: Path,
        audio_stream_index: int = 0,
    ) -> None:
        output_path.write_bytes(f"{start_seconds}:{duration_seconds}".encode("utf-8"))

    def fake_transcribe(
        _config: DictationConfig,
        *,
        update_clipboard: bool = True,
        clipboard_setter=None,
        audio_path: Path | None = None,
        transcript_output_path: Path | None = None,
        is_media: bool = False,
        initial_prompt: str | None = None,
    ) -> str:
        assert audio_path is not None
        transcriber_calls.append((is_media, initial_prompt))
        text = audio_path.stem
        chunks.append(text)
        if transcript_output_path is not None:
            transcript_output_path.write_text(text, encoding="utf-8")
        return text

    service = TranscriptionJobService(
        config,
        repository=repository,
        chunk_repository=chunk_repository,
        chunk_seconds=5.0,
        media_duration_probe=fake_probe,
        chunk_extractor=fake_extract,
        transcriber=fake_transcribe,
        session_id_factory=lambda: "job-1",
    )
    service._ensure_worker = lambda: None
    subscriber = service.subscribe()

    queued = service.submit_media_file(source_file, source_filename="input.mp4")
    message = subscriber.get(timeout=1.0)
    assert message is not None
    assert message.event == "job.queued"
    assert message.job.id == "job-1"
    service._process_job(queued.id)
    service.unsubscribe(subscriber)

    record = repository.get("job-1")
    assert record is not None
    assert record.status == "completed"
    assert record.progress_percent == 100.0
    assert record.current_chunk_index == 3
    assert record.total_chunks == 3
    assert record.transcript_text == "chunk-0001\nchunk-0002\nchunk-0003"
    assert record.transcript_raw_text == record.transcript_text
    assert record.refine_error is None
    assert chunks == ["chunk-0001", "chunk-0002", "chunk-0003"]
    assert transcriber_calls == [
        (True, None),
        (True, "chunk-0001"),
        (True, "chunk-0001 chunk-0002"),
    ]
    assert record.transcript_path is not None
    assert Path(record.transcript_path).read_text(encoding="utf-8") == record.transcript_text

    chunk_records = chunk_repository.list_for_job("job-1")
    assert [chunk.chunk_index for chunk in chunk_records] == [1, 2, 3]
    assert [chunk.status for chunk in chunk_records] == ["completed", "completed", "completed"]
    assert [chunk.transcript_text for chunk in chunk_records] == [
        "chunk-0001",
        "chunk-0002",
        "chunk-0003",
    ]
