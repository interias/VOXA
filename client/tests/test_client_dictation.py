"""Diktat flow with mocked hook, mocked recording, fake engine and fake insert."""

from __future__ import annotations

import builtins
import os

import httpx
import pytest

from voxa_client.audio import WINDOWS_DEFAULT, EndpointDirectory, InputDevice, Recorder, SdInput
from voxa_client.dictation import DISCARDED, DictationController, InlineWorker
from voxa_client.engine import EngineClient
from voxa_client.engine_status import EngineStatus
from voxa_client.hotkey import HotkeyMachine, parse_hotkey
from voxa_client.inject import WINDOW_CHANGED, Inserter
from voxa_client.overlay import (
    error_content,
    inserted_content,
    listening_content,
    microphone_lost_content,
    transcribing_content,
)
from voxa_client.settings import DeviceChoice

LCTRL, D = 0xA2, 0x44


class FakeStream:
    """Like sounddevice: stop() and close() never raise (ignore_errors=True)."""

    active = True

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
        self.stream = None

    def inputs(self, refresh=True):
        return self.inputs_list, self.default

    def open(self, index, callback):
        self.opened.append(index)
        self.callback = callback
        self.stream = FakeStream()
        return self.stream, 16000

    def speak(self, seconds=0.5):
        self.callback(b"\x00\x10" * int(16000 * seconds))

    def unplug(self, stream_stops):
        """The device is gone: no more callbacks; PortAudio may also mark the stream inactive."""
        self.callback = None
        if stream_stops:
            self.stream.active = False


class FakeOverlay:
    def __init__(self):
        self.shown: list = []

    def listening(self, hotkey, latched, hint):
        self.shown.append(listening_content(hotkey, latched, hint))

    def transcribing(self, seconds):
        self.shown.append(transcribing_content(seconds))

    def microphone_lost(self):
        self.shown.append(microphone_lost_content())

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
        self.while_held = None  # runs once while a modifier is still down

    def send(self, events):
        self.sent.append(list(events))

    def modifiers_down(self):
        if self.while_held is not None:
            action, self.while_held = self.while_held, None
            action()
            return True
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
        self.window = 0x1001  # HWND of the foreground window
        self.now = 0.0
        self.timers: list = []
        self.lost = 0

        def record(request):
            self.requests.append(request)
            return handler(request)

        self.engine = EngineClient("http://engine:8080", transport=httpx.MockTransport(record))
        self.directory = EndpointDirectory(lambda: [InputDevice(key, name) for key, name in (endpoints or {}).items()])
        self.directory.refresh()
        self.refreshes = 0
        self.directory.refresh_in_background = self._count_refresh
        self.controller = DictationController(
            recorder=Recorder(self.devices, clock=lambda: self.now),
            devices=self.devices,
            directory=self.directory,
            engine=lambda: self.engine,
            inserter=Inserter(self.keyboard, self.clipboard, sleep=lambda s: None, modifier_timeout=1.0),
            overlay=self.overlay,
            foreground=lambda: ("OUTLOOK.EXE", "Posteingang - Outlook"),
            microphone=lambda: self.choice,
            hotkey_text=lambda: "Ctrl+D",
            window=lambda: self.window,
            on_microphone_lost=self._count_lost,
            schedule=lambda delay, callback: self.timers.append(callback) or _NoCancel(),
            notify=self.notes.append,
            audio_worker=InlineWorker(),
            insert_worker=InlineWorker(),
        )

    def _count_refresh(self):
        self.refreshes += 1

    def _count_lost(self):
        self.lost += 1

    def wait(self, seconds, step=0.25):
        """Let time pass; the watch timer fires like threading.Timer."""
        for _ in range(round(seconds / step)):
            self.now += step
            due, self.timers = self.timers, []
            for callback in due:
                callback()


def ok(text="Das ist ein Diktat."):
    return lambda request: httpx.Response(200, json={"text": text, "language": "de", "elapsed_ms": 150})


def test_full_diktat_inserts_text_and_shows_states():
    s = Setup(ok())
    s.controller.start()
    assert s.devices.opened == [1]  # Windows-Standard
    s.devices.speak(1.2)
    s.controller.stop()
    assert s.overlay.states == [
        ("listening", "Hört zu", "Strg+D loslassen zum Einfügen"),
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
    assert s.overlay.states[-1] == ("listening", "Hört zu", "Strg+D antippen zum Einfügen")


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


def defer_transcription(s):
    pending = []
    s.controller._work = type("Deferred", (), {"submit": lambda self, job: pending.append(job)})()
    return pending


@pytest.mark.parametrize("switched", [True, False])
def test_text_goes_only_into_the_window_the_diktat_started_in(switched):
    s = Setup(ok())
    s.clipboard.text = "vorher"
    s.controller.start()
    s.devices.speak()
    if switched:
        s.window = 0x2002  # the user went to another window meanwhile
    s.controller.stop()
    if switched:
        assert s.overlay.states[-1] == ("error", "Nicht eingefügt", WINDOW_CHANGED)
        assert s.keyboard.sent == []  # no Ctrl+V into the wrong window
        assert s.clipboard.text == "Das ist ein Diktat."  # stays there, not restored
    else:
        assert s.overlay.states[-1][0] == "inserted"
        assert s.keyboard.sent[-1][1] == (0x56, True)


def test_window_is_taken_when_the_diktat_starts():
    s = Setup(ok())
    pending = defer_transcription(s)
    s.controller.start()
    s.devices.speak()
    s.controller.stop()
    s.window = 0x2002
    s.controller.start()  # the next Diktat in another window does not change the first one's target
    s.window = 0x1001
    pending.pop()()
    assert s.keyboard.sent[-1][1] == (0x56, True)


@pytest.mark.parametrize("locked", [True, False])
def test_lock_discards_the_running_diktat(locked):
    s = Setup(ok())
    s.controller.start()
    s.devices.speak()
    if locked:
        s.controller.discard()
    s.controller.stop()
    if locked:
        assert s.overlay.states[-1] == ("error", "Nicht eingefügt", DISCARDED)
        assert s.requests == [] and s.keyboard.sent == [] and s.clipboard.text is None
    else:
        assert s.overlay.states[-1][0] == "inserted"


@pytest.mark.parametrize("text, done", [("Das ist ein Diktat.", "inserted"), ("   ", "error")])
@pytest.mark.parametrize("locked", [True, False])
def test_lock_discards_a_diktat_still_being_transcribed(locked, text, done):
    s = Setup(ok(text))
    pending = defer_transcription(s)
    s.controller.start()
    s.devices.speak()
    s.controller.stop()
    if locked:
        s.controller.discard()
    pending.pop()()
    if locked:  # also when nothing was recognised: the lock is the reason the user sees
        assert s.overlay.states[-1] == ("error", "Nicht eingefügt", DISCARDED)
        assert s.keyboard.sent == [] and s.clipboard.text is None
    else:
        assert s.overlay.states[-1][0] == done


@pytest.mark.parametrize("discarded", [True, False])
def test_unlock_repeats_the_discard_message_once(discarded):
    s = Setup(ok())
    s.controller.start()
    if discarded:
        s.controller.discard()
    shown = len(s.overlay.shown)
    s.controller.resumed()
    s.controller.resumed()
    expected = [("error", "Nicht eingefügt", DISCARDED)] if discarded else []
    assert s.overlay.states[shown:] == expected


def test_unlock_before_the_engine_answers_does_not_repeat_the_message_later():
    s = Setup(ok())
    pending = defer_transcription(s)
    s.controller.start()
    s.devices.speak()
    s.controller.stop()
    s.controller.discard()
    s.controller.resumed()  # back at the desktop before the engine answers
    pending.pop()()
    assert s.overlay.states[-1] == ("error", "Nicht eingefügt", DISCARDED)
    shown = len(s.overlay.shown)
    s.controller.discard()  # a later lock without a Diktat
    s.controller.resumed()
    assert s.overlay.states[shown:] == []


def test_after_a_lock_the_next_hold_dictates_normally():
    """Ctrl+D held, Win+L (key-ups lost), unlock, Ctrl+D held again."""
    s = Setup(ok("Hallo."))
    timers = []
    machine = HotkeyMachine(
        parse_hotkey("Ctrl+D"), clock=lambda: 0.0,
        schedule=lambda delay, callback: timers.append(callback) or _NoCancel(),
        on_start=s.controller.start, on_stop=s.controller.stop,
        on_latched=s.controller.latched, pass_through=lambda missing: None,
    )
    machine.key_event(LCTRL, True)
    machine.key_event(D, True)
    timers.pop()()
    s.devices.speak(0.5)
    machine.reset()  # what the client does on the lock event
    s.controller.discard()
    s.controller.resumed()
    assert s.requests == [] and s.clipboard.text is None
    machine.key_event(LCTRL, True)
    machine.key_event(D, True)
    timers.pop()()
    assert s.overlay.states[-1][:2] == ("listening", "Hört zu")
    s.devices.speak(0.5)
    machine.key_event(D, False)
    machine.key_event(LCTRL, False)
    assert s.overlay.states[-1][0] == "inserted" and s.clipboard.text == "Hallo."


@pytest.mark.parametrize("stream_stops", [True, False])
def test_unplugged_microphone_ends_the_diktat_and_inserts_what_was_recorded(stream_stops):
    s = Setup(ok())
    s.controller.start()
    s.controller.latched()  # a latched Diktat is never released: the watch alone must end it
    s.devices.speak(1.0)
    s.devices.unplug(stream_stops)
    s.wait(1.5)
    assert s.overlay.states[2:] == [
        ("transcribing", "Mikrofon getrennt", "Das bisher Gesprochene wird eingefügt"),
        ("inserted", "Eingefügt", "OUTLOOK · 4 Wörter"),
    ]
    assert s.lost == 1  # the hotkey machine forgets the Diktat
    assert len(s.requests) == 1 and len(s.requests[0].content) > 32000  # 1 s of audio went out
    s.controller.stop()  # a later release changes nothing
    assert len(s.requests) == 1 and s.overlay.states[-1][0] == "inserted"
    s.controller.start()  # the next Diktat opens the microphone again
    assert s.overlay.states[-1][0] == "listening"


def test_microphone_that_keeps_delivering_is_not_cut_off():
    s = Setup(ok())
    s.controller.start()
    for _ in range(40):  # 10 s of audio arriving in blocks
        s.devices.speak(0.25)
        s.wait(0.25)
    assert [state for state, _t, _s in s.overlay.states] == ["listening"]
    assert s.lost == 0 and s.requests == []
    s.controller.stop()
    assert s.overlay.states[-1][0] == "inserted"


def test_unplugged_microphone_keeps_the_window_rule():
    s = Setup(ok())
    s.controller.start()
    s.devices.speak(1.0)
    s.window = 0x2002
    s.devices.unplug(True)
    s.wait(0.5)
    assert s.overlay.states[-1] == ("error", "Nicht eingefügt", WINDOW_CHANGED)
    assert s.keyboard.sent == []


@pytest.mark.parametrize("stream_stops, seconds", [(True, 0.5), (False, 3.5)])
def test_unplugged_microphone_without_audio_sends_nothing(stream_stops, seconds):
    s = Setup(ok())
    s.controller.start()
    s.devices.unplug(stream_stops)
    s.wait(seconds)
    assert s.overlay.states == [
        ("listening", "Hört zu", "Strg+D loslassen zum Einfügen"),
        ("error", "Nicht eingefügt", "Mikrofon getrennt"),
    ]
    assert s.requests == [] and s.lost == 1


def test_slow_first_audio_is_not_taken_for_an_unplugged_microphone():
    """A Bluetooth headset may need a moment before the first block arrives."""
    s = Setup(ok())
    s.controller.start()
    s.wait(2.5)
    assert [state for state, _t, _s in s.overlay.states] == ["listening"]
    s.devices.speak(0.5)
    s.wait(0.75)
    assert s.lost == 0


def test_after_microphone_loss_the_held_hotkey_neither_stops_nor_starts():
    """Ctrl+D held, headset unplugged, Ctrl+D released, held again."""
    s = Setup(ok("Hallo."))
    timers = []
    machine = HotkeyMachine(
        parse_hotkey("Ctrl+D"), clock=lambda: 0.0,
        schedule=lambda delay, callback: timers.append(callback) or _NoCancel(),
        on_start=s.controller.start, on_stop=s.controller.stop,
        on_latched=s.controller.latched, pass_through=lambda missing: None,
    )
    s.controller._on_microphone_lost = machine.abandon
    machine.key_event(LCTRL, True)
    machine.key_event(D, True)
    timers.pop()()
    s.devices.speak(0.5)
    s.devices.unplug(True)
    s.wait(0.5)
    assert s.overlay.states[-1][0] == "inserted"
    shown = len(s.overlay.shown)
    assert machine.key_event(D, True) is True  # autorepeat still swallowed
    assert machine.key_event(D, False) is True
    machine.key_event(LCTRL, False)
    assert len(s.overlay.shown) == shown and len(s.requests) == 1
    machine.key_event(LCTRL, True)
    machine.key_event(D, True)
    timers.pop()()
    assert s.overlay.states[-1][0] == "listening"


@pytest.mark.parametrize("locked", [True, False])
def test_lock_while_the_insert_waits_for_released_modifiers_leaves_no_text(locked):
    s = Setup(ok())
    s.controller.start()
    s.devices.speak()
    s.keyboard.while_held = s.controller.discard if locked else (lambda: None)
    s.controller.stop()
    if locked:
        assert s.overlay.states[-1] == ("error", "Nicht eingefügt", DISCARDED)
        assert s.clipboard.text is None and s.keyboard.sent == []  # not even on the clipboard
    else:
        assert s.overlay.states[-1][0] == "inserted"


# -- engine not reachable at the start of a Diktat ------------------------------


def engine_status_for(s, changes):
    status = EngineStatus(lambda: s.engine, lambda reachable, previous: changes.append(reachable),
                          run=lambda job: job(), schedule=lambda delay, callback: _NoCancel())
    s.controller._engine_ready = status.ready
    return status


def down(request):
    raise httpx.ConnectError("down", request=request)


def test_engine_known_unreachable_opens_no_microphone_and_shows_the_error_at_once():
    s = Setup(down)
    status = engine_status_for(s, [])
    status.restart()
    assert status.reachable is False
    s.requests.clear()
    timers = []
    machine = HotkeyMachine(
        parse_hotkey("Ctrl+D"), clock=lambda: 0.0,
        schedule=lambda delay, callback: timers.append(callback) or _NoCancel(),
        on_start=s.controller.start, on_stop=s.controller.stop,
        on_latched=s.controller.latched, pass_through=lambda missing: None,
    )
    s.controller._on_engine_unreachable = machine.abandon
    machine.key_event(LCTRL, True)
    machine.key_event(D, True)
    timers.pop()()
    assert s.devices.opened == []  # nobody speaks in vain
    assert s.overlay.states == [("error", "Nicht eingefügt", "Engine nicht erreichbar")]
    assert [request.url.path for request in s.requests] == ["/api/health"]  # checked once more
    machine.key_event(D, False)
    machine.key_event(LCTRL, False)
    assert len(s.overlay.shown) == 1 and machine.state.name == "IDLE"
    assert [request.url.path for request in s.requests] == ["/api/health"]  # no Diktat sent


def test_engine_known_reachable_starts_without_a_check():
    s = Setup(ok())
    status = engine_status_for(s, [])
    status.restart()
    assert status.reachable is True
    s.requests.clear()
    s.controller.start()
    assert s.devices.opened == [1]
    assert s.requests == []  # no delay: the last known state is enough
    assert s.overlay.states[-1][0] == "listening"


def test_engine_back_again_is_found_by_the_check_at_the_start():
    s = Setup(down)
    changes: list = []
    status = engine_status_for(s, changes)
    status.restart()
    s.engine = EngineClient("http://engine:8080", transport=httpx.MockTransport(ok()))
    s.controller.start()
    assert s.devices.opened == [1]
    assert s.overlay.states[-1][0] == "listening"
    assert changes == [False, True]

