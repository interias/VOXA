"""Insert: waits for released modifiers, Ctrl+V with marker, clipboard restore."""

from __future__ import annotations

import pytest

from voxa_client.inject import ADMIN_WINDOW, CTRL_V, WINDOW_CHANGED, Inserter, InsertError


class FakeKeyboard:
    def __init__(self, held_polls=0, log=None):
        self.held_polls = held_polls  # polls that still report a modifier down
        self.sent: list = []
        self.log = log

    def modifiers_down(self):
        if self.held_polls > 0:
            self.held_polls -= 1
            return True
        return False

    def send(self, events):
        self.sent.append(list(events))
        if self.log is not None:
            self.log.append(("send", tuple(events)))


class FakeClipboard:
    def __init__(self, text="vorher"):
        self.text = text
        self.seq = 1
        self.log: list = []

    def get_text(self):
        return self.text

    def has_data(self):
        return self.text is not None

    def set_text(self, text):
        self.text = text
        self.seq += 1
        self.log.append(("set", text))
        return self.seq

    def sequence(self):
        return self.seq


class FakeTime:
    def __init__(self):
        self.now = 0.0

    def sleep(self, seconds):
        self.now += seconds

    def clock(self):
        return self.now


def make(keyboard, clipboard, **kwargs):
    fake_time = FakeTime()
    return Inserter(keyboard, clipboard, sleep=fake_time.sleep, clock=fake_time.clock, **kwargs), fake_time


def test_ctrl_v_waits_until_modifiers_are_released():
    log: list = []
    keyboard = FakeKeyboard(held_polls=30, log=log)
    clipboard = FakeClipboard()
    inserter, fake_time = make(keyboard, clipboard)
    inserter.insert("Hallo Welt.")
    assert keyboard.held_polls == 0  # polled until Ctrl was up
    assert keyboard.sent == [CTRL_V]
    assert fake_time.now >= 0.3
    assert clipboard.log == [("set", "Hallo Welt."), ("set", "vorher")]  # restored afterwards


def test_ctrl_v_is_a_full_press_and_release():
    assert CTRL_V == [(0xA2, True), (0x56, True), (0x56, False), (0xA2, False)]


def test_modifier_timeout_leaves_text_on_clipboard():
    keyboard = FakeKeyboard(held_polls=10_000)
    clipboard = FakeClipboard()
    inserter, _ = make(keyboard, clipboard, modifier_timeout=1.0)
    with pytest.raises(InsertError, match="Zwischenablage"):
        inserter.insert("Hallo")
    assert keyboard.sent == []
    assert clipboard.text == "Hallo"


def test_clipboard_changed_meanwhile_is_not_overwritten():
    keyboard = FakeKeyboard()
    clipboard = FakeClipboard()
    inserter, _ = make(keyboard, clipboard)
    original_send = keyboard.send

    def send_and_copy(events):
        original_send(events)
        clipboard.set_text("vom Nutzer kopiert")

    keyboard.send = send_and_copy
    inserter.insert("Diktat")
    assert clipboard.text == "vom Nutzer kopiert"


def test_empty_clipboard_is_left_with_the_text():
    clipboard = FakeClipboard(text=None)
    inserter, _ = make(FakeKeyboard(), clipboard)
    inserter.insert("Diktat")
    assert clipboard.log == [("set", "Diktat")]


def test_send_input_blocked():
    keyboard = FakeKeyboard()

    def blocked(events):
        raise OSError(5, "SendInput blockiert")

    keyboard.send = blocked
    inserter, _ = make(keyboard, FakeClipboard())
    with pytest.raises(InsertError, match="Einfügen blockiert"):
        inserter.insert("Diktat")


@pytest.mark.parametrize("same", [True, False])
def test_text_is_pasted_only_into_the_start_window(same):
    keyboard = FakeKeyboard(held_polls=5)  # Alt+Tab ends with releasing Alt
    clipboard = FakeClipboard()
    polls = []
    inserter, _ = make(keyboard, clipboard)

    def same_window():
        polls.append(keyboard.held_polls)
        return same

    if same:
        inserter.insert("Hallo", same_window)
        assert keyboard.sent == [CTRL_V]
        return
    with pytest.raises(InsertError) as error:
        inserter.insert("Hallo", same_window)
    assert str(error.value) == WINDOW_CHANGED
    assert keyboard.sent == []
    assert clipboard.log == [("set", "Hallo")]  # stays there, previous text not restored
    assert polls == [0]  # checked after the modifiers were released


@pytest.mark.parametrize("elevated", [True, False])
def test_admin_window_gets_no_ctrl_v_and_the_text_stays_on_the_clipboard(elevated):
    keyboard = FakeKeyboard()
    clipboard = FakeClipboard()
    inserter, _ = make(keyboard, clipboard, elevated=lambda: elevated)
    if not elevated:
        inserter.insert("Hallo")
        assert keyboard.sent == [CTRL_V]
        return
    with pytest.raises(InsertError) as error:
        inserter.insert("Hallo")
    assert str(error.value) == ADMIN_WINDOW
    assert keyboard.sent == []
    assert clipboard.log == [("set", "Hallo")]  # not restored: the user pastes it


class OtherClipboard(FakeClipboard):
    """Holds an image or files: no text, but not empty."""

    def __init__(self, other):
        super().__init__(text=None)
        self.other = other

    def has_data(self):
        return self.other or self.text is not None


@pytest.mark.parametrize("clipboard, replaced", [
    (OtherClipboard(other=True), True),
    (OtherClipboard(other=False), False),  # empty: nothing lost
    (FakeClipboard(text="vorher"), False),  # text: restored afterwards
])
def test_insert_reports_when_it_overwrote_something_other_than_text(clipboard, replaced):
    inserter, _ = make(FakeKeyboard(), clipboard)
    assert inserter.insert("Diktat") is replaced


def test_copy_only_sets_the_clipboard():
    keyboard = FakeKeyboard(held_polls=10_000)
    clipboard = FakeClipboard()
    inserter, _ = make(keyboard, clipboard, modifier_timeout=1.0)
    inserter.copy("Hallo")
    assert clipboard.log == [("set", "Hallo")]
    assert keyboard.sent == [] and keyboard.held_polls == 10_000  # no waiting, no Ctrl+V


@pytest.mark.parametrize("blocked", [True, False])
def test_pasted_is_reported_right_after_ctrl_v_before_the_restore(blocked):
    log: list = []
    keyboard = FakeKeyboard(log=log)
    if blocked:
        def refuse(events):
            raise OSError(5, "SendInput blockiert")
        keyboard.send = refuse
    clipboard = FakeClipboard()
    clipboard.log = log
    inserter, _ = make(keyboard, clipboard)
    if blocked:
        with pytest.raises(InsertError):
            inserter.insert("Diktat", pasted=lambda: log.append("pasted"))
        assert "pasted" not in log
        return
    inserter.insert("Diktat", pasted=lambda: log.append("pasted"))
    assert log == [("set", "Diktat"), ("send", tuple(CTRL_V)), "pasted", ("set", "vorher")]
