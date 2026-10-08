"""Diktat-Hotkey: parsing and the hold/tap state machine with a fake clock and timer."""

from __future__ import annotations

import pytest

from voxa_client.hotkey import (
    HotkeyError,
    HotkeyMachine,
    State,
    display_hotkey,
    modifier_of,
    parse_hotkey,
    pass_through_events,
)

LCTRL, RCTRL, LSHIFT, LALT, D, K, ESC = 0xA2, 0xA3, 0xA0, 0xA4, 0x44, 0x4B, 0x1B


class FakeTimer:
    def __init__(self, at, callback):
        self.at, self.callback, self.cancelled = at, callback, False

    def cancel(self):
        self.cancelled = True


class Harness:
    """Machine with a manual clock; `advance` fires due timers like threading.Timer."""

    def __init__(self, hotkey="Ctrl+D", excluded=False):
        self.now = 0.0
        self.timers: list[FakeTimer] = []
        self.calls: list = []
        self.excluded = excluded
        self.busy = False  # the Diktat flow still transcribes
        self.physical: set[str] = set()  # physical modifier state (GetAsyncKeyState in the app)
        self.machine = HotkeyMachine(
            parse_hotkey(hotkey),
            clock=lambda: self.now,
            schedule=self.schedule,
            on_start=lambda: self.calls.append("start"),
            on_stop=lambda: self.calls.append("stop"),
            on_latched=lambda: self.calls.append("latched"),
            on_cancel=lambda: self.calls.append("cancel"),
            busy=lambda: self.busy,
            pass_through=lambda missing: self.calls.append(("pass", tuple(missing))),
            is_excluded=lambda: self.excluded,
            modifiers_held=lambda: frozenset(self.physical),
        )

    def schedule(self, delay, callback):
        timer = FakeTimer(self.now + delay, callback)
        self.timers.append(timer)
        return timer

    def advance(self, seconds):
        self.now += seconds
        for timer in list(self.timers):
            if not timer.cancelled and timer.at <= self.now:
                self.timers.remove(timer)
                timer.callback()

    def key(self, vk, down):
        modifier = modifier_of(vk)
        if modifier is not None:
            (self.physical.add if down else self.physical.discard)(modifier)
        return self.machine.key_event(vk, down)

    def lose_key_up(self, vk):
        """The key went up while the hook did not see it (Ctrl+Alt+Entf, Win+L, UAC)."""
        self.physical.discard(modifier_of(vk))

    def press_combo(self):
        assert self.key(LCTRL, True) is False  # modifiers always reach the application
        return self.key(D, True)

    def repeat(self, seconds, step=0.033):
        """Autorepeat of the main key while held."""
        swallowed = []
        elapsed = 0.0
        while elapsed + step <= seconds + 1e-9:
            self.advance(step)
            elapsed += step
            swallowed.append(self.key(D, True))
        return swallowed


def test_hold_starts_diktat_after_300_ms_and_release_stops_it():
    h = Harness()
    assert h.press_combo() is True
    h.advance(0.29)
    assert h.calls == []
    h.advance(0.02)
    assert h.calls == ["start"]
    assert h.machine.state == State.HOLDING
    assert h.key(D, False) is True
    assert h.calls == ["start", "stop"]
    assert h.machine.state == State.IDLE
    assert h.key(LCTRL, False) is False


def test_tap_is_passed_through_exactly_once():
    h = Harness()
    assert h.press_combo() is True
    h.advance(0.1)
    assert h.key(D, False) is True  # the original release is swallowed ...
    assert h.calls == [("pass", ())]  # ... and the combination replayed once, Ctrl is still held
    h.advance(1.0)  # the cancelled hold timer must not start a Diktat
    assert h.calls == [("pass", ())]
    assert h.machine.state == State.IDLE


def test_pass_through_events_replay_main_key_and_missing_modifiers():
    hotkey = parse_hotkey("Ctrl+D")
    assert pass_through_events(hotkey, []) == [(D, True), (D, False)]
    assert pass_through_events(hotkey, ["ctrl"]) == [(LCTRL, True), (D, True), (D, False), (LCTRL, False)]


def test_autorepeat_while_held_is_swallowed_and_starts_only_once():
    h = Harness()
    h.press_combo()
    assert all(h.repeat(1.0))
    assert h.calls == ["start"]
    h.key(D, False)
    assert h.calls == ["start", "stop"]


def test_autorepeat_during_short_tap_does_not_pass_through_twice():
    h = Harness()
    h.press_combo()
    assert all(h.repeat(0.2))
    h.key(D, False)
    assert h.calls == [("pass", ())]


def test_releasing_ctrl_first_during_tap_replays_with_ctrl_and_swallows_the_rest():
    h = Harness()
    h.press_combo()
    h.advance(0.1)
    assert h.key(LCTRL, False) is False
    assert h.calls == [("pass", ("ctrl",))]
    # D is still down: its repeats would type "ddd" without Ctrl, so they are swallowed.
    assert h.key(D, True) is True
    assert h.key(D, False) is True
    assert h.machine.state == State.IDLE
    assert h.calls == [("pass", ("ctrl",))]


def test_releasing_ctrl_first_ends_a_held_diktat():
    h = Harness()
    h.press_combo()
    h.advance(0.5)
    h.key(LCTRL, False)
    assert h.calls == ["start", "stop"]
    assert h.key(D, True) is True  # leftover repeat
    assert h.key(D, False) is True


def test_hold_longer_than_60_s_latches_until_next_tap():
    h = Harness()
    h.press_combo()
    h.advance(0.3)
    h.advance(60.5)
    assert h.key(D, False) is True
    h.key(LCTRL, False)
    assert h.calls == ["start", "latched"]
    assert h.machine.state == State.LATCHED
    h.advance(30)
    # Other keys and D alone go to the application.
    assert h.key(K, True) is False
    assert h.key(K, False) is False
    assert h.key(D, True) is False
    assert h.key(D, False) is False
    # The next tap ends the Diktat and is not passed through.
    assert h.press_combo() is True
    assert h.calls == ["start", "latched", "stop"]
    h.advance(0.1)
    assert h.key(D, False) is True
    h.advance(1.0)
    assert h.calls == ["start", "latched", "stop"]
    assert h.machine.state == State.IDLE


def test_hold_of_exactly_60_s_does_not_latch():
    h = Harness()
    h.press_combo()
    h.advance(60.0)
    h.key(D, False)
    assert h.calls == ["start", "stop"]


def test_long_hold_released_by_ctrl_latches_and_swallows_the_rest_of_d():
    h = Harness()
    h.press_combo()
    h.advance(61)
    h.key(LCTRL, False)
    assert h.calls == ["start", "latched"]
    assert h.key(D, True) is True
    assert h.key(D, False) is True
    assert h.machine.state == State.LATCHED


def test_excluded_window_is_not_intercepted():
    h = Harness(excluded=True)
    assert h.press_combo() is False
    assert h.repeat(0.5) == [False] * 15
    assert h.key(D, False) is False
    assert h.calls == []
    assert h.timers == []


def test_other_modifier_combination_is_not_intercepted():
    h = Harness()
    h.key(LSHIFT, True)
    assert h.press_combo() is False  # Ctrl+Shift+D belongs to the application
    h.advance(1)
    assert h.key(D, False) is False
    assert h.calls == []


def test_right_ctrl_counts_as_ctrl():
    h = Harness()
    h.key(RCTRL, True)
    assert h.key(D, True) is True
    h.advance(0.4)
    assert h.calls == ["start"]


def test_d_without_ctrl_is_ignored():
    h = Harness()
    assert h.key(D, True) is False
    h.advance(1)
    assert h.key(D, False) is False
    assert h.calls == []


def test_configured_hotkey_is_used():
    h = Harness("Ctrl+Alt+Space")
    h.key(LCTRL, True)
    h.key(LALT, True)
    assert h.key(0x20, True) is True
    h.advance(0.3)
    assert h.calls == ["start"]
    assert h.press_combo() is False  # Ctrl+D is free again (Alt still held anyway)


def test_set_hotkey_stops_running_diktat():
    h = Harness()
    h.press_combo()
    h.advance(0.4)
    h.machine.set_hotkey(parse_hotkey("Ctrl+Shift+Space"))
    assert h.calls == ["start", "stop"]
    assert h.machine.state == State.IDLE


@pytest.mark.parametrize(
    "text, expected",
    [
        ("Ctrl+D", "Ctrl+D"),
        ("strg+d", "Ctrl+D"),
        ("ctrl + shift + space", "Ctrl+Shift+Space"),
        ("Shift+Ctrl+Leertaste", "Ctrl+Shift+Space"),
        ("Win+Alt+F9", "Alt+Win+F9"),
        ("F13", "F13"),
        ("Pause", "Pause"),
    ],
)
def test_parse_hotkey_normalizes(text, expected):
    assert str(parse_hotkey(text)) == expected


@pytest.mark.parametrize(
    "text", ["", "Ctrl", "Ctrl+", "Ctrl+D+K", "Ctrl+Foo", "D", "Shift+D", "Space"]
)
def test_parse_hotkey_rejects_invalid(text):
    with pytest.raises(HotkeyError):
        parse_hotkey(text)


@pytest.mark.parametrize(
    "stored, shown",
    [
        ("Ctrl+D", "Strg+D"),
        ("Ctrl+Shift+Space", "Strg+Umschalt+Space"),
        ("Alt+Win+F9", "Alt+Win+F9"),
        ("Strg+D", "Strg+D"),
    ],
)
def test_hotkey_is_shown_with_german_modifier_names_and_stored_as_before(stored, shown):
    assert display_hotkey(stored) == shown
    assert parse_hotkey(shown) == parse_hotkey(stored)  # what is shown parses back
    assert str(parse_hotkey(shown)) == str(parse_hotkey(stored))


def test_hotkey_messages_use_german_modifier_names():
    assert display_hotkey("Ctrl+Foo") == "Ctrl+Foo"  # invalid text is shown as typed
    for text in ("", "D", "Shift+D"):
        with pytest.raises(HotkeyError) as error:
            parse_hotkey(text)
        assert "Ctrl" not in str(error.value) and "Shift" not in str(error.value)


def test_lost_alt_key_up_does_not_block_the_hotkey():
    h = Harness()
    h.key(LALT, True)
    h.lose_key_up(LALT)
    assert h.press_combo() is True
    h.advance(0.3)
    assert h.calls == ["start"]


def test_physically_held_extra_modifier_still_blocks_the_hotkey():
    h = Harness()
    h.key(LALT, True)
    assert h.press_combo() is False  # Ctrl+Alt+D belongs to the application


@pytest.mark.parametrize("locked", [True, False])
def test_first_press_after_unlock_starts_a_new_diktat(locked):
    """Ctrl+D held, Win+L, unlock, Ctrl+D: the key-ups during the lock never reached the hook."""
    h = Harness()
    h.press_combo()
    h.advance(0.31)
    assert h.calls == ["start"]
    h.lose_key_up(LCTRL)  # D went up unseen as well
    if locked:
        h.machine.reset()  # session watcher: screen locked
        assert h.machine.state == State.IDLE
    assert h.press_combo() is True
    h.advance(0.31)
    if locked:
        assert h.calls == ["start", "start"]  # no stop: the Diktat flow discards the old one
        assert h.machine.state == State.HOLDING
    else:
        assert h.calls == ["start"]  # swallowed as autorepeat


def test_reset_leaves_a_latched_diktat_without_stop():
    h = Harness()
    h.press_combo()
    h.advance(0.31)
    h.advance(61.0)
    h.key(D, False)
    assert h.machine.state == State.LATCHED
    h.machine.reset()
    assert h.machine.state == State.IDLE
    h.key(LCTRL, False)
    assert h.press_combo() is True
    h.advance(0.31)
    assert h.calls == ["start", "latched", "start"]  # the next press starts, it does not stop


@pytest.mark.parametrize("abandoned", [True, False])
def test_microphone_loss_while_held_swallows_the_rest_of_the_press(abandoned):
    h = Harness()
    h.press_combo()
    h.advance(0.31)
    if abandoned:
        h.machine.abandon()  # the Diktat flow ended the Diktat itself
    assert all(h.repeat(0.5))  # autorepeat stays swallowed
    assert h.key(D, False) is True
    h.key(LCTRL, False)
    assert h.calls == (["start"] if abandoned else ["start", "stop"])
    assert h.machine.state == State.IDLE


@pytest.mark.parametrize("abandoned", [True, False])
def test_microphone_loss_while_latched_lets_the_next_tap_through(abandoned):
    h = Harness()
    h.press_combo()
    h.advance(0.31)
    h.advance(61.0)
    h.key(D, False)
    h.key(LCTRL, False)
    if abandoned:
        h.machine.abandon()
        assert h.machine.state == State.IDLE
    h.press_combo()
    h.advance(0.1)
    h.key(D, False)
    expected = ("pass", ()) if abandoned else "stop"  # a tap no longer stops a Diktat that is gone
    assert h.calls == ["start", "latched", expected]


# -- Esc discards a running Diktat ------------------------------------------------


@pytest.mark.parametrize("escape", [True, False])
def test_escape_while_held_discards_and_swallows_the_rest_of_the_press(escape):
    h = Harness()
    h.press_combo()
    h.advance(0.31)
    if escape:
        assert h.key(ESC, True) is True  # the application does not see Esc
        assert h.key(ESC, False) is True
        assert h.machine.state == State.DRAIN
    assert all(h.repeat(0.3))  # autorepeat of D stays swallowed
    assert h.key(D, False) is True
    h.key(LCTRL, False)
    assert h.calls == (["start", "cancel"] if escape else ["start", "stop"])  # no stop after Esc
    assert h.machine.state == State.IDLE


def test_escape_while_latched_discards_and_the_next_press_starts_anew():
    h = Harness()
    h.press_combo()
    h.advance(61.0)
    h.key(D, False)
    h.key(LCTRL, False)
    assert h.machine.state == State.LATCHED
    assert h.key(ESC, True) is True
    assert h.key(ESC, False) is True
    assert h.machine.state == State.IDLE
    h.press_combo()
    h.advance(0.31)
    assert h.calls == ["start", "latched", "cancel", "start"]


@pytest.mark.parametrize("busy", [True, False])
def test_escape_while_transcribing_discards_only_when_a_diktat_is_under_way(busy):
    h = Harness()
    h.busy = busy
    assert h.key(ESC, True) is busy
    assert h.key(ESC, False) is busy
    assert h.calls == (["cancel"] if busy else [])
    assert h.machine.state == State.IDLE


def test_escape_without_a_diktat_reaches_the_application():
    h = Harness()
    assert h.key(ESC, True) is False
    assert h.key(ESC, False) is False
    h.press_combo()  # still pending: no Diktat yet
    assert h.key(ESC, True) is False
    assert h.key(ESC, False) is False
    h.advance(0.31)
    assert h.calls == ["start"]


def test_escape_autorepeat_cancels_once_and_its_release_is_swallowed():
    h = Harness()
    h.press_combo()
    h.advance(0.31)
    assert [h.key(ESC, True) for _ in range(4)] == [True] * 4
    h.key(D, False)
    h.key(LCTRL, False)
    h.busy = False
    assert h.key(ESC, False) is True  # the up of a swallowed press
    assert h.calls == ["start", "cancel"]
    assert h.key(ESC, True) is False  # the next Esc belongs to the application


@pytest.mark.parametrize("locked", [True, False])
def test_escape_held_into_a_lock_does_not_swallow_the_next_escape(locked):
    """Esc pressed during a Diktat, Win+L: its key-up never reaches the hook."""
    h = Harness()
    h.press_combo()
    h.advance(0.31)
    assert h.key(ESC, True) is True
    if locked:
        h.machine.reset()
    assert h.key(ESC, True) is (not locked)  # after the lock: a new press for the application
    assert h.key(ESC, False) is (not locked)
    assert h.calls == ["start", "cancel"]


def test_escape_passed_through_stays_passed_through_when_a_diktat_becomes_busy():
    h = Harness()
    assert h.key(ESC, True) is False  # held for the application
    h.busy = True  # meanwhile a Diktat is being transcribed
    assert h.key(ESC, True) is False  # autorepeat goes on to the application
    assert h.key(ESC, False) is False  # and so does the key-up
    assert h.calls == []
    assert h.key(ESC, True) is True  # the next press discards the Diktat
    assert h.key(ESC, False) is True
    assert h.calls == ["cancel"]
