from __future__ import annotations

import argparse
import queue
import sys
import threading
import wave
from collections.abc import Iterable
from pathlib import Path
from typing import Any

import numpy as np


DEFAULT_SAMPLE_RATE = 48_000
FRAMES_PER_BUFFER = 4_800


def _load_pyaudio():
    try:
        import pyaudiowpatch as pyaudio
    except ImportError as exc:
        raise RuntimeError(
            "Meeting-Aufnahme benoetigt PyAudioWPatch. "
            "Installiere die Projektabhaengigkeiten erneut."
        ) from exc
    return pyaudio


def _device_name(device: dict[str, Any]) -> str:
    return str(device.get("name", "")).strip()


def _match_device(
    devices: Iterable[dict[str, Any]], desired_name: str, *, label: str
) -> dict[str, Any]:
    candidates = list(devices)
    desired = desired_name.strip().casefold()
    exact = [device for device in candidates if _device_name(device).casefold() == desired]
    if exact:
        return exact[0]

    partial = [
        device
        for device in candidates
        if desired in _device_name(device).casefold()
        or _device_name(device).casefold() in desired
    ]
    if len(partial) == 1:
        return partial[0]

    available = ", ".join(_device_name(device) for device in candidates) or "keine"
    raise RuntimeError(
        f"{label} wurde fuer WASAPI nicht gefunden: {desired_name} "
        f"(verfuegbar: {available})"
    )


def resolve_capture_devices(
    audio: Any, microphone_name: str, system_audio_device: str
) -> tuple[dict[str, Any], dict[str, Any]]:
    pyaudio = _load_pyaudio()
    wasapi = audio.get_host_api_info_by_type(pyaudio.paWASAPI)
    host_api_index = int(wasapi["index"])
    microphones = [
        device
        for device in audio.get_device_info_generator()
        if int(device.get("hostApi", -1)) == host_api_index
        and int(device.get("maxInputChannels", 0)) > 0
        and not device.get("isLoopbackDevice", False)
    ]
    if microphone_name.strip().casefold() == "default":
        microphone = audio.get_device_info_by_index(int(wasapi["defaultInputDevice"]))
    else:
        microphone = _match_device(
            microphones,
            microphone_name,
            label="Mikrofon",
        )

    if system_audio_device.strip().casefold() == "default":
        loopback = audio.get_default_wasapi_loopback()
    else:
        loopback = _match_device(
            audio.get_loopback_device_info_generator(),
            system_audio_device,
            label="System-Audio-Ausgang",
        )
    return microphone, loopback


def list_system_audio_devices() -> list[str]:
    pyaudio = _load_pyaudio()
    with pyaudio.PyAudio() as audio:
        return [
            _device_name(device)
            for device in audio.get_loopback_device_info_generator()
        ]


def validate_capture_devices(
    microphone_name: str, system_audio_device: str
) -> tuple[str, str]:
    pyaudio = _load_pyaudio()
    with pyaudio.PyAudio() as audio:
        microphone, loopback = resolve_capture_devices(
            audio,
            microphone_name,
            system_audio_device,
        )
        return _device_name(microphone), _device_name(loopback)


def _mono_samples(data: bytes, channels: int) -> np.ndarray:
    samples = np.frombuffer(data, dtype=np.int16)
    if channels > 1:
        samples = samples.reshape(-1, channels).astype(np.float32).mean(axis=1)
    return samples.astype(np.float32) / 32768.0


def _capture_callback(target: queue.Queue[np.ndarray], channels: int, pyaudio: Any):
    def callback(in_data, _frame_count, _time_info, _status_flags):
        samples = _mono_samples(in_data, channels)
        try:
            target.put_nowait(samples)
        except queue.Full:
            try:
                target.get_nowait()
            except queue.Empty:
                pass
            target.put_nowait(samples)
        return (None, pyaudio.paContinue)

    return callback


def _mix_queues(
    output_path: Path,
    sample_rate: int,
    microphone_queue: queue.Queue[np.ndarray],
    system_queue: queue.Queue[np.ndarray],
    stopped: threading.Event,
    microphone_gain: float,
    system_audio_gain: float,
) -> None:
    pending_microphone: np.ndarray | None = None
    pending_system: np.ndarray | None = None
    normalization = max(1.0, microphone_gain + system_audio_gain)

    with wave.open(str(output_path), "wb") as output:
        output.setnchannels(1)
        output.setsampwidth(2)
        output.setframerate(sample_rate)

        while True:
            if pending_microphone is None:
                try:
                    pending_microphone = microphone_queue.get(timeout=0.05)
                except queue.Empty:
                    pass
            if pending_system is None:
                try:
                    pending_system = system_queue.get(timeout=0.05)
                except queue.Empty:
                    pass

            if pending_microphone is not None and pending_system is not None:
                frame_count = max(len(pending_microphone), len(pending_system))
                microphone = np.pad(
                    pending_microphone, (0, frame_count - len(pending_microphone))
                )
                system = np.pad(pending_system, (0, frame_count - len(pending_system)))
                mixed = (
                    microphone * microphone_gain + system * system_audio_gain
                ) / normalization
                pcm = (np.clip(mixed, -1.0, 1.0) * 32767.0).astype(np.int16)
                # writeframes patches the WAV header after every block. A recording
                # therefore remains recoverable even if the process is interrupted.
                output.writeframes(pcm.tobytes())
                pending_microphone = None
                pending_system = None
                continue

            if stopped.is_set():
                # Once both streams are stopped, one source can have several more
                # queued blocks than the other. Drain those blocks against silence
                # instead of waiting forever for a counterpart that cannot arrive.
                if pending_microphone is not None and system_queue.empty():
                    pcm = (
                        np.clip(
                            pending_microphone * microphone_gain / normalization,
                            -1.0,
                            1.0,
                        )
                        * 32767.0
                    ).astype(np.int16)
                    output.writeframes(pcm.tobytes())
                    pending_microphone = None
                    continue
                if pending_system is not None and microphone_queue.empty():
                    pcm = (
                        np.clip(
                            pending_system * system_audio_gain / normalization,
                            -1.0,
                            1.0,
                        )
                        * 32767.0
                    ).astype(np.int16)
                    output.writeframes(pcm.tobytes())
                    pending_system = None
                    continue
                if (
                    pending_microphone is None
                    and pending_system is None
                    and microphone_queue.empty()
                    and system_queue.empty()
                ):
                    break


def record_meeting(
    output_path: Path,
    microphone_name: str,
    system_audio_device: str,
    microphone_gain: float,
    system_audio_gain: float,
) -> None:
    pyaudio = _load_pyaudio()
    output_path.unlink(missing_ok=True)
    microphone_queue: queue.Queue[np.ndarray] = queue.Queue(maxsize=50)
    system_queue: queue.Queue[np.ndarray] = queue.Queue(maxsize=50)
    stopped = threading.Event()

    with pyaudio.PyAudio() as audio:
        microphone, loopback = resolve_capture_devices(
            audio,
            microphone_name,
            system_audio_device,
        )
        sample_rate = int(round(float(loopback.get("defaultSampleRate", DEFAULT_SAMPLE_RATE))))
        microphone_channels = max(1, min(2, int(microphone["maxInputChannels"])))
        system_channels = max(1, min(2, int(loopback["maxInputChannels"])))

        microphone_stream = audio.open(
            format=pyaudio.paInt16,
            channels=microphone_channels,
            rate=sample_rate,
            input=True,
            input_device_index=int(microphone["index"]),
            frames_per_buffer=FRAMES_PER_BUFFER,
            stream_callback=_capture_callback(
                microphone_queue, microphone_channels, pyaudio
            ),
            start=False,
        )
        system_stream = audio.open(
            format=pyaudio.paInt16,
            channels=system_channels,
            rate=sample_rate,
            input=True,
            input_device_index=int(loopback["index"]),
            frames_per_buffer=FRAMES_PER_BUFFER,
            stream_callback=_capture_callback(system_queue, system_channels, pyaudio),
            start=False,
        )

        mixer = threading.Thread(
            target=_mix_queues,
            args=(
                output_path,
                sample_rate,
                microphone_queue,
                system_queue,
                stopped,
                microphone_gain,
                system_audio_gain,
            ),
            name="voxa-meeting-mixer",
            daemon=True,
        )
        mixer.start()
        try:
            microphone_stream.start_stream()
            system_stream.start_stream()
            sys.stdin.readline()
        finally:
            for stream in (microphone_stream, system_stream):
                if stream.is_active():
                    stream.stop_stream()
                stream.close()
            stopped.set()
            mixer.join(timeout=10.0)
            if mixer.is_alive():
                raise RuntimeError("Meeting-Audiomixer konnte nicht beendet werden.")

    if not output_path.exists() or output_path.stat().st_size <= 44:
        output_path.unlink(missing_ok=True)
        raise RuntimeError("Meeting-Aufnahme hat keine Audiodaten geliefert.")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="VOXA Meeting-Audiorecorder")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--microphone", required=True)
    parser.add_argument("--system-audio", default="default")
    parser.add_argument("--microphone-gain", type=float, default=1.0)
    parser.add_argument("--system-audio-gain", type=float, default=0.7)
    return parser


def main() -> int:
    args = build_parser().parse_args()
    try:
        record_meeting(
            args.output,
            args.microphone,
            args.system_audio,
            args.microphone_gain,
            args.system_audio_gain,
        )
    except Exception as exc:
        print(str(exc), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
