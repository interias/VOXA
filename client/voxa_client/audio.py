"""Diktat-Mikrofon: device list, device resolution and in-memory recording.

Recording runs through sounddevice on the WASAPI host API at 16 kHz mono
(Windows converts via `auto_convert`): the engine's model works at 16 kHz,
so a higher rate would only make the upload bigger. If the device refuses,
the recorder falls back to the device's native rate. Nothing is written to
disk: the WAV is built in memory and handed to the engine.

Device IDs are the WASAPI endpoint IDs from the capture helper
(`VoxaCapture.exe devices`); sounddevice only knows names, so a stored ID is
mapped to the endpoint's current name. The helper takes about 1.5 s, so the
mapping is cached (`EndpointDirectory`) and refreshed in the background; a
Diktat never waits for it.
"""

from __future__ import annotations

import io
import json
import logging
import subprocess
import threading
import time
import wave
from array import array
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from .settings import DeviceChoice

logger = logging.getLogger(__name__)

SAMPLE_RATE = 16000
# WASAPI calls back every few milliseconds, also in silence; a longer gap means
# the device is gone (sounddevice's stop() and close() ignore that error).
SILENT_STREAM_SECONDS = 1.0
# Before the first block a device may still be waking up (Bluetooth profile switch).
FIRST_AUDIO_SECONDS = 3.0
WINDOWS_DEFAULT = "Windows-Standard"
HELPER = Path(__file__).resolve().parent.parent / "capture" / "bin" / "VoxaCapture.exe"
CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


class AudioError(RuntimeError):
    """Recording problem; the message is shown to the user."""


@dataclass(frozen=True)
class InputDevice:
    """An entry of the device list in the settings dialog."""

    id: str | None
    name: str
    is_default: bool = False


@dataclass(frozen=True)
class SdInput:
    """A WASAPI input device as sounddevice sees it."""

    index: int
    name: str


@dataclass(frozen=True)
class ResolvedDevice:
    index: int | None
    name: str
    hint: str | None = None


def resolve_input_device(
    choice: DeviceChoice,
    inputs: list[SdInput],
    default_index: int | None,
    name_for_id: Callable[[str], str | None],
) -> ResolvedDevice:
    """ID -> name -> Windows-Standard (with a hint when a chosen device is missing)."""
    by_name = {device.name: device for device in inputs}
    if choice.is_default:
        return ResolvedDevice(default_index, WINDOWS_DEFAULT)
    if choice.id:
        current = name_for_id(choice.id)
        if current and current in by_name:
            return ResolvedDevice(by_name[current].index, current)
    if choice.name and choice.name in by_name:
        return ResolvedDevice(by_name[choice.name].index, choice.name)
    missing = choice.name or choice.id
    return ResolvedDevice(
        default_index, WINDOWS_DEFAULT, f"Diktat-Mikrofon „{missing}“ fehlt, nutze Windows-Standard."
    )


def wav_bytes(pcm: bytes, rate: int, channels: int = 1) -> bytes:
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as wav_file:
        wav_file.setnchannels(channels)
        wav_file.setsampwidth(2)
        wav_file.setframerate(rate)
        wav_file.writeframes(pcm)
    return buffer.getvalue()


def pcm_level(pcm: bytes) -> float:
    """Rough loudness 0..1 of 16-bit PCM (every 4th sample is enough for a meter)."""
    samples = array("h")
    samples.frombytes(pcm[: len(pcm) - len(pcm) % 2])
    picked = samples[::4]
    if not picked:
        return 0.0
    mean_square = sum(value * value for value in picked) / len(picked)
    return min(1.0, (mean_square ** 0.5) / 8000.0) ** 0.5


# -- capture helper --------------------------------------------------------


def helper_inputs(
    run: Callable = subprocess.run, helper: Path = HELPER
) -> list[InputDevice] | None:
    """Input endpoints from `VoxaCapture.exe devices`, or None when unavailable."""
    if not helper.is_file():
        return None
    try:
        result = run(
            [str(helper), "devices"], capture_output=True, text=True, encoding="utf-8",
            timeout=10, creationflags=CREATE_NO_WINDOW,
        )
        data = json.loads(result.stdout.strip().splitlines()[-1])
        return [
            InputDevice(item["id"], item["name"], bool(item.get("is_default")))
            for item in data["inputs"]
        ]
    except (OSError, ValueError, KeyError, IndexError, subprocess.SubprocessError) as exc:
        logger.warning("Geräteliste des Aufnahme-Helfers nicht lesbar: %s", exc)
        return None


@dataclass(frozen=True)
class AudioApp:
    """A process with an audio session (`devices.apps`); often a child of the real app."""

    pid: int
    name: str
    active: bool = False


@dataclass(frozen=True)
class HelperDevices:
    """Full `VoxaCapture.exe devices` answer; outputs are the Wiedergabegeräte."""

    inputs: list[InputDevice]
    outputs: list[InputDevice]
    apps: list[AudioApp]


def helper_devices(
    run: Callable = subprocess.run, helper: Path = HELPER
) -> HelperDevices | None:
    """Inputs, outputs and audio apps from the capture helper, or None when unavailable."""
    if not helper.is_file():
        return None
    try:
        result = run(
            [str(helper), "devices"], capture_output=True, text=True, encoding="utf-8",
            timeout=10, creationflags=CREATE_NO_WINDOW,
        )
        data = json.loads(result.stdout.strip().splitlines()[-1])

        def endpoints(key: str) -> list[InputDevice]:
            return [
                InputDevice(item["id"], item["name"], bool(item.get("is_default")))
                for item in data.get(key) or []
            ]

        apps = [
            AudioApp(int(item["pid"]), str(item["name"]), bool(item.get("active")))
            for item in data.get("apps") or []
        ]
        return HelperDevices(endpoints("inputs"), endpoints("outputs"), apps)
    except (OSError, ValueError, KeyError, IndexError, TypeError, subprocess.SubprocessError) as exc:
        logger.warning("Geräteliste des Aufnahme-Helfers nicht lesbar: %s", exc)
        return None


class EndpointDirectory:
    """Cached endpoint ID -> name mapping from the capture helper."""

    def __init__(self, fetch: Callable[[], list[InputDevice] | None] = helper_inputs) -> None:
        self._fetch = fetch
        self._names: dict[str, str] = {}
        self._lock = threading.Lock()
        self._refreshing = False

    def name_for(self, device_id: str) -> str | None:
        with self._lock:
            return self._names.get(device_id)

    def refresh(self) -> list[InputDevice] | None:
        devices = self._fetch()
        if devices is not None:
            with self._lock:
                self._names = {device.id: device.name for device in devices if device.id}
        return devices

    def refresh_in_background(self) -> None:
        with self._lock:
            if self._refreshing:
                return
            self._refreshing = True

        def run() -> None:
            try:
                self.refresh()
            finally:
                with self._lock:
                    self._refreshing = False

        threading.Thread(target=run, name="voxa-devices", daemon=True).start()


# -- sounddevice -----------------------------------------------------------


class SoundDeviceBackend:
    """Thin wrapper around sounddevice (WASAPI only), mocked in tests."""

    def __init__(self) -> None:
        import sounddevice

        self._sd = sounddevice

    def _wasapi(self) -> int:
        for index, api in enumerate(self._sd.query_hostapis()):
            if api["name"] == "Windows WASAPI":
                return index
        raise AudioError("WASAPI ist nicht verfügbar.")

    def inputs(self, refresh: bool = True) -> tuple[list[SdInput], int | None]:
        """WASAPI inputs and the Windows-Standard index; re-scans for hot-plugged devices."""
        if refresh:
            # PortAudio caches the device list; re-initialising picks up changes.
            self._sd._terminate()
            self._sd._initialize()
        wasapi = self._wasapi()
        devices = [
            SdInput(index, device["name"])
            for index, device in enumerate(self._sd.query_devices())
            if device["hostapi"] == wasapi and device["max_input_channels"] > 0
        ]
        default = self._sd.query_hostapis(wasapi)["default_input_device"]
        return devices, (default if default >= 0 else None)

    def open(self, index: int, callback: Callable[[bytes], None]):
        """Started input stream (16 kHz mono, else native rate) and its rate."""
        settings = self._sd.WasapiSettings(auto_convert=True)

        def on_audio(indata, _frames, _time, _status) -> None:
            callback(bytes(indata))

        rates = [SAMPLE_RATE, int(self._sd.query_devices(index)["default_samplerate"])]
        last_error: Exception | None = None
        for rate in rates:
            try:
                stream = self._sd.RawInputStream(
                    samplerate=rate, channels=1, dtype="int16", device=index,
                    callback=on_audio, extra_settings=settings,
                )
                stream.start()
                return stream, rate
            except Exception as exc:  # PortAudioError and friends
                last_error = exc
        raise AudioError(f"Diktat-Mikrofon lässt sich nicht öffnen: {last_error}")

    def device_list(self) -> list[InputDevice]:
        devices, default = self.inputs()
        return [InputDevice(None, device.name, device.index == default) for device in devices]


class Recorder:
    """One Diktat at a time, kept in memory only."""

    def __init__(self, backend, clock: Callable[[], float] = time.monotonic) -> None:
        self._backend = backend
        self._clock = clock
        self._chunks: list[bytes] = []
        self._stream = None
        self._rate = SAMPLE_RATE
        self._last_audio = 0.0
        self.level = 0.0

    @property
    def active(self) -> bool:
        return self._stream is not None

    def start(self, index: int | None) -> None:
        if index is None:
            raise AudioError("Kein Mikrofon gefunden.")
        self._chunks = []
        self.level = 0.0
        self._last_audio = self._clock()
        self._stream, self._rate = self._backend.open(index, self._on_audio)

    def _on_audio(self, pcm: bytes) -> None:
        self._chunks.append(pcm)
        self.level = pcm_level(pcm)
        self._last_audio = self._clock()

    def lost(self) -> bool:
        """True when the running stream stopped delivering audio (device unplugged)."""
        stream = self._stream
        if stream is None:
            return False
        try:
            if not getattr(stream, "active", True):
                return True
        except Exception:  # PortAudioError while asking the stream
            return True
        limit = SILENT_STREAM_SECONDS if self._chunks else FIRST_AUDIO_SECONDS
        return self._clock() - self._last_audio > limit

    @property
    def seconds(self) -> float:
        return sum(len(chunk) for chunk in self._chunks) / 2 / self._rate

    def stop(self) -> bytes:
        """Close the stream and return the Diktat as WAV bytes."""
        stream, self._stream = self._stream, None
        if stream is not None:
            try:
                stream.stop()
            finally:
                stream.close()
        pcm, self._chunks = b"".join(self._chunks), []
        self.level = 0.0
        return wav_bytes(pcm, self._rate)


def list_input_devices(
    directory: EndpointDirectory, backend: SoundDeviceBackend | None
) -> list[InputDevice]:
    """Device list for the settings dialog (Windows-Standard is added by the dialog).

    Prefers the capture helper (stable endpoint IDs); without it, the
    sounddevice names are listed without ID.
    """
    devices = directory.refresh()
    if devices is not None:
        return devices
    return backend.device_list() if backend is not None else []
