"""Diktat-Mikrofon: resolution ID -> name -> Windows-Standard, in-memory recording."""

from __future__ import annotations

import io
import json
import subprocess
import wave
from types import SimpleNamespace

import pytest

from voxa_client.audio import (
    WINDOWS_DEFAULT,
    EndpointDirectory,
    InputDevice,
    Recorder,
    SdInput,
    helper_inputs,
    pcm_level,
    pcm_rms,
    resolve_input_device,
)
from voxa_client.settings import DeviceChoice

INPUTS = [SdInput(12, "Mikrofon (5- HD Pro Webcam C920)"), SdInput(14, "Headset (Jabra Evolve2)")]
ENDPOINTS = {"{id-webcam}": "Mikrofon (5- HD Pro Webcam C920)", "{id-jabra}": "Headset (Jabra Evolve2)"}


def test_windows_default_choice():
    resolved = resolve_input_device(DeviceChoice(), INPUTS, 12, ENDPOINTS.get)
    assert (resolved.index, resolved.name, resolved.hint) == (12, WINDOWS_DEFAULT, None)


def test_found_by_id_even_when_the_name_changed():
    # Re-plugged into another USB port: Windows changes the "5-" prefix, the ID stays.
    inputs = [SdInput(12, "Mikrofon (3- HD Pro Webcam C920)")]
    endpoints = {"{id-webcam}": "Mikrofon (3- HD Pro Webcam C920)"}
    choice = DeviceChoice("{id-webcam}", "Mikrofon (5- HD Pro Webcam C920)")
    resolved = resolve_input_device(choice, inputs, 12, endpoints.get)
    assert (resolved.index, resolved.hint) == (12, None)


def test_id_missing_falls_back_to_name():
    choice = DeviceChoice("{id-old}", "Headset (Jabra Evolve2)")
    resolved = resolve_input_device(choice, INPUTS, 12, ENDPOINTS.get)
    assert (resolved.index, resolved.name, resolved.hint) == (14, "Headset (Jabra Evolve2)", None)


def test_device_gone_falls_back_to_windows_default_with_hint():
    # Headset unplugged: neither ID nor name exist any more.
    choice = DeviceChoice("{id-jabra}", "Headset (Jabra Evolve2)")
    resolved = resolve_input_device(choice, INPUTS[:1], 12, {}.get)
    assert (resolved.index, resolved.name) == (12, WINDOWS_DEFAULT)
    assert "Headset (Jabra Evolve2)" in resolved.hint and WINDOWS_DEFAULT in resolved.hint


def test_no_microphone_at_all():
    resolved = resolve_input_device(DeviceChoice(None, "Headset"), [], None, {}.get)
    assert resolved.index is None and resolved.hint


class FakeStream:
    def __init__(self):
        self.started = self.stopped = self.closed = False

    def stop(self):
        self.stopped = True

    def close(self):
        self.closed = True


class FakeBackend:
    """Stands in for sounddevice: hands the callback to the test, records nothing."""

    def __init__(self, rate=16000):
        self.rate = rate
        self.callback = None
        self.stream = FakeStream()
        self.opened: list[int] = []

    def open(self, index, callback):
        self.opened.append(index)
        self.callback = callback
        return self.stream, self.rate

    def inputs(self, refresh=True):
        return INPUTS, 12


def test_recorder_builds_wav_in_memory():
    backend = FakeBackend()
    recorder = Recorder(backend)
    recorder.start(14)
    assert recorder.active and backend.opened == [14]
    loud = (b"\x00\x40" + b"\x00\xc0") * 800  # +-16384
    backend.callback(loud)
    backend.callback(b"\x00\x00" * 1600)
    assert recorder.level == 0.0  # last block silent
    assert recorder.seconds == 0.2
    data = recorder.stop()
    assert backend.stream.stopped and backend.stream.closed and not recorder.active
    with wave.open(io.BytesIO(data)) as wav_file:
        assert (wav_file.getframerate(), wav_file.getnchannels(), wav_file.getsampwidth()) == (16000, 1, 2)
        assert wav_file.getnframes() == 3200


def test_pcm_level():
    assert pcm_level(b"") == 0.0
    assert pcm_level(b"\x00\x00" * 100) == 0.0
    assert pcm_level(b"\xff\x7f" * 100) == 1.0


def test_helper_inputs_parses_device_list(tmp_path):
    helper = tmp_path / "VoxaCapture.exe"
    helper.write_bytes(b"")
    line = json.dumps({"event": "geraete", "inputs": [
        {"id": "{id-webcam}", "name": "Mikrofon (5- HD Pro Webcam C920)", "is_default": True,
         "sample_rate": 48000, "channels": 2}], "outputs": [], "apps": []})
    calls = []

    def run(args, **kwargs):
        calls.append(args)
        return SimpleNamespace(stdout=line + "\n", returncode=0)

    devices = helper_inputs(run, helper)
    assert calls == [[str(helper), "devices"]]
    assert devices == [InputDevice("{id-webcam}", "Mikrofon (5- HD Pro Webcam C920)", True)]


def test_helper_inputs_tolerates_missing_or_failing_helper(tmp_path):
    assert helper_inputs(helper=tmp_path / "missing.exe") is None
    helper = tmp_path / "VoxaCapture.exe"
    helper.write_bytes(b"")

    def timeout(args, **kwargs):
        raise subprocess.TimeoutExpired(args, 10)

    assert helper_inputs(timeout, helper) is None


def test_endpoint_directory_caches_names():
    calls = []

    def fetch():
        calls.append(1)
        return [InputDevice("{id-webcam}", "Webcam")]

    directory = EndpointDirectory(fetch)
    assert directory.name_for("{id-webcam}") is None
    directory.refresh()
    assert directory.name_for("{id-webcam}") == "Webcam"
    assert len(calls) == 1




@pytest.mark.parametrize("stream_stops", [True, False])
def test_recorder_notices_a_microphone_that_stopped_delivering(stream_stops):
    now = [0.0]
    backend = FakeBackend()
    recorder = Recorder(backend, clock=lambda: now[0])
    assert not recorder.lost()  # not recording
    recorder.start(14)
    backend.callback(b"\x00\x10" * 1600)
    now[0] = 0.9
    backend.callback(b"\x00\x10" * 1600)
    now[0] = 1.8
    assert not recorder.lost()  # audio keeps arriving
    if stream_stops:
        backend.stream.active = False  # PortAudio ended the stream
        assert recorder.lost()
    now[0] = 2.0  # unplugged: more than 1 s without a block
    assert recorder.lost()
    with wave.open(io.BytesIO(recorder.stop())) as wav_file:
        assert wav_file.getnframes() == 3200  # what came before is kept


def test_recorder_gives_the_first_block_more_time():
    now = [0.0]
    recorder = Recorder(FakeBackend(), clock=lambda: now[0])
    recorder.start(14)
    now[0] = 2.9
    assert not recorder.lost()
    now[0] = 3.1
    assert recorder.lost()


def test_pcm_rms():
    assert pcm_rms(b"") == 0.0
    assert pcm_rms(b"\x00\x10" * 100) == 4096.0


@pytest.mark.parametrize(
    "blocks, heard",
    [
        ([b"\x00\x10" * 8000], True),  # 0.5 s of speech
        ([b"\x00\x10" * 7999], False),  # just under 0.5 s
        ([b"\x00\x00" * 32000], False),  # 2 s of silence
        ([b"\x50\x00" * 32000], False),  # 2 s of quiet noise (RMS 80)
        ([b"\x00\x00" * 16000, b"\x00\x01" * 1600], True),  # quiet, then one block above the level
    ],
)
def test_recorder_hears_only_long_and_loud_enough_audio(blocks, heard):
    backend = FakeBackend()
    recorder = Recorder(backend)
    recorder.start(14)
    for block in blocks:
        backend.callback(block)
    assert recorder.heard is heard
    recorder.stop()
    recorder.start(14)
    assert recorder.heard is False  # a new recording starts from nothing
