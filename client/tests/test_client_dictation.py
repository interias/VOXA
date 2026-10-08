"""Diktat flow with mocked hook, mocked recording, fake engine and fake insert."""

from __future__ import annotations

import builtins
import os

import httpx
import pytest

from voxa_client.audio import (
    WINDOWS_DEFAULT,
    AudioError,
    EndpointDirectory,
    InputDevice,
    Recorder,
    SdInput,
)
from voxa_client.dictation import DISCARDED, DictationController, InlineWorker
from voxa_client.engine import EngineClient
from voxa_client.engine_status import EngineStatus
from voxa_client.hotkey import HotkeyMachine, parse_hotkey
from voxa_client.inject import ADMIN_WINDOW, WINDOW_CHANGED, Inserter
from voxa_client.overlay import (
    cancelled_content,
    copied_content,
    error_content,
    inserted_content,
    listening_content,
    microphone_lost_content,
    nothing_heard_content,
    transcribing_content,
)
from voxa_client.settings import DeviceChoice

LCTRL, D, ESC = 0xA2, 0x44, 0x1B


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
        self.refreshed: list[bool] = []  # refresh flag of every inputs() call
        self.callback = None
        self.stream = None

    def inputs(self, refresh=True):
        self.refreshed.append(refresh)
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

    def inserted(self, app, words, replaced=False):
        self.shown.append(inserted_content(app, words, replaced))

    def copied(self, words):
        self.shown.append(copied_content(words))

    def cancelled(self):
        self.shown.append(cancelled_content())

    def nothing_heard(self):
        self.shown.append(nothing_heard_content())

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
        self.other = False  # holds an image or files instead of text

    def get_text(self):
        return self.text

    def has_data(self):
        return self.text is not None or self.other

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
        self.elevated = False  # the foreground window runs as administrator
        self.retry_changes = 0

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
            inserter=Inserter(self.keyboard, self.clipboard, sleep=lambda s: None, modifier_timeout=1.0,
                              elevated=lambda: self.elevated),
            overlay=self.overlay,
            foreground=lambda: ("OUTLOOK.EXE", "Posteingang - Outlook"),
            microphone=lambda: self.choice,
            hotkey_text=lambda: "Ctrl+D",
            window=lambda: self.window,
            on_microphone_lost=self._count_lost,
            on_retry_changed=self._count_retry_change,
            schedule=lambda delay, callback: self.timers.append(callback) or _NoCancel(),
            notify=self.notes.append,
            audio_worker=InlineWorker(),
            insert_worker=InlineWorker(),
        )

    def _count_refresh(self):
        self.refreshes += 1

    def _count_lost(self):
        self.lost += 1

    def _count_retry_change(self):
        self.retry_changes += 1

    def machine(self):
        """Hotkey machine wired like the app, with Esc; `press` holds Ctrl+D past 300 ms."""
        timers = []
        machine = HotkeyMachine(
            parse_hotkey("Ctrl+D"), clock=lambda: 0.0,
            schedule=lambda delay, callback: timers.append(callback) or _NoCancel(),
            on_start=self.controller.start, on_stop=self.controller.stop,
            on_latched=self.controller.latched, on_cancel=self.controller.cancel,
            busy=self.controller.busy, pass_through=lambda missing: None,
        )

        def press():
            machine.key_event(LCTRL, True)
            machine.key_event(D, True)
            timers.pop()()

        def release():
            machine.key_event(D, False)
            machine.key_event(LCTRL, False)

        return machine, press, release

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
        ("transcribing", "Transkribiert", "Aufnahme 0:01 · Wartezeit 0:00"),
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
    status = EngineStatus(lambda: s.engine, lambda reachable, previous, *_: changes.append(reachable),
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


# -- Esc ------------------------------------------------------------------------


@pytest.mark.parametrize("escape", [True, False])
def test_escape_during_the_diktat_sends_nothing(escape):
    s = Setup(ok())
    machine, press, release = s.machine()
    press()
    s.devices.speak(1.0)
    if escape:
        assert machine.key_event(ESC, True) is True
        assert machine.key_event(ESC, False) is True
    release()
    if escape:
        assert s.overlay.states[-1] == ("notice", "Diktat verworfen", "Mit Esc abgebrochen")
        assert s.requests == [] and s.clipboard.text is None and s.keyboard.sent == []
        assert not s.controller.busy()
        assert machine.key_event(ESC, True) is False  # now Esc belongs to the application again
    else:
        assert s.overlay.states[-1][0] == "inserted"
    press()  # the next Diktat runs as usual
    s.devices.speak(1.0)
    release()
    assert s.overlay.states[-1][0] == "inserted"


@pytest.mark.parametrize("escape", [True, False])
def test_escape_while_the_engine_transcribes_drops_the_result(escape):
    s = Setup(ok())
    pending = defer_transcription(s)
    machine, press, release = s.machine()
    press()
    s.devices.speak(1.0)
    release()
    assert s.controller.busy()  # transcribing: Esc is still ours
    if escape:
        assert machine.key_event(ESC, True) is True
        machine.key_event(ESC, False)
        assert not s.controller.busy()  # the old transcription no longer counts
    pending.pop()()
    if escape:
        assert s.overlay.states[-1] == ("notice", "Diktat verworfen", "Mit Esc abgebrochen")
        assert s.keyboard.sent == [] and s.clipboard.text is None
        assert DISCARDED not in [subtitle for _state, _title, subtitle in s.overlay.states]
    else:
        assert s.overlay.states[-1][0] == "inserted"
    assert not s.controller.busy()


def test_escape_while_the_engine_fails_keeps_nothing_and_shows_no_error():
    s = Setup(failing(503))
    pending = defer_transcription(s)
    machine, press, release = s.machine()
    press()
    s.devices.speak(1.0)
    release()
    machine.key_event(ESC, True)
    machine.key_event(ESC, False)
    pending.pop()()
    assert s.overlay.states[-1] == ("notice", "Diktat verworfen", "Mit Esc abgebrochen")
    assert not s.controller.can_retry and s.retry_changes == 0


def test_busy_only_while_recording_or_transcribing():
    s = Setup(ok())
    pending = defer_transcription(s)
    assert not s.controller.busy()
    s.controller.start()
    assert s.controller.busy()
    s.devices.speak()
    s.controller.stop()
    assert s.controller.busy()
    pending.pop()()
    assert not s.controller.busy()


# -- keep the recording when the engine fails, send it again ---------------------


def failing(status=None, exc=None):
    def handler(request):
        if exc is not None:
            raise exc(request)
        return httpx.Response(status, json={"detail": "x"})
    return handler


RETRYABLE = [
    failing(exc=lambda request: httpx.ConnectError("refused", request=request)),
    failing(exc=lambda request: httpx.ReadTimeout("slow", request=request)),
    failing(500), failing(502), failing(503), failing(504),
]


def sent_audio(request):
    """The WAV part of a multipart request (the boundary differs per request)."""
    return request.content.split(b"\r\n\r\n", 1)[1].rsplit(b"\r\n--", 1)[0]


def switch_engine(s, handler):
    s.engine = EngineClient("http://engine:8080", transport=httpx.MockTransport(
        lambda request: s.requests.append(request) or handler(request)
    ))


@pytest.mark.parametrize("handler", RETRYABLE)
def test_failed_diktat_can_be_sent_again_and_lands_on_the_clipboard_only(handler):
    s = Setup(handler)
    s.controller.start()
    s.devices.speak(1.0)
    s.controller.stop()
    assert s.overlay.states[-1][0] == "error"
    assert s.controller.can_retry and s.retry_changes == 1
    sent = sent_audio(s.requests[-1])
    switch_engine(s, ok("Jetzt geht es."))
    s.window = 0x2002  # another window is in front now; it does not matter
    s.controller.retry()
    assert sent_audio(s.requests[-1]) == sent  # the same recording went out again
    assert s.clipboard.text == "Jetzt geht es."
    assert s.keyboard.sent == []  # no Ctrl+V: the start window no longer counts
    assert s.overlay.states[-2][0] == "transcribing"
    assert s.overlay.states[-1] == ("inserted", "In der Zwischenablage", "3 Wörter")
    assert not s.controller.can_retry and s.retry_changes == 2  # expired after success
    shown = len(s.requests)
    s.controller.retry()  # nothing left to send
    assert len(s.requests) == shown


@pytest.mark.parametrize("handler", [failing(400), failing(422), ok("   ")])
def test_diktat_the_engine_refused_is_not_kept(handler):
    s = Setup(handler)
    s.controller.start()
    s.devices.speak(1.0)
    s.controller.stop()
    assert s.overlay.states[-1][0] == "error"
    assert not s.controller.can_retry and s.retry_changes == 0


def test_kept_recording_expires_with_the_next_diktat():
    s = Setup(failing(503))
    s.controller.start()
    s.devices.speak(1.0)
    s.controller.stop()
    assert s.controller.can_retry
    s.controller.start()
    assert not s.controller.can_retry and s.retry_changes == 2


def test_engine_known_unreachable_keeps_the_recording_for_later():
    """No recording at the start (engine away), so the last failed one stays."""
    s = Setup(failing(503))
    s.controller.start()
    s.devices.speak(1.0)
    s.controller.stop()
    s.controller._engine_ready = lambda: False
    s.controller.start()
    assert s.overlay.states[-1] == ("error", "Nicht eingefügt", "Engine nicht erreichbar")
    assert s.controller.can_retry


def test_a_diktat_failing_after_the_next_one_started_is_not_kept():
    s = Setup(failing(503))
    pending = defer_transcription(s)
    s.controller.start()
    s.devices.speak(1.0)
    s.controller.stop()
    s.controller.start()  # the next Diktat started before the engine answered
    pending.pop()()
    assert not s.controller.can_retry


@pytest.mark.parametrize("second, kept", [(failing(503), True), (failing(400), False)])
def test_failed_retry_keeps_the_recording_only_while_retrying_can_help(second, kept):
    s = Setup(failing(503))
    s.controller.start()
    s.devices.speak(1.0)
    s.controller.stop()
    switch_engine(s, second)
    s.controller.retry()
    assert s.overlay.states[-1][0] == "error"
    assert s.controller.can_retry is kept
    assert s.clipboard.text is None


def test_kept_recording_is_never_written_to_disk(tmp_path, monkeypatch):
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

    s = Setup(failing(503))
    monkeypatch.setattr(builtins, "open", guarded_open)
    monkeypatch.setattr(os, "open", guarded_os_open)
    s.controller.start()
    s.devices.speak(2.0)
    s.controller.stop()
    assert s.controller.can_retry
    switch_engine(s, ok())
    s.controller.retry()
    monkeypatch.undo()
    assert s.overlay.states[-1][1] == "In der Zwischenablage"
    assert writes == []
    assert list(tmp_path.iterdir()) == []


# -- nothing heard ----------------------------------------------------------------


@pytest.mark.parametrize("pcm, sent", [
    (b"\x00\x10" * 8000, True),  # 0.5 s of speech
    (b"\x00\x10" * 6400, False),  # 0.4 s: too short
    (b"\x00\x00" * 32000, False),  # 2 s of silence
], ids=["speech", "short", "silence"])
def test_too_short_or_too_quiet_goes_nowhere(pcm, sent):
    s = Setup(ok())
    s.controller.start()
    s.devices.callback(pcm)
    s.controller.stop()
    if sent:
        assert len(s.requests) == 1 and s.overlay.states[-1][0] == "inserted"
    else:
        assert s.requests == [] and s.keyboard.sent == []
        assert s.overlay.states[-1] == ("notice", "Nichts gehört", "Zu kurz oder zu leise – nichts gesendet")
        assert not s.controller.busy() and not s.controller.can_retry


def test_unplugged_microphone_with_only_silence_sends_nothing():
    s = Setup(ok())
    s.controller.start()
    s.devices.callback(b"\x00\x00" * 16000)
    s.devices.unplug(True)
    s.wait(0.5)
    assert s.overlay.states[-1] == ("error", "Nicht eingefügt", "Mikrofon getrennt")
    assert s.requests == []


# -- device list ------------------------------------------------------------------


def test_device_list_is_not_read_again_for_every_diktat():
    s = Setup(ok())
    for _ in range(3):
        s.controller.start()
        s.devices.speak()
        s.controller.stop()
    assert s.devices.refreshed == [False, False, False]


class PluggedLater(FakeDevices):
    """The chosen headset only shows up once PortAudio reads the device list again."""

    def inputs(self, refresh=True):
        if refresh:
            self.inputs_list = [*self.inputs_list, SdInput(2, "Headset (Jabra)")]
        return super().inputs(refresh)


def test_missing_chosen_device_reads_the_device_list_again():
    s = Setup(ok(), DeviceChoice(None, "Headset (Jabra)"))
    s.devices = PluggedLater([SdInput(1, "Mikrofon (Webcam)")])
    s.controller._devices = s.devices
    s.controller._recorder = Recorder(s.devices)
    s.controller.start()
    assert s.devices.refreshed == [False, True]
    assert s.devices.opened == [2] and s.notes == []  # found, no fallback hint


def test_device_that_fails_to_open_is_tried_again_with_a_fresh_list():
    s = Setup(ok())
    real_open = s.devices.open
    failures = [AudioError("Diktat-Mikrofon lässt sich nicht öffnen: x")]

    def open_once_failing(index, callback):
        if failures:
            raise failures.pop()
        return real_open(index, callback)

    s.devices.open = open_once_failing
    s.controller.start()
    assert s.devices.refreshed == [False, True]
    assert s.overlay.states[-1][0] == "listening"


def test_device_error_reads_the_list_again_at_the_next_start():
    s = Setup(ok())
    s.devices.open = lambda index, callback: (_ for _ in ()).throw(AudioError("kaputt"))
    s.controller.start()
    assert s.overlay.states[-1] == ("error", "Nicht eingefügt", "kaputt")
    assert s.devices.refreshed == [False, True]
    s.devices.refreshed.clear()
    s.controller.start()
    assert s.devices.refreshed == [True]  # no second try with the stale list


def test_lost_microphone_reads_the_list_again_at_the_next_start():
    s = Setup(ok())
    s.controller.start()
    s.devices.speak(1.0)
    s.devices.unplug(True)
    s.wait(0.5)
    s.devices.refreshed.clear()
    s.controller.start()
    assert s.devices.refreshed == [True]


@pytest.mark.parametrize("recording", [True, False])
def test_settings_read_the_device_list_but_never_during_a_recording(recording):
    s = Setup(ok())
    if recording:
        s.controller.start()
    s.devices.refreshed.clear()
    listed = s.controller.device_list()
    assert [device.name for device in listed] == ["Mikrofon (Webcam)", "Headset (Jabra)"]
    assert listed[0].is_default  # index 1 is the Windows-Standard of the fake
    assert s.devices.refreshed == ([False] if recording else [True])
    if recording:
        assert s.devices.stream.active and s.controller.busy()  # the recording goes on
        s.devices.speak()
        s.controller.stop()
        assert s.overlay.states[-1][0] == "inserted"
        s.devices.refreshed.clear()
        s.controller.start()
        assert s.devices.refreshed == [True]  # re-initialised at the next start instead
    else:
        s.controller.start()
        assert s.devices.refreshed == [True, False]  # fresh: the start uses the list as read


# -- admin window, clipboard without text -------------------------------------------


@pytest.mark.parametrize("elevated", [True, False])
def test_admin_window_leaves_the_text_on_the_clipboard(elevated):
    s = Setup(ok())
    s.elevated = elevated
    s.controller.start()
    s.devices.speak()
    s.controller.stop()
    if elevated:
        assert s.overlay.states[-1] == ("error", "Nicht eingefügt", ADMIN_WINDOW)
        assert s.keyboard.sent == [] and s.clipboard.text == "Das ist ein Diktat."
        assert not s.controller.can_retry  # the engine worked; nothing to send again
    else:
        assert s.overlay.states[-1][0] == "inserted"


@pytest.mark.parametrize("before, hint", [("image", True), ("empty", False), ("text", False)])
def test_overwritten_clipboard_without_text_is_mentioned(before, hint):
    s = Setup(ok())
    s.clipboard.other = before == "image"
    s.clipboard.text = "vorher" if before == "text" else None
    s.controller.start()
    s.devices.speak()
    s.controller.stop()
    state, _title, subtitle = s.overlay.states[-1]
    assert state == "inserted"
    assert ("Zwischenablage überschrieben" in subtitle) is hint


# -- Esc: no gap between release and insert, nothing to discard after Ctrl+V ---------


class SerialInline:
    """Like SerialWorker without a thread: a job submitted by a running job runs after it."""

    def __init__(self):
        self.jobs, self.running = [], False

    def submit(self, job):
        self.jobs.append(job)
        if self.running:
            return
        self.running = True
        try:
            while self.jobs:
                self.jobs.pop(0)()
        finally:
            self.running = False


class SlowClosingRecorder(Recorder):
    """Like PortAudio: the stream is gone at once, closing the device takes a while."""

    while_closing = None

    def stop(self):
        stream, self._stream = self._stream, None
        if self.while_closing is not None:
            self.while_closing()
        self._stream = stream
        return super().stop()


@pytest.mark.parametrize("escape", [True, False])
def test_escape_while_the_microphone_closes_still_discards(escape):
    s = Setup(ok())
    s.controller._audio = SerialInline()  # Esc queues behind the running stop
    pending = defer_transcription(s)  # the engine answers after the Esc
    recorder = SlowClosingRecorder(s.devices)
    s.controller._recorder = recorder
    busy_while_closing = []
    machine, press, release = s.machine()

    def closing():
        busy_while_closing.append(s.controller.busy())
        if escape:
            busy_while_closing.append(machine.key_event(ESC, True))
            machine.key_event(ESC, False)

    recorder.while_closing = closing
    press()
    s.devices.speak(1.0)
    release()
    pending.pop()()
    assert busy_while_closing[0] is True  # released, not yet sent: Esc is still ours
    if escape:
        assert busy_while_closing[1] is True  # swallowed
        assert s.keyboard.sent == [] and s.clipboard.text is None
        assert s.overlay.states[-1][1] == "Diktat verworfen"
    else:
        assert s.overlay.states[-1][0] == "inserted"
    assert not s.controller.busy() and s.controller._pending == {}


@pytest.mark.parametrize("pcm", [b"\x00\x00" * 32000, b"\x00\x10" * 4000], ids=["silent", "short"])
def test_nothing_heard_leaves_nothing_pending(pcm):
    s = Setup(ok())
    machine, press, release = s.machine()
    press()
    s.devices.callback(pcm)
    release()
    assert s.overlay.states[-1][1] == "Nichts gehört"
    assert not s.controller.busy()
    assert machine.key_event(ESC, True) is False


def test_escape_after_ctrl_v_reaches_the_application_and_the_text_stays():
    s = Setup(ok())
    s.controller._audio = SerialInline()
    s.clipboard.text = "vorher"  # restored after the paste: the insert waits for that
    machine, press, release = s.machine()
    after_paste = []
    sequence = s.clipboard.sequence

    def escape_while_restoring():
        if s.keyboard.sent:  # Ctrl+V is out, the clipboard is about to be restored
            after_paste.append(s.controller.busy())
            after_paste.append(machine.key_event(ESC, True))
            machine.key_event(ESC, False)
        return sequence()

    s.clipboard.sequence = escape_while_restoring
    press()
    s.devices.speak(1.0)
    release()
    assert after_paste == [False, False]  # the Diktat is done; Esc goes to the application
    assert s.overlay.states[-1][0] == "inserted"
    assert "Diktat verworfen" not in [title for _state, title, _sub in s.overlay.states]


@pytest.mark.parametrize("start_fails", [True, False])
def test_escape_after_a_failed_microphone_start_reaches_the_application(start_fails):
    s = Setup(ok())
    machine, press, release = s.machine()
    s.controller._on_microphone_lost = machine.abandon
    if start_fails:
        s.devices.open = lambda index, callback: (_ for _ in ()).throw(AudioError("kaputt"))
    press()
    assert machine.key_event(ESC, True) is (not start_fails)
    machine.key_event(ESC, False)
    release()
    if start_fails:
        assert s.overlay.states[-1] == ("error", "Nicht eingefügt", "kaputt")  # the error stays
    else:
        assert s.overlay.states[-1][1] == "Diktat verworfen"


def test_cancel_without_a_running_diktat_shows_nothing():
    """Esc queued just before the Diktat ended on its own: the result is not covered."""
    s = Setup(ok())
    s.controller.start()
    s.devices.speak()
    s.controller.stop()
    shown = len(s.overlay.shown)
    s.controller.cancel()
    assert len(s.overlay.shown) == shown and s.overlay.states[-1][0] == "inserted"


def test_discarded_epochs_are_not_kept_forever():
    s = Setup(ok())
    pending = defer_transcription(s)
    for _ in range(50):
        s.controller.start()
        s.devices.speak()
        s.controller.cancel()
    assert s.controller._cancelled == set()  # nothing was waiting for the engine
    s.controller.start()
    s.devices.speak()
    s.controller.stop()
    s.controller.cancel()
    assert len(s.controller._cancelled) == 1  # the one still being transcribed
    pending.pop()()
    assert s.keyboard.sent == []
    s.controller.start()
    s.devices.speak()
    s.controller.cancel()
    assert s.controller._cancelled == set()


def test_missing_model_starts_the_diktat_shows_modell_fehlt_and_keeps_the_recording():
    def engine(request):
        if request.url.path == "/api/health":
            return httpx.Response(200, json={
                "status": "degraded", "speaches": {"reachable": True, "model_available": False}})
        return httpx.Response(503, json={"detail": "Modell fehlt oder wird noch geladen (erster Start)"})

    s = Setup(engine)
    status = engine_status_for(s, [])
    status.restart()
    s.controller.start()
    assert s.devices.opened == [1]  # the engine is reachable: no refusal
    s.devices.speak(1.0)
    s.controller.stop()
    assert s.overlay.states[-1] == ("error", "Nicht eingefügt", "Modell fehlt")
    assert s.controller.can_retry  # sent again once the model is there
    switch_engine(s, ok("Jetzt geht es."))
    s.controller.retry()
    assert s.clipboard.text == "Jetzt geht es."
