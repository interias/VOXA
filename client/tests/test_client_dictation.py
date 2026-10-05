"""Diktat flow with mocked hook, mocked recording, fake engine and fake insert."""

from __future__ import annotations

import builtins
import os

import httpx
import pytest

from voxa_client.audio import WINDOWS_DEFAULT, EndpointDirectory, InputDevice, Recorder, SdInput
from voxa_client.dictation import DictationController, InlineWorker
from voxa_client.engine import EngineClient
from voxa_client.hotkey import HotkeyMachine, parse_hotkey
from voxa_client.inject import Inserter
from voxa_client.overlay import error_content, inserted_content, listening_content, transcribing_content
from voxa_client.settings import DeviceChoice

LCTRL, D = 0xA2, 0x44


class FakeStream:
    def stop(self):
        pass

    def close(self):
        pass


class FakeDevices:
    """sounddevice stand-in: device list plus a stream whose callback the test drives."""

    def __init__(self, inputs, default=1):
        self.inputs_list = inputs
        self.default = default
        self.opened: list[int] = []
        self.callback = None

    def inputs(self, refresh=True):
        return self.inputs_list, self.default

    def open(self, index, callback):
        self.opened.append(index)
        self.callback = callback
        return FakeStream(), 16000

    def speak(self, seconds=0.5):
        self.callback(b"\x00\x10" * int(16000 * seconds))


class FakeOverlay:
    def __init__(self):
        self.shown: list = []

    def listening(self, hotkey, latched, hint):
        self.shown.append(listening_content(hotkey, latched, hint))

    def transcribing(self, seconds):
        self.shown.append(transcribing_content(seconds))

    def inserted(self, app, words):
        self.shown.append(inserted_content(app, words))

    def error(self, message):
        self.shown.append(error_content(message))

    @property
    def states(self):
        return [(content.state, content.title, content.subtitle) for content in self.shown]


class FakeKeyboard:
    def __init__(self):
        self.sent: list = []

    def send(self, events):
        self.sent.append(list(events))

    def modifiers_down(self):
        return False


class FakeClipboard:
    def __init__(self):
        self.text, self.seq = None, 0

    def get_text(self):
        return self.text

    def set_text(self, text):
        self.text, self.seq = text, self.seq + 1
        return self.seq

    def sequence(self):
        return self.seq


class Setup:
    def __init__(self, handler, choice=DeviceChoice(), inputs=None, endpoints=None):
        self.devices = FakeDevices(inputs or [SdInput(1, "Mikrofon (Webcam)"), SdInput(2, "Headset (Jabra)")])
        self.overlay = FakeOverlay()
        self.keyboard = FakeKeyboard()
        self.clipboard = FakeClipboard()
        self.notes: list[str] = []
        self.requests: list[httpx.Request] = []
        self.choice = choice

        def record(request):
            self.requests.append(request)
            return handler(request)

        self.engine = EngineClient("http://engine:8080", transport=httpx.MockTransport(record))
        self.directory = EndpointDirectory(lambda: [InputDevice(key, name) for key, name in (endpoints or {}).items()])
        self.directory.refresh()
        self.refreshes = 0
        self.directory.refresh_in_background = self._count_refresh
        self.controller = DictationController(
            recorder=Recorder(self.devices),
            devices=self.devices,
            directory=self.directory,
            engine=lambda: self.engine,
            inserter=Inserter(self.keyboard, self.clipboard, sleep=lambda s: None),
            overlay=self.overlay,
            foreground=lambda: ("OUTLOOK.EXE", "Posteingang - Outlook"),
            microphone=lambda: self.choice,
            hotkey_text=lambda: "Ctrl+D",
            notify=self.notes.append,
            audio_worker=InlineWorker(),
            insert_worker=InlineWorker(),
        )

    def _count_refresh(self):
        self.refreshes += 1


def ok(text="Das ist ein Diktat."):
    return lambda request: httpx.Response(200, json={"text": text, "language": "de", "elapsed_ms": 150})


def test_full_diktat_inserts_text_and_shows_states():
    s = Setup(ok())
    s.controller.start()
    assert s.devices.opened == [1]  # Windows-Standard
    s.devices.speak(1.2)
    s.controller.stop()
    assert s.overlay.states == [
        ("listening", "Hört zu", "Ctrl+D loslassen zum Einfügen"),
        ("transcribing", "Transkribiert", "0:01"),
        ("inserted", "Eingefügt", "OUTLOOK · 4 Wörter"),
    ]
    assert len(s.requests) == 1 and s.requests[0].url.path == "/api/diktat"
    assert s.clipboard.text == "Das ist ein Diktat."
    assert s.keyboard.sent[-1][1] == (0x56, True)  # Ctrl+V sent


def test_hold_and_release_through_the_state_machine():
    """Mocked hook: key events drive the machine, which drives the Diktat."""
    s = Setup(ok("Hallo."))
    timers = []
    now = [0.0]
    machine = HotkeyMachine(
        parse_hotkey("Ctrl+D"), clock=lambda: now[0],
        schedule=lambda delay, callback: timers.append(callback) or _NoCancel(),
        on_start=s.controller.start, on_stop=s.controller.stop,
        on_latched=s.controller.latched, pass_through=lambda missing: None,
    )
    machine.key_event(LCTRL, True)
    machine.key_event(D, True)
    now[0] = 0.3
    timers.pop()()
    s.devices.speak(0.5)
    machine.key_event(D, False)
    machine.key_event(LCTRL, False)
    assert [state for state, _t, _s in s.overlay.states] == ["listening", "transcribing", "inserted"]
    assert s.clipboard.text == "Hallo."


class _NoCancel:
    def cancel(self):
        pass


def test_latched_diktat_shows_tap_hint():
    s = Setup(ok())
    s.controller.start()
    s.controller.latched()
    assert s.overlay.states[-1] == ("listening", "Hört zu", "Ctrl+D antippen zum Einfügen")


def test_chosen_device_by_id():
    s = Setup(ok(), DeviceChoice("{jabra}", "Headset (Jabra) alt"), endpoints={"{jabra}": "Headset (Jabra)"})
    s.controller.start()
    assert s.devices.opened == [2]
    assert s.notes == [] and s.refreshes == 0


def test_unplugged_headset_falls_back_to_windows_default_with_hint():
    s = Setup(ok(), DeviceChoice("{jabra}", "Headset (Jabra)"), inputs=[SdInput(1, "Mikrofon (Webcam)")])
    s.controller.start()
    assert s.devices.opened == [1]
    hint = "Diktat-Mikrofon „Headset (Jabra)“ fehlt, nutze Windows-Standard."
    assert s.overlay.states == [("listening", "Hört zu", hint)]
    assert s.notes == [hint]  # tray hint
    assert s.refreshes == 1  # ID cache refreshed for the next Diktat
    s.controller.stop()
    s.controller.start()
    assert s.notes == [hint]  # not repeated for every Diktat
    assert WINDOWS_DEFAULT in s.overlay.states[-1][2]


def test_checked_again_at_every_start():
    s = Setup(ok(), DeviceChoice(None, "Headset (Jabra)"))
    s.controller.start()
    s.controller.stop()
    s.devices.inputs_list = [SdInput(1, "Mikrofon (Webcam)")]  # unplugged between two Diktate
    s.controller.start()
    assert s.devices.opened == [2, 1]


def test_no_microphone_shows_error():
    s = Setup(ok(), inputs=[])
    s.devices.default = None
    s.controller.start()
    assert s.overlay.states == [("error", "Nicht eingefügt", "Kein Mikrofon gefunden.")]
    s.controller.stop()  # nothing recorded, nothing sent
    assert s.requests == []


@pytest.mark.parametrize(
    "handler, message",
    [
        (lambda request: httpx.Response(503, json={"detail": "x"}), "Spracherkennung nicht erreichbar"),
        (lambda request: httpx.Response(502, json={"detail": "x"}), "Spracherkennung fehlgeschlagen"),
        (lambda request: (_ for _ in ()).throw(httpx.ConnectError("refused", request=request)),
         "Engine nicht erreichbar"),
        (ok("   "), "Kein Text erkannt"),
    ],
)
def test_engine_errors_end_in_error_state(handler, message):
    s = Setup(handler)
    s.controller.start()
    s.devices.speak()
    s.controller.stop()
    assert s.overlay.states[-1] == ("error", "Nicht eingefügt", message)
    assert s.keyboard.sent == []  # nothing inserted


def test_previous_result_does_not_cover_a_new_listening_overlay():
    s = Setup(lambda request: httpx.Response(503))
    pending = []
    s.controller._work = type("Deferred", (), {"submit": lambda self, job: pending.append(job)})()
    s.controller.start()
    s.devices.speak()
    s.controller.stop()
    s.controller.start()  # next Diktat starts while the first is transcribed
    pending.pop()()
    assert s.overlay.states[-1][0] == "listening"
    assert s.notes == ["Diktat nicht eingefügt: Spracherkennung nicht erreichbar"]


def test_diktat_writes_no_file(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    real_open, real_os_open = builtins.open, os.open
    writes = []

    def guarded_open(file, mode="r", *args, **kwargs):
        if any(flag in mode for flag in "wax+"):
            writes.append(file)
        return real_open(file, mode, *args, **kwargs)

    def guarded_os_open(path, flags, *args, **kwargs):
        if flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT):
            writes.append(path)
        return real_os_open(path, flags, *args, **kwargs)

    s = Setup(ok())
    monkeypatch.setattr(builtins, "open", guarded_open)
    monkeypatch.setattr(os, "open", guarded_os_open)
    s.controller.start()
    s.devices.speak(2.0)
    s.controller.stop()
    monkeypatch.undo()
    assert s.overlay.states[-1][0] == "inserted"
    assert writes == []
    assert list(tmp_path.iterdir()) == []
