from __future__ import annotations

import subprocess
from pathlib import Path

import app.core.overlay as overlay_core
from app.core.overlay import RecordingOverlayController


class FakeStdin:
    def __init__(self) -> None:
        self.closed = False

    def close(self) -> None:
        self.closed = True


class FakeProcess:
    def __init__(self) -> None:
        self.stdin = FakeStdin()
        self.returncode = None
        self.terminated = False
        self.killed = False

    def poll(self):
        return self.returncode

    def wait(self, timeout=None):
        self.returncode = 0
        return self.returncode

    def terminate(self) -> None:
        self.terminated = True

    def kill(self) -> None:
        self.killed = True


def test_recording_overlay_controller_starts_and_stops_overlay_process(monkeypatch):
    captured = {}
    process = FakeProcess()
    monkeypatch.setattr(overlay_core.os, "name", "nt")

    def fake_popen(command, **kwargs):
        captured["command"] = command
        captured["kwargs"] = kwargs
        return process

    controller = RecordingOverlayController(
        enabled=True,
        python_executable="python-test",
        working_directory=Path("C:/repo"),
        popen=fake_popen,
    )

    controller.start()
    controller.stop()

    assert captured["command"] == [
        "python-test",
        "-m",
        "app.ui.recording_overlay",
    ]
    assert captured["kwargs"]["stdin"] == subprocess.PIPE
    assert captured["kwargs"]["stdout"] == subprocess.DEVNULL
    assert captured["kwargs"]["stderr"] == subprocess.DEVNULL
    assert captured["kwargs"]["text"] is True
    assert captured["kwargs"]["cwd"] == str(Path("C:/repo"))
    assert process.stdin.closed is True
    assert process.terminated is False
    assert process.killed is False
