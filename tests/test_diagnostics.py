from __future__ import annotations

from app.core.config import DictationConfig
from app.diagnostics import DiagnosticsService


def make_config(tmp_path):
    return DictationConfig(
        work_dir=tmp_path,
        raw_recording_file=tmp_path / "recording.raw",
        recording_file=tmp_path / "recording.wav",
        pid_file=tmp_path / "ffmpeg.pid",
        transcript_file=tmp_path / "transcript.txt",
        whisper_exe=tmp_path / "whisper-cli.exe",
        model_file=tmp_path / "ggml-base.bin",
        audio_device="Mic",
        language="de",
        ffmpeg_exe=str(tmp_path / "ffmpeg.exe"),
    )


def test_diagnostics_service_reports_healthy_checks(tmp_path):
    config = make_config(tmp_path)
    config.whisper_exe.write_text("stub", encoding="utf-8")
    config.model_file.write_text("stub", encoding="utf-8")
    (tmp_path / "ffmpeg.exe").write_text("stub", encoding="utf-8")

    service = DiagnosticsService(
        config,
        device_probe=lambda _config: ["Mic", "Other"],
    )

    snapshot = service.run()

    assert snapshot.healthy is True
    assert all(check.healthy for check in snapshot.checks)
    assert {check.name for check in snapshot.checks} >= {
        "transcription_backend",
        "faster_whisper",
        "vad_model",
        "whisper_gpu",
        "cuda_ctranslate2",
        "last_realtime_factor",
    }


def test_diagnostics_service_flags_missing_device(tmp_path):
    config = make_config(tmp_path)
    config.whisper_exe.write_text("stub", encoding="utf-8")
    config.model_file.write_text("stub", encoding="utf-8")

    service = DiagnosticsService(
        config,
        device_probe=lambda _config: ["USB Mic"],
    )

    snapshot = service.run()
    microphone = next(check for check in snapshot.checks if check.name == "microphone")

    assert snapshot.healthy is False
    assert microphone.healthy is False
    assert "Mic" in microphone.message
