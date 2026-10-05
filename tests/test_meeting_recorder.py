from __future__ import annotations

import queue
import threading
import wave

import numpy as np
import pytest

from app.core import meeting_recorder


def test_match_device_prefers_exact_name():
    devices = [
        {"name": "Headset Microphone", "index": 1},
        {"name": "Headset Microphone (USB)", "index": 2},
    ]

    selected = meeting_recorder._match_device(
        devices,
        "Headset Microphone",
        label="Mikrofon",
    )

    assert selected["index"] == 1


def test_match_device_accepts_unique_partial_name():
    devices = [
        {"name": "Speakers (Realtek) [Loopback]", "index": 3},
        {"name": "Headset Earphone (Jabra) [Loopback]", "index": 4},
    ]

    selected = meeting_recorder._match_device(
        devices,
        "Jabra",
        label="System-Audio-Ausgang",
    )

    assert selected["index"] == 4


def test_match_device_reports_available_names():
    with pytest.raises(RuntimeError, match="Realtek"):
        meeting_recorder._match_device(
            [{"name": "Speakers (Realtek)", "index": 3}],
            "Jabra",
            label="System-Audio-Ausgang",
        )


def test_mix_queues_combines_microphone_and_system_audio(tmp_path):
    microphone: queue.Queue[np.ndarray] = queue.Queue()
    system: queue.Queue[np.ndarray] = queue.Queue()
    microphone.put(np.array([0.5, 0.5], dtype=np.float32))
    system.put(np.array([0.5, -0.5], dtype=np.float32))
    stopped = threading.Event()
    stopped.set()
    output = tmp_path / "meeting.wav"

    meeting_recorder._mix_queues(
        output,
        48_000,
        microphone,
        system,
        stopped,
        1.0,
        1.0,
    )

    with wave.open(str(output), "rb") as recording:
        samples = np.frombuffer(recording.readframes(2), dtype=np.int16)
        assert recording.getnchannels() == 1
        assert recording.getframerate() == 48_000
    assert samples.tolist() == [16383, 0]


def test_mix_queues_drains_unbalanced_sources_after_stop(tmp_path):
    microphone: queue.Queue[np.ndarray] = queue.Queue()
    system: queue.Queue[np.ndarray] = queue.Queue()
    microphone.put(np.array([0.5, 0.5], dtype=np.float32))
    microphone.put(np.array([0.25, 0.25], dtype=np.float32))
    system.put(np.array([0.5, 0.5], dtype=np.float32))
    stopped = threading.Event()
    stopped.set()
    output = tmp_path / "unbalanced-meeting.wav"

    meeting_recorder._mix_queues(
        output,
        48_000,
        microphone,
        system,
        stopped,
        1.0,
        1.0,
    )

    with wave.open(str(output), "rb") as recording:
        samples = np.frombuffer(recording.readframes(recording.getnframes()), dtype=np.int16)
        assert recording.getnframes() == 4
    assert samples.tolist() == [16383, 16383, 4095, 4095]


def test_mix_queues_handles_thirty_minutes_with_bounded_blocks(tmp_path):
    microphone: queue.Queue[np.ndarray] = queue.Queue()
    system: queue.Queue[np.ndarray] = queue.Queue()
    one_frame = np.array([0.1], dtype=np.float32)
    for _ in range(18_000):
        microphone.put(one_frame)
    for _ in range(17_997):
        system.put(one_frame)
    stopped = threading.Event()
    stopped.set()
    output = tmp_path / "thirty-minutes.wav"

    meeting_recorder._mix_queues(
        output,
        10,
        microphone,
        system,
        stopped,
        1.0,
        1.0,
    )

    with wave.open(str(output), "rb") as recording:
        assert recording.getnframes() == 18_000
        assert recording.getnframes() / recording.getframerate() == 30 * 60
