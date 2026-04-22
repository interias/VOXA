from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from app.core import DictationConfig, build_config
from app.db import ConfigRepository


@dataclass(frozen=True, slots=True)
class ConfigView:
    work_dir: str
    audio_device: str
    language: str
    ffmpeg_exe: str
    whisper_exe: str
    model_file: str
    overrides: dict[str, str]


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
            if value is not None and key in {"audio_device", "language", "ffmpeg_exe", "whisper_exe", "model_file", "work_dir"}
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
            "language": config.language,
            "ffmpeg_exe": config.ffmpeg_exe,
            "whisper_exe": str(config.whisper_exe),
            "model_file": str(config.model_file),
        }
        for key, value in overrides.items():
            if key in merged:
                merged[key] = value
        return ConfigView(
            work_dir=merged["work_dir"],
            audio_device=merged["audio_device"],
            language=merged["language"],
            ffmpeg_exe=merged["ffmpeg_exe"],
            whisper_exe=merged["whisper_exe"],
            model_file=merged["model_file"],
            overrides=overrides,
        )
