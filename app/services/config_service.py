from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from app.core import DictationConfig, build_config
from app.db import ConfigRepository


@dataclass(frozen=True, slots=True)
class ConfigView:
    work_dir: str
    audio_device: str
    audio_capture_mode: str
    system_audio_device: str
    microphone_gain: float
    system_audio_gain: float
    language: str
    ffmpeg_exe: str
    whisper_exe: str
    model_file: str
    transcription_backend: str
    transcription_profile: str
    whisper_threads: int
    whisper_prompt: str
    whisper_vad_model_file: str | None
    media_vad_enabled: bool
    media_chunk_seconds: float
    media_chunk_overlap_seconds: float
    faster_whisper_model: str
    faster_whisper_device: str
    faster_whisper_compute_type: str
    media_batch_size: int
    preload_transcription_model: bool
    transcription_runtime_mode: str
    overrides: dict[str, str]


CONFIG_KEYS = {
    "audio_device",
    "audio_capture_mode",
    "system_audio_device",
    "microphone_gain",
    "system_audio_gain",
    "language",
    "ffmpeg_exe",
    "whisper_exe",
    "model_file",
    "work_dir",
    "transcription_backend",
    "transcription_profile",
    "whisper_threads",
    "whisper_prompt",
    "whisper_vad_model_file",
    "media_vad_enabled",
    "media_chunk_seconds",
    "media_chunk_overlap_seconds",
    "faster_whisper_model",
    "faster_whisper_device",
    "faster_whisper_compute_type",
    "media_batch_size",
    "preload_transcription_model",
    "transcription_runtime_mode",
}


class ConfigService:
    def __init__(self, repository: ConfigRepository) -> None:
        self._repository = repository

    def get(self) -> ConfigView:
        config = build_config()
        overrides = self._repository.list()
        return self._to_view(config, overrides)

    def update(self, values: dict[str, Any]) -> ConfigView:
        filtered = {
            key: str(value)
            for key, value in values.items()
            if value is not None and key in CONFIG_KEYS
        }
        from datetime import datetime, timezone

        timestamp = datetime.now(timezone.utc).isoformat()
        for key, value in filtered.items():
            self._repository.set(key, value, timestamp)
        return self.get()

    def _to_view(self, config: DictationConfig, overrides: dict[str, str]) -> ConfigView:
        merged = {
            "work_dir": str(config.work_dir),
            "audio_device": config.audio_device,
            "audio_capture_mode": config.audio_capture_mode,
            "system_audio_device": config.system_audio_device,
            "microphone_gain": str(config.microphone_gain),
            "system_audio_gain": str(config.system_audio_gain),
            "language": config.language,
            "ffmpeg_exe": config.ffmpeg_exe,
            "whisper_exe": str(config.whisper_exe),
            "model_file": str(config.model_file),
            "transcription_backend": config.transcription_backend,
            "transcription_profile": config.transcription_profile,
            "whisper_threads": str(config.whisper_threads),
            "whisper_prompt": config.whisper_prompt,
            "whisper_vad_model_file": (
                str(config.whisper_vad_model_file)
                if config.whisper_vad_model_file is not None
                else ""
            ),
            "media_vad_enabled": "1" if config.media_vad_enabled else "0",
            "media_chunk_seconds": str(config.media_chunk_seconds),
            "media_chunk_overlap_seconds": str(config.media_chunk_overlap_seconds),
            "faster_whisper_model": config.faster_whisper_model,
            "faster_whisper_device": config.faster_whisper_device,
            "faster_whisper_compute_type": config.faster_whisper_compute_type,
            "media_batch_size": str(config.media_batch_size),
            "preload_transcription_model": (
                "1" if config.preload_transcription_model else "0"
            ),
            "transcription_runtime_mode": config.transcription_runtime_mode,
        }
        for key, value in overrides.items():
            if key in merged:
                merged[key] = value
        return ConfigView(
            work_dir=merged["work_dir"],
            audio_device=merged["audio_device"],
            audio_capture_mode=merged["audio_capture_mode"],
            system_audio_device=merged["system_audio_device"],
            microphone_gain=_to_float(
                merged["microphone_gain"], config.microphone_gain
            ),
            system_audio_gain=_to_float(
                merged["system_audio_gain"], config.system_audio_gain
            ),
            language=merged["language"],
            ffmpeg_exe=merged["ffmpeg_exe"],
            whisper_exe=merged["whisper_exe"],
            model_file=merged["model_file"],
            transcription_backend=merged["transcription_backend"],
            transcription_profile=merged["transcription_profile"],
            whisper_threads=_to_int(merged["whisper_threads"], config.whisper_threads),
            whisper_prompt=merged["whisper_prompt"],
            whisper_vad_model_file=merged["whisper_vad_model_file"] or None,
            media_vad_enabled=_to_bool(
                merged["media_vad_enabled"], config.media_vad_enabled
            ),
            media_chunk_seconds=_to_float(
                merged["media_chunk_seconds"], config.media_chunk_seconds
            ),
            media_chunk_overlap_seconds=_to_float(
                merged["media_chunk_overlap_seconds"],
                config.media_chunk_overlap_seconds,
            ),
            faster_whisper_model=merged["faster_whisper_model"],
            faster_whisper_device=merged["faster_whisper_device"],
            faster_whisper_compute_type=merged["faster_whisper_compute_type"],
            media_batch_size=_to_int(
                merged["media_batch_size"], config.media_batch_size
            ),
            preload_transcription_model=_to_bool(
                merged["preload_transcription_model"],
                config.preload_transcription_model,
            ),
            transcription_runtime_mode=merged["transcription_runtime_mode"],
            overrides=overrides,
        )


def _to_bool(value: str, default: bool) -> bool:
    normalized = value.strip().lower()
    if normalized in {"1", "true", "yes", "on", "y"}:
        return True
    if normalized in {"0", "false", "no", "off", "n"}:
        return False
    return default


def _to_int(value: str, default: int) -> int:
    try:
        return int(value)
    except ValueError:
        return default


def _to_float(value: str, default: float) -> float:
    try:
        return float(value)
    except ValueError:
        return default
