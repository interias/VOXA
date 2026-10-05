from __future__ import annotations

import os
import shutil
from dataclasses import dataclass
from pathlib import Path


DEFAULT_WHISPER_PROMPT = (
    "VOXA Transcription Open Source Repositories GitHub Qualität Geschwindigkeit "
    "faster-whisper CTranslate2 FastAPI VS Code"
)
VALID_TRANSCRIPTION_BACKENDS = {"whisper_cpp_cli", "faster_whisper"}
VALID_TRANSCRIPTION_PROFILES = {"fast", "balanced", "quality"}
VALID_TRANSCRIPTION_RUNTIME_MODES = {"cli", "warm_process", "server"}
VALID_AUDIO_CAPTURE_MODES = {"microphone", "meeting"}
VALID_FASTER_WHISPER_DEVICES = {"auto", "cuda", "cpu"}
VALID_FASTER_WHISPER_COMPUTE_TYPES = {
    "auto",
    "default",
    "float32",
    "float16",
    "int8",
    "int8_float16",
    "int8_float32",
}
DEFAULT_FASTER_WHISPER_MODEL = "large-v3-turbo"
DEFAULT_MEDIA_BATCH_SIZE = 8
DEFAULT_MEDIA_CHUNK_SECONDS = 45.0
DEFAULT_MEDIA_CHUNK_OVERLAP_SECONDS = 1.0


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
    audio_capture_mode: str = "microphone"
    system_audio_device: str = "default"
    microphone_gain: float = 1.0
    system_audio_gain: float = 0.7
    server_mode: bool = False
    transcription_backend: str = "faster_whisper"
    transcription_profile: str = "balanced"
    whisper_threads: int = 4
    whisper_prompt: str = DEFAULT_WHISPER_PROMPT
    whisper_vad_model_file: Path | None = None
    media_vad_enabled: bool = True
    media_chunk_seconds: float = DEFAULT_MEDIA_CHUNK_SECONDS
    media_chunk_overlap_seconds: float = 0.0
    faster_whisper_model: str = DEFAULT_FASTER_WHISPER_MODEL
    faster_whisper_device: str = "auto"
    faster_whisper_compute_type: str = "auto"
    media_batch_size: int = DEFAULT_MEDIA_BATCH_SIZE
    preload_transcription_model: bool = False
    transcription_runtime_mode: str = "cli"

    def validate(self) -> None:
        if not str(self.work_dir).strip():
            raise ValueError("Der Arbeitsordner darf nicht leer sein.")
        if not self.audio_device.strip():
            raise ValueError("Kein Audio-Geraet konfiguriert.")
        if not self.server_mode and self.audio_device.strip() == "server":
            raise ValueError(
                "Reserviertes Audio-Geraet 'server' nur mit VOXA_SERVER_MODE=1 nutzen."
            )
        if not self.language.strip():
            raise ValueError("Die Transkriptionssprache darf nicht leer sein.")
        if self.transcription_backend == "whisper_cpp_cli":
            if not str(self.whisper_exe).strip():
                raise ValueError("Whisper CLI darf nicht leer sein.")
            if not str(self.model_file).strip():
                raise ValueError("Whisper-Modell darf nicht leer sein.")
        if not str(self.ffmpeg_exe).strip():
            raise ValueError("ffmpeg darf nicht leer sein.")
        if self.audio_capture_mode not in VALID_AUDIO_CAPTURE_MODES:
            raise ValueError("Audio-Capture-Modus muss microphone oder meeting sein.")
        if not self.system_audio_device.strip():
            raise ValueError("System-Audio-Geraet darf nicht leer sein.")
        if self.microphone_gain < 0 or self.system_audio_gain < 0:
            raise ValueError("Audio-Verstaerkungen duerfen nicht negativ sein.")
        if self.microphone_gain == 0 and self.system_audio_gain == 0:
            raise ValueError("Mindestens eine Audioquelle muss hoerbar sein.")
        if self.transcription_backend not in VALID_TRANSCRIPTION_BACKENDS:
            raise ValueError(
                "Transcription-Backend muss whisper_cpp_cli oder faster_whisper sein."
            )
        if self.transcription_profile not in VALID_TRANSCRIPTION_PROFILES:
            raise ValueError(
                "Transcription-Profil muss fast, balanced oder quality sein."
            )
        if self.whisper_threads < 1:
            raise ValueError("Whisper-Threads muss mindestens 1 sein.")
        if self.media_chunk_seconds <= 0:
            raise ValueError("Media-Chunk-Laenge muss groesser als 0 sein.")
        if self.media_chunk_overlap_seconds < 0:
            raise ValueError("Media-Chunk-Overlap darf nicht negativ sein.")
        if self.media_chunk_overlap_seconds >= self.media_chunk_seconds:
            raise ValueError("Media-Chunk-Overlap muss kleiner als die Chunk-Laenge sein.")
        if not self.faster_whisper_model.strip():
            raise ValueError("Faster-Whisper-Modell darf nicht leer sein.")
        if self.faster_whisper_device not in VALID_FASTER_WHISPER_DEVICES:
            raise ValueError("Faster-Whisper-Device muss auto, cuda oder cpu sein.")
        if self.faster_whisper_compute_type not in VALID_FASTER_WHISPER_COMPUTE_TYPES:
            raise ValueError("Faster-Whisper-Compute-Type ist nicht unterstuetzt.")
        if self.media_batch_size < 1:
            raise ValueError("Media-Batch-Size muss mindestens 1 sein.")
        if self.transcription_runtime_mode not in VALID_TRANSCRIPTION_RUNTIME_MODES:
            raise ValueError(
                "Transcription-Runtime-Mode muss cli, warm_process oder server sein."
            )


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


def default_whisper_threads() -> int:
    return max(1, min(10, os.cpu_count() or 4))


def parse_bool(value: str | None, *, default: bool) -> bool:
    if value is None:
        return default
    normalized = value.strip().lower()
    if normalized in {"1", "true", "yes", "on", "y"}:
        return True
    if normalized in {"0", "false", "no", "off", "n"}:
        return False
    return default


def parse_int(value: str | None, *, default: int) -> int:
    if value is None:
        return default
    try:
        return int(value)
    except ValueError:
        return default


def parse_float(value: str | None, *, default: float) -> float:
    if value is None:
        return default
    try:
        return float(value)
    except ValueError:
        return default


def optional_path(value: str | None) -> Path | None:
    if value is None or not value.strip():
        return None
    return Path(value)


def build_config(audio_device: str | None = None) -> DictationConfig:
    settings = get_settings()
    server_mode = parse_bool(settings.get("VOXA_SERVER_MODE"), default=False)
    work_dir = Path(settings.get("DICTATE_WORKDIR", str(get_default_work_dir())))
    whisper_threads = parse_int(
        settings.get("DICTATE_WHISPER_THREADS"),
        default=default_whisper_threads(),
    )
    config = DictationConfig(
        work_dir=work_dir,
        raw_recording_file=work_dir / "recording.raw",
        recording_file=work_dir / "recording.wav",
        pid_file=work_dir / "ffmpeg.pid",
        transcript_file=work_dir / "transcript.txt",
        whisper_exe=Path(
            settings.get(
                "DICTATE_WHISPER_EXE",
                "whisper-cli.exe",
            )
        ),
        model_file=Path(
            settings.get(
                "DICTATE_MODEL_FILE",
                "ggml-base.bin",
            )
        ),
        audio_device=audio_device
        or settings.get("DICTATE_AUDIO_DEVICE")
        or ("server" if server_mode else "default"),
        language=settings.get("DICTATE_LANGUAGE", "de"),
        ffmpeg_exe=resolve_ffmpeg_executable(settings.get("DICTATE_FFMPEG")),
        audio_capture_mode=settings.get("DICTATE_AUDIO_CAPTURE_MODE", "microphone"),
        system_audio_device=settings.get("DICTATE_SYSTEM_AUDIO_DEVICE", "default"),
        microphone_gain=parse_float(
            settings.get("DICTATE_MICROPHONE_GAIN"),
            default=1.0,
        ),
        system_audio_gain=parse_float(
            settings.get("DICTATE_SYSTEM_AUDIO_GAIN"),
            default=0.7,
        ),
        transcription_backend=settings.get(
            "DICTATE_TRANSCRIPTION_BACKEND", "faster_whisper"
        ),
        transcription_profile=settings.get("DICTATE_TRANSCRIPTION_PROFILE", "balanced"),
        whisper_threads=max(1, whisper_threads),
        whisper_prompt=settings.get("DICTATE_WHISPER_PROMPT", DEFAULT_WHISPER_PROMPT),
        whisper_vad_model_file=optional_path(settings.get("DICTATE_WHISPER_VAD_MODEL_FILE")),
        media_vad_enabled=parse_bool(
            settings.get("DICTATE_MEDIA_VAD_ENABLED"),
            default=True,
        ),
        media_chunk_seconds=parse_float(
            settings.get("DICTATE_MEDIA_CHUNK_SECONDS"),
            default=DEFAULT_MEDIA_CHUNK_SECONDS,
        ),
        media_chunk_overlap_seconds=parse_float(
            settings.get("DICTATE_MEDIA_CHUNK_OVERLAP_SECONDS"),
            default=DEFAULT_MEDIA_CHUNK_OVERLAP_SECONDS,
        ),
        faster_whisper_model=settings.get(
            "DICTATE_FASTER_WHISPER_MODEL",
            DEFAULT_FASTER_WHISPER_MODEL,
        ),
        faster_whisper_device=settings.get("DICTATE_FASTER_WHISPER_DEVICE", "auto"),
        faster_whisper_compute_type=settings.get(
            "DICTATE_FASTER_WHISPER_COMPUTE_TYPE",
            "auto",
        ),
        media_batch_size=max(
            1,
            parse_int(
                settings.get("DICTATE_MEDIA_BATCH_SIZE"),
                default=DEFAULT_MEDIA_BATCH_SIZE,
            ),
        ),
        preload_transcription_model=parse_bool(
            settings.get("DICTATE_PRELOAD_TRANSCRIPTION_MODEL"),
            default=False,
        ),
        transcription_runtime_mode=settings.get(
            "DICTATE_TRANSCRIPTION_RUNTIME_MODE",
            "cli",
        ),
        server_mode=server_mode,
    )
    config.validate()
    return config


def ensure_environment(config: DictationConfig) -> None:
    config.work_dir.mkdir(parents=True, exist_ok=True)


def require_file(path: Path, label: str) -> None:
    if not path.exists():
        raise RuntimeError(f"{label} wurde nicht gefunden: {path}")
