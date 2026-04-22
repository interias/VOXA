from __future__ import annotations

import os
import shutil
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True, slots=True)
class DictationConfig:
    work_dir: Path
    raw_recording_file: Path
    recording_file: Path
    pid_file: Path
    transcript_file: Path
    whisper_exe: Path
    model_file: Path
    audio_device: str
    language: str
    ffmpeg_exe: str

    def validate(self) -> None:
        if not str(self.work_dir).strip():
            raise ValueError("Der Arbeitsordner darf nicht leer sein.")
        if not self.audio_device.strip():
            raise ValueError("Kein Audio-Geraet konfiguriert.")
        if not self.language.strip():
            raise ValueError("Die Transkriptionssprache darf nicht leer sein.")
        if not str(self.whisper_exe).strip():
            raise ValueError("Whisper CLI darf nicht leer sein.")
        if not str(self.model_file).strip():
            raise ValueError("Whisper-Modell darf nicht leer sein.")
        if not str(self.ffmpeg_exe).strip():
            raise ValueError("ffmpeg darf nicht leer sein.")


def get_default_work_dir() -> Path:
    return Path(__file__).resolve().parents[2]


def load_dotenv(dotenv_path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    if not dotenv_path.exists():
        return values

    for raw_line in dotenv_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export ") :].strip()
        if "=" not in line:
            continue

        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip()

        if not key:
            continue

        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
            value = value[1:-1]

        values[key] = value

    return values


def get_settings() -> dict[str, str]:
    work_dir = get_default_work_dir()
    dotenv_values = load_dotenv(work_dir / ".env")
    settings = dict(dotenv_values)
    settings.update(os.environ)
    return settings


def _registry_path_entries() -> list[str]:
    if os.name != "nt":
        return []

    entries: list[str] = []
    try:
        import winreg
    except ImportError:
        return entries

    registry_locations = [
        (winreg.HKEY_CURRENT_USER, r"Environment", "Path"),
        (
            winreg.HKEY_LOCAL_MACHINE,
            r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment",
            "Path",
        ),
    ]

    for hive, subkey, value_name in registry_locations:
        try:
            with winreg.OpenKey(hive, subkey) as key:
                raw_value, _ = winreg.QueryValueEx(key, value_name)
        except OSError:
            continue

        if raw_value:
            entries.extend(part for part in raw_value.split(os.pathsep) if part)

    return entries


def _find_executable_in_directories(name: str, directories: list[str]) -> str | None:
    candidates = [name]
    if os.name == "nt" and not name.lower().endswith(".exe"):
        candidates.append(f"{name}.exe")

    for directory in directories:
        for candidate in candidates:
            path = Path(directory) / candidate
            if path.exists():
                return str(path)
    return None


def resolve_ffmpeg_executable(configured_value: str | None) -> str:
    if configured_value:
        return configured_value

    resolved = shutil.which("ffmpeg")
    if resolved:
        return resolved

    fallback = _find_executable_in_directories("ffmpeg", _registry_path_entries())
    if fallback:
        return fallback

    return "ffmpeg"


def build_config(audio_device: str | None = None) -> DictationConfig:
    settings = get_settings()
    work_dir = Path(settings.get("DICTATE_WORKDIR", str(get_default_work_dir())))
    config = DictationConfig(
        work_dir=work_dir,
        raw_recording_file=work_dir / "recording.raw",
        recording_file=work_dir / "recording.wav",
        pid_file=work_dir / "ffmpeg.pid",
        transcript_file=work_dir / "transcript.txt",
        whisper_exe=Path(
            settings.get(
                "DICTATE_WHISPER_EXE",
                r"C:\Users\sboerzel\git\whisper.cpp\build\bin\Release\whisper-cli.exe",
            )
        ),
        model_file=Path(
            settings.get(
                "DICTATE_MODEL_FILE",
                r"C:\Users\sboerzel\git\whisper.cpp\models\ggml-base.bin",
            )
        ),
        audio_device=audio_device
        or settings.get("DICTATE_AUDIO_DEVICE")
        or "Mikrofon (4- HD Pro Webcam C920)",
        language=settings.get("DICTATE_LANGUAGE", "de"),
        ffmpeg_exe=resolve_ffmpeg_executable(settings.get("DICTATE_FFMPEG")),
    )
    config.validate()
    return config


def ensure_environment(config: DictationConfig) -> None:
    config.work_dir.mkdir(parents=True, exist_ok=True)


def require_file(path: Path, label: str) -> None:
    if not path.exists():
        raise RuntimeError(f"{label} wurde nicht gefunden: {path}")

