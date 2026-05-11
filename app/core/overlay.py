from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from typing import Protocol


CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


class RecordingOverlay(Protocol):
    def start(self) -> None:
        ...

    def stop(self) -> None:
        ...


class RecordingOverlayController:
    def __init__(
        self,
        *,
        enabled: bool | None = None,
        python_executable: str | None = None,
        overlay_module: str = "app.ui.recording_overlay",
        working_directory: Path | None = None,
        popen=subprocess.Popen,
    ) -> None:
        self._enabled = _overlay_enabled() if enabled is None else enabled
        self._python_executable = python_executable or sys.executable
        self._overlay_module = overlay_module
        self._working_directory = working_directory or _default_working_directory()
        self._popen = popen
        self._process: subprocess.Popen[str] | None = None

    def start(self) -> None:
        if not self._enabled or os.name != "nt":
            return
        if self._process is not None and self._process.poll() is None:
            return

        try:
            self._process = self._popen(
                [self._python_executable, "-m", self._overlay_module],
                stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                text=True,
                cwd=str(self._working_directory),
                creationflags=CREATE_NO_WINDOW,
            )
        except OSError:
            self._process = None

    def stop(self) -> None:
        process = self._process
        self._process = None
        if process is None:
            return

        if process.poll() is not None:
            return

        if process.stdin is not None:
            try:
                process.stdin.close()
            except OSError:
                pass

        try:
            process.wait(timeout=0.7)
            return
        except subprocess.TimeoutExpired:
            pass

        try:
            process.terminate()
        except OSError:
            return
        try:
            process.wait(timeout=0.7)
            return
        except subprocess.TimeoutExpired:
            pass

        try:
            process.kill()
        except OSError:
            return
        try:
            process.wait(timeout=0.7)
        except subprocess.TimeoutExpired:
            pass


def _overlay_enabled() -> bool:
    value = os.environ.get("VOXA_RECORDING_OVERLAY", "1").strip().lower()
    return value not in {"0", "false", "no", "off"}


def _default_working_directory() -> Path:
    return Path(__file__).resolve().parents[2]
