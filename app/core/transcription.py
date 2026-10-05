from __future__ import annotations

import subprocess
import time
import wave
from collections.abc import Callable
from dataclasses import dataclass
import os
from pathlib import Path
from threading import RLock
from typing import Protocol

from .audio import wait_for_recording
from .config import DictationConfig, ensure_environment, require_file


CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


@dataclass(frozen=True, slots=True)
class TranscriptionStats:
    backend: str
    model: str
    device: str | None
    compute_type: str | None
    source_path: str
    elapsed_ms: int
    audio_duration_seconds: float | None
    realtime_factor: float | None
    used_gpu: bool | None
    batch_size: int | None = None
    model_load_ms: int | None = None
    model_warm: bool = False


class TranscriptionBackend(Protocol):
    def transcribe(
        self,
        config: DictationConfig,
        *,
        source_path: Path,
        output_path: Path,
        is_media: bool = False,
        initial_prompt: str | None = None,
    ) -> str:
        ...


_last_transcription_stats: TranscriptionStats | None = None
_faster_whisper_model_cache: dict[tuple[str, str, str], object] = {}
_faster_whisper_model_lock = RLock()
_cuda_dll_directories_prepared = False
_cuda_dll_directory_handles: list[object] = []


def clean_whisper_output(output_lines: list[str]) -> str:
    import re

    cleaned: list[str] = []
    for raw_line in output_lines:
        line = raw_line.strip()
        if not line:
            continue
        if re.match(
            r"^(whisper_|main:|system_info:|ffmpeg version|guessed Channel Layout|error:)",
            line,
        ):
            continue
        line = re.sub(r"^\[[^\]]+\]\s*", "", line).strip()
        if line:
            cleaned.append(line)
    return re.sub(r"\s+", " ", " ".join(cleaned)).strip()


def get_last_transcription_stats() -> TranscriptionStats | None:
    return _last_transcription_stats


def faster_whisper_available() -> bool:
    try:
        import faster_whisper  # noqa: F401
    except Exception:
        return False
    return True


def _nvidia_package_base_dirs(nvidia_package: object) -> list[Path]:
    base_dirs: list[Path] = []
    package_file = getattr(nvidia_package, "__file__", None)
    if package_file:
        base_dirs.append(Path(package_file).resolve().parent)

    package_spec = getattr(nvidia_package, "__spec__", None)
    search_locations = getattr(package_spec, "submodule_search_locations", None)
    if search_locations:
        for location in search_locations:
            if location:
                base_dirs.append(Path(location).resolve())

    unique_dirs: list[Path] = []
    seen: set[Path] = set()
    for path in base_dirs:
        if path not in seen:
            seen.add(path)
            unique_dirs.append(path)
    return unique_dirs


def prepare_cuda_dll_directories() -> None:
    """Expose NVIDIA pip-package DLLs to CTranslate2 on Windows."""
    global _cuda_dll_directories_prepared
    if _cuda_dll_directories_prepared or os.name != "nt":
        return
    _cuda_dll_directories_prepared = True

    try:
        import ctypes
        import nvidia
    except Exception:
        return

    dll_dirs: list[Path] = []
    for base_dir in _nvidia_package_base_dirs(nvidia):
        dll_dirs.extend(
            [
                base_dir / "cuda_runtime" / "bin",
                base_dir / "cublas" / "bin",
                base_dir / "cudnn" / "bin",
                base_dir / "cuda_nvrtc" / "bin",
            ]
        )
    existing_dirs = [path for path in dll_dirs if path.exists()]
    if not existing_dirs:
        return

    # Delay-loaded CUDA DLLs in CTranslate2 need the Win32 default search path
    # to include directories registered with AddDllDirectory.
    try:
        ctypes.windll.kernel32.SetDefaultDllDirectories(0x00001000 | 0x00000400)
    except Exception:
        pass

    for path in existing_dirs:
        try:
            _cuda_dll_directory_handles.append(os.add_dll_directory(str(path)))
        except Exception:
            try:
                handle = ctypes.windll.kernel32.AddDllDirectory(str(path))
            except Exception:
                handle = None
            if handle:
                _cuda_dll_directory_handles.append(handle)

    os.environ["PATH"] = os.pathsep.join(
        [str(path) for path in existing_dirs] + [os.environ.get("PATH", "")]
    )


def resolve_faster_whisper_device(config: DictationConfig) -> str:
    if config.faster_whisper_device != "auto":
        return config.faster_whisper_device
    return "cuda" if _cuda_available() else "cpu"


def resolve_faster_whisper_compute_type(
    config: DictationConfig, *, device: str
) -> str:
    if config.faster_whisper_compute_type != "auto":
        return config.faster_whisper_compute_type
    return "int8_float16" if device == "cuda" else "int8"


def faster_whisper_model_is_warm(config: DictationConfig) -> bool:
    device = resolve_faster_whisper_device(config)
    compute_type = resolve_faster_whisper_compute_type(config, device=device)
    return (config.faster_whisper_model, device, compute_type) in _faster_whisper_model_cache


def infer_audio_duration_seconds(source_path: Path) -> float | None:
    try:
        with wave.open(str(source_path), "rb") as wav_file:
            frame_count = wav_file.getnframes()
            frame_rate = wav_file.getframerate()
            if frame_rate <= 0:
                return None
            return frame_count / float(frame_rate)
    except (wave.Error, OSError, EOFError):
        return None


def effective_media_vad_enabled(config: DictationConfig) -> bool:
    vad_model = config.whisper_vad_model_file
    return bool(
        config.media_vad_enabled
        and vad_model is not None
        and str(vad_model).strip()
        and vad_model.exists()
    )


def _merged_prompt(config: DictationConfig, initial_prompt: str | None) -> str:
    parts = [
        part.strip()
        for part in (config.whisper_prompt, initial_prompt)
        if part is not None and part.strip()
    ]
    return " ".join(parts).strip()


def build_whisper_cpp_command(
    config: DictationConfig,
    source_path: Path,
    *,
    is_media: bool = False,
    initial_prompt: str | None = None,
) -> list[str]:
    command = [
        str(config.whisper_exe),
        "-m",
        str(config.model_file),
        "-l",
        config.language,
        "-nt",
        "-t",
        str(config.whisper_threads),
        "-np",
    ]

    prompt = _merged_prompt(config, initial_prompt)
    if prompt:
        command.extend(["--prompt", prompt])

    if config.transcription_profile == "fast":
        command.extend(["-bs", "1", "-bo", "1"])

    if is_media and effective_media_vad_enabled(config):
        assert config.whisper_vad_model_file is not None
        command.extend(["--vad", "-vm", str(config.whisper_vad_model_file)])

    command.extend(["-f", str(source_path)])
    return command


def _combined_output(result: subprocess.CompletedProcess[str]) -> str:
    return "\n".join(part for part in (result.stdout, result.stderr) if part.strip())


def _parse_gpu_usage(output: str) -> bool | None:
    normalized = output.lower()
    if "no gpu found" in normalized or "device 0: cpu" in normalized:
        return False
    if "use gpu" in normalized and "= 1" in normalized:
        return True
    return None


def _record_stats(
    *,
    backend: str,
    model: str,
    device: str | None,
    compute_type: str | None,
    source_path: Path,
    started_at: float,
    used_gpu: bool | None,
    batch_size: int | None = None,
    model_load_ms: int | None = None,
    model_warm: bool = False,
) -> None:
    global _last_transcription_stats
    elapsed_seconds = max(0.0, time.perf_counter() - started_at)
    audio_duration = infer_audio_duration_seconds(source_path)
    realtime_factor = (
        round(elapsed_seconds / audio_duration, 4)
        if audio_duration is not None and audio_duration > 0
        else None
    )
    _last_transcription_stats = TranscriptionStats(
        backend=backend,
        model=model,
        device=device,
        compute_type=compute_type,
        source_path=str(source_path),
        elapsed_ms=int(elapsed_seconds * 1000),
        audio_duration_seconds=audio_duration,
        realtime_factor=realtime_factor,
        used_gpu=used_gpu,
        batch_size=batch_size,
        model_load_ms=model_load_ms,
        model_warm=model_warm,
    )


class WhisperCppCliBackend:
    def transcribe(
        self,
        config: DictationConfig,
        *,
        source_path: Path,
        output_path: Path,
        is_media: bool = False,
        initial_prompt: str | None = None,
    ) -> str:
        require_file(config.whisper_exe, "Whisper CLI")
        require_file(config.model_file, "Whisper-Modell")
        command = build_whisper_cpp_command(
            config,
            source_path,
            is_media=is_media,
            initial_prompt=initial_prompt,
        )
        started_at = time.perf_counter()

        try:
            result = subprocess.run(
                command,
                text=True,
                capture_output=True,
                check=False,
                creationflags=CREATE_NO_WINDOW,
            )
        except FileNotFoundError as exc:
            raise RuntimeError(
                f"Whisper CLI wurde nicht gefunden: {config.whisper_exe}"
            ) from exc

        combined_output = _combined_output(result)
        _record_stats(
            backend="whisper_cpp_cli",
            model=str(config.model_file),
            device=None,
            compute_type=None,
            source_path=source_path,
            started_at=started_at,
            used_gpu=_parse_gpu_usage(combined_output),
        )
        if result.returncode != 0:
            raise RuntimeError(f"Whisper fehlgeschlagen: {combined_output.strip()}")

        text = clean_whisper_output(combined_output.splitlines())
        output_path.write_text(text, encoding="utf-8")
        return text


class FasterWhisperBackend:
    def __init__(self, *, model_factory=None, batched_pipeline_factory=None) -> None:
        self._model_factory = model_factory
        self._batched_pipeline_factory = batched_pipeline_factory

    def transcribe(
        self,
        config: DictationConfig,
        *,
        source_path: Path,
        output_path: Path,
        is_media: bool = False,
        initial_prompt: str | None = None,
    ) -> str:
        model_factory, batched_pipeline_factory = self._load_factories()
        model_reference = config.faster_whisper_model
        if Path(model_reference).suffix.lower() == ".bin":
            raise RuntimeError(
                "faster_whisper benoetigt ein CTranslate2-Modellverzeichnis "
                "oder einen Modellnamen, keine whisper.cpp ggml-*.bin Datei."
            )

        device = resolve_faster_whisper_device(config)
        compute_type = resolve_faster_whisper_compute_type(config, device=device)
        started_at = time.perf_counter()
        model, model_load_ms, model_warm = self._load_model(
            model_factory,
            model_reference,
            device=device,
            compute_type=compute_type,
        )
        if is_media:
            pipeline = batched_pipeline_factory(model=model)
            segments, _info = pipeline.transcribe(
                str(source_path),
                batch_size=config.media_batch_size,
                beam_size=5,
                language=config.language,
                initial_prompt=_merged_prompt(config, initial_prompt) or None,
                vad_filter=config.media_vad_enabled,
            )
        else:
            segments, _info = model.transcribe(
                str(source_path),
                beam_size=5,
                language=config.language,
                initial_prompt=_merged_prompt(config, initial_prompt) or None,
                vad_filter=False,
                condition_on_previous_text=True,
            )
        text = " ".join(
            segment.text.strip() for segment in segments if segment.text.strip()
        ).strip()
        output_path.write_text(text, encoding="utf-8")
        _record_stats(
            backend="faster_whisper",
            model=model_reference,
            device=device,
            compute_type=compute_type,
            source_path=source_path,
            started_at=started_at,
            used_gpu=device == "cuda",
            batch_size=config.media_batch_size if is_media else None,
            model_load_ms=model_load_ms,
            model_warm=model_warm,
        )
        return text

    def preload(self, config: DictationConfig) -> None:
        model_factory, _batched_pipeline_factory = self._load_factories()
        device = resolve_faster_whisper_device(config)
        compute_type = resolve_faster_whisper_compute_type(config, device=device)
        self._load_model(
            model_factory,
            config.faster_whisper_model,
            device=device,
            compute_type=compute_type,
        )

    def _load_factories(self):
        if self._model_factory is not None and self._batched_pipeline_factory is not None:
            return self._model_factory, self._batched_pipeline_factory

        prepare_cuda_dll_directories()
        try:
            from faster_whisper import BatchedInferencePipeline, WhisperModel
        except ImportError as exc:
            raise RuntimeError(
                "faster-whisper ist nicht installiert. "
                "Installiere es lokal oder nutze DICTATE_TRANSCRIPTION_BACKEND=whisper_cpp_cli."
            ) from exc

        return WhisperModel, BatchedInferencePipeline

    def _load_model(
        self,
        model_factory,
        model_reference: str,
        *,
        device: str,
        compute_type: str,
    ):
        cache_key = (model_reference, device, compute_type)
        with _faster_whisper_model_lock:
            model = _faster_whisper_model_cache.get(cache_key)
            if model is None:
                started_at = time.perf_counter()
                model = model_factory(
                    model_reference,
                    device=device,
                    compute_type=compute_type,
                )
                _faster_whisper_model_cache[cache_key] = model
                return model, int((time.perf_counter() - started_at) * 1000), False
            return model, 0, True


def _cuda_available() -> bool:
    try:
        result = subprocess.run(
            ["nvidia-smi", "--query-gpu=name", "--format=csv,noheader"],
            text=True,
            capture_output=True,
            check=False,
            creationflags=CREATE_NO_WINDOW,
        )
    except FileNotFoundError:
        return False
    return result.returncode == 0 and bool(result.stdout.strip())


def create_transcription_backend(
    config: DictationConfig, *, is_media: bool = False
) -> TranscriptionBackend:
    if is_media and config.transcription_backend == "whisper_cpp_cli":
        if faster_whisper_available() and config.transcription_runtime_mode in {
            "warm_process",
            "server",
        }:
            return FasterWhisperBackend()
    if config.transcription_backend == "faster_whisper":
        return FasterWhisperBackend()
    return WhisperCppCliBackend()


class TranscriptionRuntime:
    def preload(self, config: DictationConfig) -> None:
        if config.transcription_runtime_mode != "warm_process":
            return
        if (
            config.transcription_backend != "faster_whisper"
            and not faster_whisper_available()
        ):
            return
        FasterWhisperBackend().preload(config)


_runtime = TranscriptionRuntime()


def preload_transcription_runtime(config: DictationConfig) -> None:
    _runtime.preload(config)


def transcribe_recording(
    config: DictationConfig,
    *,
    update_clipboard: bool = True,
    clipboard_setter: Callable[[str], None] | None = None,
    audio_path: Path | None = None,
    transcript_output_path: Path | None = None,
    is_media: bool = False,
    initial_prompt: str | None = None,
    backend: TranscriptionBackend | None = None,
) -> str:
    ensure_environment(config)
    source_path = audio_path or config.recording_file
    output_path = transcript_output_path or config.transcript_file
    if audio_path is None:
        wait_for_recording(config)

    transcriber = backend or create_transcription_backend(config, is_media=is_media)
    text = transcriber.transcribe(
        config,
        source_path=source_path,
        output_path=output_path,
        is_media=is_media,
        initial_prompt=initial_prompt,
    )

    if update_clipboard and clipboard_setter is not None:
        clipboard_setter(text)

    return text
