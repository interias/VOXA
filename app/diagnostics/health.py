from __future__ import annotations

import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from app.core import DictationConfig, list_audio_devices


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

    def run(self) -> DiagnosticsSnapshot:
        checks = (
            self._check_binary("ffmpeg", self.config.ffmpeg_exe),
            self._check_binary("whisper_cli", str(self.config.whisper_exe)),
            self._check_binary("whisper_model", str(self.config.model_file)),
            self._check_device(),
        )
        return DiagnosticsSnapshot(checks=checks)

