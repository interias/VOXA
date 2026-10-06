"""Session watcher: which window messages end or resume a Diktat, registration retries (no real window)."""

from __future__ import annotations

import logging
import time

import pytest

from voxa_client.session import (
    PBT_APMRESUMEAUTOMATIC,
    PBT_APMRESUMESUSPEND,
    PBT_APMSUSPEND,
    REGISTER_ATTEMPTS,
    WM_POWERBROADCAST,
    WM_WTSSESSION_CHANGE,
    WTS_CONSOLE_CONNECT,
    WTS_CONSOLE_DISCONNECT,
    WTS_REMOTE_CONNECT,
    WTS_REMOTE_DISCONNECT,
    WTS_SESSION_LOCK,
    WTS_SESSION_LOGOFF,
    WTS_SESSION_LOGON,
    WTS_SESSION_UNLOCK,
    SessionWatcher,
)

WTS_SESSION_REMOTE_CONTROL, PBT_APMPOWERSTATUSCHANGE = 0x9, 0xA


def watcher(calls, register_session=None):
    return SessionWatcher(
        lambda: calls.append("ended"), lambda: calls.append("desktop"), lambda: calls.append("woke"),
        register_session=register_session,
    )


def calls_for(message, wparam):
    calls = []
    watcher(calls).dispatch(message, wparam)
    return calls


@pytest.mark.parametrize("message, wparam", [
    (WM_WTSSESSION_CHANGE, WTS_SESSION_LOCK),
    (WM_WTSSESSION_CHANGE, WTS_SESSION_LOGOFF),
    (WM_WTSSESSION_CHANGE, WTS_CONSOLE_DISCONNECT),
    (WM_WTSSESSION_CHANGE, WTS_REMOTE_DISCONNECT),
    (WM_POWERBROADCAST, PBT_APMSUSPEND),
])
def test_lock_switch_and_suspend_end_the_diktat(message, wparam):
    assert calls_for(message, wparam) == ["ended"]


@pytest.mark.parametrize("message, wparam", [
    (WM_WTSSESSION_CHANGE, WTS_SESSION_UNLOCK),
    (WM_WTSSESSION_CHANGE, WTS_CONSOLE_CONNECT),
    (WM_WTSSESSION_CHANGE, WTS_REMOTE_CONNECT),
    (WM_WTSSESSION_CHANGE, WTS_SESSION_LOGON),
])
def test_back_at_the_desktop(message, wparam):
    assert calls_for(message, wparam) == ["desktop"]


@pytest.mark.parametrize("wparam", [PBT_APMRESUMESUSPEND, PBT_APMRESUMEAUTOMATIC])
def test_waking_up_is_not_yet_the_desktop(wparam):
    """After suspend the lock screen is still shown; the unlock comes later."""
    assert calls_for(WM_POWERBROADCAST, wparam) == ["woke"]


@pytest.mark.parametrize("message, wparam", [
    (WM_WTSSESSION_CHANGE, WTS_SESSION_REMOTE_CONTROL),
    (WM_POWERBROADCAST, PBT_APMPOWERSTATUSCHANGE),  # e.g. unplugging the charger
    (0x0001, WTS_SESSION_LOCK),  # WM_CREATE with a matching number is no session event
])
def test_other_messages_leave_the_diktat_alone(message, wparam):
    assert calls_for(message, wparam) == []


def test_registration_is_retried_until_the_terminal_services_are_ready():
    answers = [False, False, True]
    w = watcher([], register_session=lambda hwnd: answers.pop(0))
    assert [w.register(0x10), w.register(0x10), w.register(0x10)] == [False, False, True]
    assert w._registered


def test_registration_gives_up_with_a_warning(caplog):
    w = watcher([], register_session=lambda hwnd: False)
    with caplog.at_level(logging.WARNING, logger="voxa_client.session"):
        done = [w.register(0x10) for _ in range(REGISTER_ATTEMPTS)]
    assert done == [False] * (REGISTER_ATTEMPTS - 1) + [True]
    assert not w._registered
    assert "nicht verfügbar" in caplog.text


def test_each_watcher_has_its_own_window_class():
    """A registered class keeps its WNDPROC; a shared one would feed an older watcher."""
    assert watcher([])._class_name != watcher([])._class_name


def test_failing_window_reports_at_once():
    w = watcher([])

    def broken():
        raise OSError("kaputt")

    w._open = broken
    begin = time.monotonic()
    with pytest.raises(OSError, match="kaputt"):
        w.start()
    assert time.monotonic() - begin < 1.0  # does not wait for the 5 s start timeout
