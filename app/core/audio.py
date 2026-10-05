from __future__ import annotations

import ctypes
import re
import subprocess
import sys
import time
from pathlib import Path

from .config import DictationConfig, ensure_environment


WAIT_TIMEOUT = 0x00000102
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
SYNCHRONIZE = 0x00100000
CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def process_is_running(pid: int) -> bool:
    kernel32 = ctypes.windll.kernel32
    handle = kernel32.OpenProcess(
        PROCESS_QUERY_LIMITED_INFORMATION | SYNCHRONIZE, False, pid
    )
    if not handle:
        return False

    try:
        return kernel32.WaitForSingleObject(handle, 0) == WAIT_TIMEOUT
    finally:
        kernel32.CloseHandle(handle)


def read_pid(pid_file: Path) -> int | None:
    if not pid_file.exists():
        return None

    try:
        value = pid_file.read_text(encoding="ascii").strip()
        return int(value)
    except (OSError, ValueError):
        pid_file.unlink(missing_ok=True)
        return None


def recording_in_progress(config: DictationConfig) -> bool:
    pid = read_pid(config.pid_file)
    if pid is None:
        return False
    if process_is_running(pid):
        return True
    config.pid_file.unlink(missing_ok=True)
    return False


def ffmpeg_audio_input(device_name: str) -> str:
    if not device_name.strip():
        raise RuntimeError("Kein Audio-Geraet konfiguriert.")
    return f"audio={device_name}"


def run_ffmpeg_probe(config: DictationConfig) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(
            [
                config.ffmpeg_exe,
                "-hide_banner",
                "-list_devices",
                "true",
                "-f",
                "dshow",
                "-i",
                "dummy",
            ],
            text=True,
            capture_output=True,
            check=False,
            creationflags=CREATE_NO_WINDOW,
        )
    except FileNotFoundError as exc:
        raise RuntimeError(
            f"ffmpeg wurde nicht gefunden: {config.ffmpeg_exe}"
        ) from exc


def list_audio_devices(config: DictationConfig) -> list[str]:
    result = run_ffmpeg_probe(config)
    combined_output = "\n".join(
        part for part in (result.stdout, result.stderr) if part.strip()
    )

    devices: list[str] = []
    for line in combined_output.splitlines():
        match = re.search(r'"(.+)"\s+\(audio\)', line)
        if match:
            devices.append(match.group(1))

    seen: set[str] = set()
    unique_devices: list[str] = []
    for device in devices:
        if device not in seen:
            unique_devices.append(device)
            seen.add(device)
    return unique_devices


def list_system_audio_devices() -> list[str]:
    from .meeting_recorder import list_system_audio_devices as list_loopbacks

    return list_loopbacks()


def wait_for_recording(config: DictationConfig, timeout_seconds: float = 3.0) -> None:
    deadline = time.time() + timeout_seconds
    while time.time() < deadline:
        if config.recording_file.exists() and config.recording_file.stat().st_size > 0:
            return
        time.sleep(0.1)
    raise RuntimeError(
        f"Aufnahmedatei wurde nicht erzeugt oder ist leer: {config.recording_file}"
    )


def start_recording(config: DictationConfig) -> str:
    ensure_environment(config)
    if recording_in_progress(config):
        return "recording"

    config.raw_recording_file.unlink(missing_ok=True)
    config.recording_file.unlink(missing_ok=True)
    config.transcript_file.unlink(missing_ok=True)

    command = [
        config.ffmpeg_exe,
        "-hide_banner",
        "-loglevel",
        "error",
        "-y",
        "-f",
        "dshow",
        "-i",
        ffmpeg_audio_input(config.audio_device),
        "-ac",
        "1",
        "-ar",
        "16000",
        "-f",
        "s16le",
        str(config.raw_recording_file),
    ]

    try:
        process = subprocess.Popen(
            command,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=CREATE_NO_WINDOW,
        )
    except FileNotFoundError as exc:
        raise RuntimeError(
            f"ffmpeg wurde nicht gefunden: {config.ffmpeg_exe}"
        ) from exc

    config.pid_file.write_text(str(process.pid), encoding="ascii")
    return "started"


def start_recording_process(
    config: DictationConfig, *, output_path: Path | None = None
) -> subprocess.Popen[str]:
    ensure_environment(config)

    target_path = output_path or config.recording_file
    target_path.unlink(missing_ok=True)
    config.transcript_file.unlink(missing_ok=True)

    if config.audio_capture_mode == "meeting":
        from .meeting_recorder import validate_capture_devices

        validate_capture_devices(config.audio_device, config.system_audio_device)
        command = [
            sys.executable,
            "-m",
            "app.core.meeting_recorder",
            "--output",
            str(target_path),
            "--microphone",
            config.audio_device,
            "--system-audio",
            config.system_audio_device,
            "--microphone-gain",
            str(config.microphone_gain),
            "--system-audio-gain",
            str(config.system_audio_gain),
        ]
        process = subprocess.Popen(
            command,
            stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            text=True,
            creationflags=CREATE_NO_WINDOW,
        )
        config.pid_file.write_text(str(process.pid), encoding="ascii")
        return process

    command = [
        config.ffmpeg_exe,
        "-hide_banner",
        "-loglevel",
        "error",
        "-y",
        "-f",
        "dshow",
        "-i",
        ffmpeg_audio_input(config.audio_device),
        "-ac",
        "1",
        "-ar",
        "16000",
        "-c:a",
        "pcm_s16le",
        str(target_path),
    ]

    try:
        process = subprocess.Popen(
            command,
            stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            text=True,
            creationflags=CREATE_NO_WINDOW,
        )
    except FileNotFoundError as exc:
        raise RuntimeError(
            f"ffmpeg wurde nicht gefunden: {config.ffmpeg_exe}"
        ) from exc

    config.pid_file.write_text(str(process.pid), encoding="ascii")
    return process


def stop_recording(config: DictationConfig) -> str:
    pid = read_pid(config.pid_file)
    if pid is None:
        return "idle"

    subprocess.run(
        ["taskkill", "/PID", str(pid), "/T"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=False,
        creationflags=CREATE_NO_WINDOW,
    )

    if process_is_running(pid):
        subprocess.run(
            ["taskkill", "/PID", str(pid), "/T", "/F"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
            creationflags=CREATE_NO_WINDOW,
        )

    config.pid_file.unlink(missing_ok=True)
    return "stopped"


def reset_recording_state(config: DictationConfig) -> str:
    pid = read_pid(config.pid_file)
    if pid is not None:
        subprocess.run(
            ["taskkill", "/PID", str(pid), "/T", "/F"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
            creationflags=CREATE_NO_WINDOW,
        )

    config.pid_file.unlink(missing_ok=True)
    config.raw_recording_file.unlink(missing_ok=True)
    config.recording_file.unlink(missing_ok=True)
    return "reset"


def stop_recording_process(
    process: subprocess.Popen[str], config: DictationConfig, *, timeout_seconds: float = 30.0
) -> None:
    try:
        if process.poll() is None:
            if process.stdin:
                process.stdin.write("q\n")
                process.stdin.flush()
                process.stdin.close()
            process.wait(timeout=timeout_seconds)
    except subprocess.TimeoutExpired as exc:
        process.kill()
        process.wait(timeout=timeout_seconds)
        stderr = process.stderr.read().strip() if process.stderr else ""
        detail = f" Details: {stderr}" if stderr else ""
        raise RuntimeError(
            f"Audioaufnahme konnte nicht innerhalb von {timeout_seconds:g} Sekunden "
            f"beendet werden.{detail}"
        ) from exc
    except Exception:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=timeout_seconds)
        raise
    finally:
        config.pid_file.unlink(missing_ok=True)

    if process.returncode not in (None, 0):
        stderr = process.stderr.read().strip() if process.stderr else ""
        detail = stderr or f"Recorder-Prozess endete mit Code {process.returncode}."
        raise RuntimeError(f"Audioaufnahme fehlgeschlagen: {detail}")


def finalize_recording(config: DictationConfig) -> None:
    if (
        not config.raw_recording_file.exists()
        or config.raw_recording_file.stat().st_size == 0
    ):
        raise RuntimeError(
            f"Aufnahmedatei wurde nicht erzeugt oder ist leer: {config.raw_recording_file}"
        )

    result = subprocess.run(
        [
            config.ffmpeg_exe,
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-f",
            "s16le",
            "-ar",
            "16000",
            "-ac",
            "1",
            "-i",
            str(config.raw_recording_file),
            str(config.recording_file),
        ],
        text=True,
        capture_output=True,
        check=False,
        creationflags=CREATE_NO_WINDOW,
    )
    if result.returncode != 0:
        combined_output = "\n".join(
            part for part in (result.stdout, result.stderr) if part.strip()
        )
        raise RuntimeError(
            f"ffmpeg-Konvertierung fehlgeschlagen: {combined_output.strip()}"
        )
