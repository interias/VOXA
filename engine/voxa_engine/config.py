from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

DEFAULT_SPEACHES_URL = "http://speaches:8000"
DEFAULT_MODEL = "deepdml/faster-whisper-large-v3-turbo-ct2"


@dataclass(frozen=True, slots=True)
class EngineConfig:
    speaches_url: str = DEFAULT_SPEACHES_URL
    model: str = DEFAULT_MODEL
    language: str = "de"
    vocabulary: tuple[str, ...] = ()
    speaches_device: str = "cpu"
    speaches_timeout_seconds: float = 120.0
    database_path: Path = Path("voxa-engine.sqlite3")
    work_dir: Path | None = None
    ffmpeg: str = "ffmpeg"
    ffprobe: str = "ffprobe"
    # Days the audio of a finished Besprechung is kept after its Transkript; 0 = delete at once.
    audio_aufbewahrung_tage: int = 7
    # Host names besides 127.0.0.1/localhost under which the engine answers.
    allowed_hosts: tuple[str, ...] = ()

    @property
    def audio_dir(self) -> Path:
        """Where Besprechung audio lives, until its Transkript is done and the retention is over."""
        if self.work_dir is not None:
            return self.work_dir
        return Path(self.database_path).parent / "audio"

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> EngineConfig:
        env = os.environ if env is None else env
        vocabulary = tuple(
            term.strip()
            for term in env.get("VOXA_VOCABULARY", "").split(",")
            if term.strip()
        )
        allowed_hosts = tuple(
            host.strip().lower()
            for host in env.get("VOXA_ALLOWED_HOSTS", "").split(",")
            if host.strip()
        )
        return cls(
            speaches_url=env.get("VOXA_SPEACHES_URL", DEFAULT_SPEACHES_URL).rstrip("/"),
            model=env.get("VOXA_STT_MODEL", DEFAULT_MODEL),
            language=env.get("VOXA_LANGUAGE", "de"),
            vocabulary=vocabulary,
            speaches_device=env.get("VOXA_SPEACHES_DEVICE", "cpu"),
            speaches_timeout_seconds=float(env.get("VOXA_SPEACHES_TIMEOUT", "120")),
            database_path=Path(env.get("VOXA_DATABASE_PATH", "voxa-engine.sqlite3")),
            work_dir=Path(env["VOXA_WORK_DIR"]) if env.get("VOXA_WORK_DIR") else None,
            ffmpeg=env.get("VOXA_FFMPEG") or "ffmpeg",
            ffprobe=env.get("VOXA_FFPROBE") or "ffprobe",
            audio_aufbewahrung_tage=int(env.get("VOXA_AUDIO_AUFBEWAHRUNG_TAGE", "7")),
            allowed_hosts=allowed_hosts,
        )
