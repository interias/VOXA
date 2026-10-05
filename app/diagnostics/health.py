from __future__ import annotations

import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from app.core import (
    DictationConfig,
    effective_media_vad_enabled,
    faster_whisper_available,
    faster_whisper_model_is_warm,
    get_last_transcription_stats,
    list_audio_devices,
    resolve_faster_whisper_compute_type,
    resolve_faster_whisper_device,
)


CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


@dataclass(frozen=True, slots=True)
class DiagnosticCheck:
    name: str
    healthy: bool
    message: str


@dataclass(frozen=True, slots=True)
class DiagnosticsSnapshot:
    checks: tuple[DiagnosticCheck, ...]

    @property
    def healthy(self) -> bool:
        return all(check.healthy for check in self.checks)


class DiagnosticsService:
    def __init__(
        self,
        config: DictationConfig,
        *,
        device_probe: Callable[[DictationConfig], list[str]] = list_audio_devices,
    ) -> None:
        self.config = config
        self._device_probe = device_probe

    def _check_binary(self, label: str, value: str) -> DiagnosticCheck:
        candidate = Path(value)
        if candidate.exists():
            return DiagnosticCheck(label, True, f"Gefunden: {candidate}")

        resolved = shutil.which(value)
        if resolved:
            return DiagnosticCheck(label, True, f"Gefunden: {resolved}")

        return DiagnosticCheck(label, False, f"Nicht gefunden: {value}")

    def _check_device(self) -> DiagnosticCheck:
        if not self.config.audio_device.strip():
            return DiagnosticCheck("microphone", False, "Kein Mikrofon konfiguriert")

        try:
            devices = self._device_probe(self.config)
        except Exception as exc:
            return DiagnosticCheck("microphone", False, f"Geräteprüfung fehlgeschlagen: {exc}")

        if self.config.audio_device in devices:
            return DiagnosticCheck("microphone", True, f"Gefunden: {self.config.audio_device}")

        if devices:
            return DiagnosticCheck(
                "microphone",
                False,
                f"Nicht gefunden: {self.config.audio_device} (verfügbar: {', '.join(devices)})",
            )

        return DiagnosticCheck(
            "microphone",
            False,
            f"Nicht gefunden: {self.config.audio_device} (keine Geräte gemeldet)",
        )

    def _check_microphone(self) -> DiagnosticCheck:
        if self.config.server_mode:
            return DiagnosticCheck(
                "microphone",
                True,
                "Server-Modus: keine lokale Mikrofon-Pflicht",
            )
        return self._check_device()

    def _check_audio_capture_mode(self) -> DiagnosticCheck:
        if self.config.audio_capture_mode == "microphone":
            return DiagnosticCheck(
                "audio_capture",
                True,
                "Nur Mikrofon (DirectShow)",
            )

        try:
            from app.core.meeting_recorder import validate_capture_devices

            microphone, loopback = validate_capture_devices(
                self.config.audio_device,
                self.config.system_audio_device,
            )
        except Exception as exc:
            return DiagnosticCheck(
                "audio_capture",
                False,
                f"Meeting-Aufnahme nicht bereit: {exc}",
            )
        return DiagnosticCheck(
            "audio_capture",
            True,
            f"Meeting: {microphone} + {loopback}",
        )

    def _check_transcription_backend(self) -> DiagnosticCheck:
        device = resolve_faster_whisper_device(self.config)
        compute_type = resolve_faster_whisper_compute_type(self.config, device=device)
        warm_state = (
            "warm"
            if faster_whisper_model_is_warm(self.config)
            else "nicht vorgeladen"
        )
        return DiagnosticCheck(
            "transcription_backend",
            True,
            (
                f"{self.config.transcription_backend} "
                f"({self.config.transcription_profile}, {self.config.whisper_threads} Threads, "
                f"Runtime {self.config.transcription_runtime_mode}, "
                f"Faster-Whisper {self.config.faster_whisper_model} "
                f"auf {device}/{compute_type}, {warm_state})"
            ),
        )

    def _check_faster_whisper(self) -> DiagnosticCheck:
        if faster_whisper_available():
            return DiagnosticCheck(
                "faster_whisper",
                True,
                (
                    f"Verfuegbar: {self.config.faster_whisper_model}, "
                    f"Batch {self.config.media_batch_size}, "
                    f"VAD {'aktiv' if self.config.media_vad_enabled else 'deaktiviert'}"
                ),
            )
        return DiagnosticCheck(
            "faster_whisper",
            self.config.transcription_backend != "faster_whisper",
            "Nicht installiert",
        )

    def _check_vad_model(self) -> DiagnosticCheck:
        if not self.config.media_vad_enabled:
            return DiagnosticCheck("vad_model", True, "Media-VAD deaktiviert")
        if self.config.whisper_vad_model_file is None:
            return DiagnosticCheck("vad_model", True, "Nicht konfiguriert")
        if effective_media_vad_enabled(self.config):
            return DiagnosticCheck(
                "vad_model",
                True,
                f"Gefunden: {self.config.whisper_vad_model_file}",
            )
        return DiagnosticCheck(
            "vad_model",
            False,
            f"Nicht gefunden: {self.config.whisper_vad_model_file}",
        )

    def _check_gpu(self) -> DiagnosticCheck:
        stats = get_last_transcription_stats()
        if stats is not None and stats.used_gpu is not None:
            message = "genutzt" if stats.used_gpu else "nicht genutzt"
            return DiagnosticCheck("whisper_gpu", True, f"Letzte Transkription: {message}")

        try:
            result = subprocess.run(
                ["nvidia-smi", "--query-gpu=name", "--format=csv,noheader"],
                text=True,
                capture_output=True,
                check=False,
                creationflags=CREATE_NO_WINDOW,
            )
        except FileNotFoundError:
            return DiagnosticCheck("whisper_gpu", True, "Keine GPU via nvidia-smi sichtbar")

        if result.returncode == 0 and result.stdout.strip():
            return DiagnosticCheck(
                "whisper_gpu",
                True,
                f"NVIDIA sichtbar: {result.stdout.strip().splitlines()[0]}",
            )
        return DiagnosticCheck("whisper_gpu", True, "Keine GPU via nvidia-smi sichtbar")

    def _check_cuda_runtime(self) -> DiagnosticCheck:
        try:
            import ctranslate2
        except ImportError:
            return DiagnosticCheck(
                "cuda_ctranslate2",
                self.config.transcription_backend != "faster_whisper",
                "CTranslate2 nicht installiert",
            )

        try:
            cuda_count = ctranslate2.get_cuda_device_count()
        except Exception as exc:
            return DiagnosticCheck(
                "cuda_ctranslate2",
                False,
                f"CTranslate2 CUDA-Pruefung fehlgeschlagen: {exc}",
            )

        if cuda_count > 0:
            return DiagnosticCheck(
                "cuda_ctranslate2",
                True,
                f"CUDA-Geraete fuer CTranslate2: {cuda_count}",
            )
        return DiagnosticCheck(
            "cuda_ctranslate2",
            self.config.faster_whisper_device != "cuda",
            "Keine CUDA-Geraete fuer CTranslate2 sichtbar",
        )

    def _check_realtime_factor(self) -> DiagnosticCheck:
        stats = get_last_transcription_stats()
        if stats is None:
            return DiagnosticCheck("last_realtime_factor", True, "Noch keine Messung")
        if stats.realtime_factor is None:
            return DiagnosticCheck(
                "last_realtime_factor",
                True,
                f"{stats.elapsed_ms} ms, Audiodauer unbekannt",
            )
        return DiagnosticCheck(
            "last_realtime_factor",
            True,
            (
                f"{stats.realtime_factor} ({stats.elapsed_ms} ms fuer "
                f"{stats.audio_duration_seconds:.2f} s Audio, "
                f"{stats.backend}, {stats.model}, "
                f"Load {stats.model_load_ms if stats.model_load_ms is not None else 0} ms, "
                f"{'warm' if stats.model_warm else 'cold'})"
            ),
        )

    def run(self) -> DiagnosticsSnapshot:
        checks: list[DiagnosticCheck] = [
            self._check_binary("ffmpeg", self.config.ffmpeg_exe),
        ]
        if self.config.transcription_backend == "whisper_cpp_cli":
            checks.append(self._check_binary("whisper_cli", str(self.config.whisper_exe)))
            checks.append(self._check_binary("whisper_model", str(self.config.model_file)))
        checks.extend(
            (
                self._check_transcription_backend(),
                self._check_faster_whisper(),
                self._check_vad_model(),
                self._check_gpu(),
                self._check_cuda_runtime(),
                self._check_realtime_factor(),
                self._check_microphone(),
                self._check_audio_capture_mode(),
            )
        )
        return DiagnosticsSnapshot(checks=tuple(checks))
