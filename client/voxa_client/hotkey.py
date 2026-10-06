"""Diktat-Hotkey: parsing and the hold/tap state machine (ADR 0003).

The machine is pure: no Win32, the clock and the timer are injected. The hook
layer (`hook.py`) feeds it every key event and swallows the event when
`key_event` returns True.

- Pressing the combination holds back the main key.
- Held >= 300 ms: the Diktat starts (`on_start`).
- Released earlier: the combination is passed through once (`pass_through`).
- Released after more than 60 s of holding: the Diktat keeps running
  (`on_latched`) until the next press of the combination, which ends it
  (`on_stop`) instead of being passed through.
- In an excluded foreground window the machine does not intercept at all.
- Esc while a Diktat runs (held, latched, or still being transcribed) discards
  it (`on_cancel`) and is swallowed; otherwise Esc reaches the application.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from enum import Enum

HOLD_SECONDS = 0.3
LATCH_SECONDS = 60.0
VK_ESCAPE = 0x1B

MODIFIER_ORDER = ("ctrl", "shift", "alt", "win")
MODIFIER_LABELS = {"ctrl": "Ctrl", "shift": "Shift", "alt": "Alt", "win": "Win"}
# Shown to the user (German keyboard); the settings file keeps `MODIFIER_LABELS`.
MODIFIER_DISPLAY = {"ctrl": "Strg", "shift": "Umschalt", "alt": "Alt", "win": "Win"}
MODIFIER_VKS = {
    "ctrl": (0x11, 0xA2, 0xA3),
    "shift": (0x10, 0xA0, 0xA1),
    "alt": (0x12, 0xA4, 0xA5),
    "win": (0x5B, 0x5C),
}
# Generic VK used when the client injects a modifier itself.
MODIFIER_SEND_VK = {"ctrl": 0xA2, "shift": 0xA0, "alt": 0xA4, "win": 0x5B}
_MODIFIER_BY_VK = {vk: name for name, vks in MODIFIER_VKS.items() for vk in vks}
_MODIFIER_ALIASES = {
    "ctrl": "ctrl", "control": "ctrl", "strg": "ctrl",
    "shift": "shift", "umschalt": "shift",
    "alt": "alt",
    "win": "win", "windows": "win",
}


def _key_table() -> dict[str, int]:
    keys: dict[str, int] = {}
    for code in range(ord("A"), ord("Z") + 1):
        keys[chr(code)] = code
    for digit in range(10):
        keys[str(digit)] = 0x30 + digit
    for number in range(1, 25):
        keys[f"F{number}"] = 0x6F + number
    keys.update({
        "Space": 0x20, "Enter": 0x0D, "Tab": 0x09, "Backspace": 0x08,
        "Insert": 0x2D, "Delete": 0x2E, "Home": 0x24, "End": 0x23,
        "PageUp": 0x21, "PageDown": 0x22, "Left": 0x25, "Up": 0x26,
        "Right": 0x27, "Down": 0x28, "Pause": 0x13, "ScrollLock": 0x91,
    })
    return keys


KEYS = _key_table()
_KEY_ALIASES = {
    "leertaste": "Space", "return": "Enter", "eingabe": "Enter",
    "einfg": "Insert", "entf": "Delete", "del": "Delete", "pos1": "Home",
    "ende": "End", "bildauf": "PageUp", "bildab": "PageDown", "pgup": "PageUp",
    "pgdn": "PageDown", "rollen": "ScrollLock",
}
_KEYS_BY_LOWER = {name.lower(): name for name in KEYS}
# Keys that may be a hotkey without any modifier: they produce no text.
_STANDALONE_KEYS = {f"F{number}" for number in range(1, 25)} | {"Pause", "ScrollLock"}
EXTENDED_VKS = frozenset(
    {0x2D, 0x2E, 0x24, 0x23, 0x21, 0x22, 0x25, 0x26, 0x27, 0x28, 0xA3, 0xA5, 0x5B, 0x5C}
)


class HotkeyError(ValueError):
    """Invalid Diktat-Hotkey; the message is shown to the user."""


@dataclass(frozen=True)
class Hotkey:
    modifiers: frozenset[str]
    key: str

    @property
    def vk(self) -> int:
        return KEYS[self.key]

    def __str__(self) -> str:
        parts = [MODIFIER_LABELS[name] for name in MODIFIER_ORDER if name in self.modifiers]
        return "+".join([*parts, self.key])

    @property
    def display(self) -> str:
        """The combination as shown to the user, e.g. `Strg+D`."""
        parts = [MODIFIER_DISPLAY[name] for name in MODIFIER_ORDER if name in self.modifiers]
        return "+".join([*parts, self.key])


DEFAULT_HOTKEY = "Ctrl+D"  # stored form; shown as `Strg+D`


def display_hotkey(text: str) -> str:
    """Hotkey text as shown to the user (`Ctrl+D` -> `Strg+D`); invalid text stays as it is."""
    try:
        return parse_hotkey(text).display
    except HotkeyError:
        return text


def parse_hotkey(text: str) -> Hotkey:
    """Parse `Ctrl+Shift+Space` style text (German key names accepted)."""
    parts = [part.strip() for part in (text or "").split("+")]
    if not text or not text.strip() or any(not part for part in parts):
        raise HotkeyError("Gib eine Tastenkombination ein, z. B. Strg+D.")
    modifiers: set[str] = set()
    key: str | None = None
    for part in parts:
        lower = part.lower()
        if lower in _MODIFIER_ALIASES:
            modifiers.add(_MODIFIER_ALIASES[lower])
            continue
        name = _KEYS_BY_LOWER.get(lower) or _KEY_ALIASES.get(lower)
        if name is None:
            raise HotkeyError(f"Unbekannte Taste: {part}")
        if key is not None:
            raise HotkeyError("Erlaubt ist genau eine Taste plus Zusatztasten.")
        key = name
    if key is None:
        raise HotkeyError("Es fehlt eine Taste neben den Zusatztasten.")
    if not modifiers and key not in _STANDALONE_KEYS:
        raise HotkeyError(
            "Der Diktat-Hotkey braucht eine Zusatztaste (Strg, Umschalt, Alt oder Win)."
        )
    if modifiers == {"shift"} and key not in _STANDALONE_KEYS:
        raise HotkeyError("Umschalt allein würde das Schreiben verzögern. Nimm Strg, Alt oder Win dazu.")
    return Hotkey(frozenset(modifiers), key)


def modifier_of(vk: int) -> str | None:
    return _MODIFIER_BY_VK.get(vk)


def pass_through_events(hotkey: Hotkey, missing: Iterable[str]) -> list[tuple[int, bool]]:
    """Key events (vk, down) that replay the combination for the application.

    Modifiers the user still holds are not sent again; `missing` ones are
    wrapped around the main key.
    """
    missing_vks = [MODIFIER_SEND_VK[name] for name in MODIFIER_ORDER if name in set(missing)]
    events = [(vk, True) for vk in missing_vks]
    events += [(hotkey.vk, True), (hotkey.vk, False)]
    events += [(vk, False) for vk in reversed(missing_vks)]
    return events


class State(Enum):
    IDLE = "idle"
    PENDING = "pending"   # combination down, waiting for the hold threshold
    HOLDING = "holding"   # Diktat runs while the combination is held
    LATCHED = "latched"   # Diktat runs after a long hold, until the next press
    DRAIN = "drain"       # swallow the rest of a main key press we own


class Cancelable:
    def cancel(self) -> None: ...


Schedule = Callable[[float, Callable[[], None]], Cancelable]


def thread_timer(delay: float, callback: Callable[[], None]) -> Cancelable:
    timer = threading.Timer(delay, callback)
    timer.daemon = True
    timer.start()
    return timer


class HotkeyMachine:
    """Hold/tap state machine. Thread-safe; callbacks must return quickly."""

    def __init__(
        self,
        hotkey: Hotkey,
        *,
        clock: Callable[[], float],
        schedule: Schedule,
        on_start: Callable[[], None],
        on_stop: Callable[[], None],
        pass_through: Callable[[list[str]], None],
        on_latched: Callable[[], None] = lambda: None,
        on_cancel: Callable[[], None] = lambda: None,
        busy: Callable[[], bool] = lambda: False,
        is_excluded: Callable[[], bool] = lambda: False,
        modifiers_held: Callable[[], frozenset[str]] | None = None,
        hold_seconds: float = HOLD_SECONDS,
        latch_seconds: float = LATCH_SECONDS,
    ) -> None:
        self._hotkey = hotkey
        self._clock = clock
        self._schedule = schedule
        self._on_start = on_start
        self._on_stop = on_stop
        self._pass_through = pass_through
        self._on_latched = on_latched
        self._on_cancel = on_cancel
        self._busy = busy
        self._is_excluded = is_excluded
        self._modifiers_held = modifiers_held
        self._hold_seconds = hold_seconds
        self._latch_seconds = latch_seconds
        self._lock = threading.RLock()
        self._state = State.IDLE
        self._held_vks: set[int] = set()
        self._main_down = False
        self._own_main = False
        self._escape: str | None = None  # current Esc press: "own" (swallowed) or "passed"
        self._pressed_at = 0.0
        self._token = 0
        self._timer: Cancelable | None = None

    @property
    def state(self) -> State:
        return self._state

    @property
    def hotkey(self) -> Hotkey:
        return self._hotkey

    def set_hotkey(self, hotkey: Hotkey) -> None:
        """Switch the combination; a running Diktat is stopped."""
        with self._lock:
            if self._state in (State.HOLDING, State.LATCHED):
                self._on_stop()
            self._cancel_timer()
            self._hotkey = hotkey
            self._state = State.IDLE
            self._main_down = False
            self._own_main = False

    def reset(self) -> None:
        """Back to IDLE without any callback (screen locked, session switch, suspend).

        Key-ups during the lock never reach the hook; without the reset the
        next press would count as autorepeat or end a latched Diktat.
        """
        with self._lock:
            self._cancel_timer()
            self._state = State.IDLE
            self._held_vks.clear()
            self._main_down = False
            self._own_main = False
            self._escape = None  # its key-up was lost as well

    def abandon(self) -> None:
        """The Diktat ended on its own (microphone lost): forget it without `on_stop`.

        A press still held is swallowed to its end; the next press starts as usual.
        """
        with self._lock:
            if self._state in (State.HOLDING, State.LATCHED):
                self._state = State.DRAIN if self._main_down else State.IDLE

    def key_event(self, vk: int, down: bool) -> bool:
        """Feed one key event; True means the hook must swallow it."""
        with self._lock:
            modifier = modifier_of(vk)
            if modifier is not None:
                self._modifier_event(vk, modifier, down)
                return False
            if vk == VK_ESCAPE:
                return self._escape_event(down)
            if vk != self._hotkey.vk:
                return False
            if down:
                return self._main_down_event()
            return self._main_up_event()

    # -- events ---------------------------------------------------------

    def _modifier_event(self, vk: int, modifier: str, down: bool) -> None:
        if down:
            self._held_vks.add(vk)
            return
        self._held_vks.discard(vk)
        if (
            self._state in (State.PENDING, State.HOLDING)
            and modifier in self._hotkey.modifiers
            and modifier not in self._held_modifiers()
        ):
            self._released()

    def _main_down_event(self) -> bool:
        if self._main_down:  # autorepeat
            return self._own_main
        self._main_down = True
        self._own_main = False
        self._drop_lost_modifiers()
        if self._held_modifiers() != self._hotkey.modifiers or self._is_excluded():
            return False
        self._own_main = True
        if self._state == State.LATCHED:
            self._state = State.DRAIN
            self._on_stop()
            return True
        self._state = State.PENDING
        self._pressed_at = self._clock()
        self._token += 1
        token = self._token
        self._timer = self._schedule(self._hold_seconds, lambda: self._hold_elapsed(token))
        return True

    def _main_up_event(self) -> bool:
        owned = self._own_main
        self._main_down = False
        self._own_main = False
        if self._state in (State.PENDING, State.HOLDING):
            self._released()
        elif self._state == State.DRAIN:
            self._state = State.IDLE
        return owned

    def _escape_event(self, down: bool) -> bool:
        """A press keeps its first decision: autorepeat and key-up follow the key-down."""
        if not down:
            press, self._escape = self._escape, None
            return press == "own"
        if self._escape is not None:  # autorepeat
            return self._escape == "own"
        if self._state not in (State.HOLDING, State.LATCHED) and not self._busy():
            self._escape = "passed"
            return False
        self._escape = "own"
        if self._state in (State.HOLDING, State.LATCHED):
            self._state = State.DRAIN if self._main_down else State.IDLE
        self._on_cancel()
        return True

    def _hold_elapsed(self, token: int) -> None:
        with self._lock:
            if token != self._token or self._state != State.PENDING:
                return
            self._timer = None
            self._state = State.HOLDING
            self._on_start()

    def _released(self) -> None:
        """The combination was let go (main key or one of its modifiers)."""
        after = State.DRAIN if self._main_down else State.IDLE
        if self._state == State.PENDING:
            self._cancel_timer()
            missing = sorted(self._hotkey.modifiers - self._held_modifiers())
            self._state = after
            self._pass_through(missing)
        elif self._state == State.HOLDING:
            if self._clock() - self._pressed_at > self._latch_seconds:
                self._state = State.LATCHED
                self._on_latched()
            else:
                self._state = after
                self._on_stop()

    # -- helpers --------------------------------------------------------

    def _drop_lost_modifiers(self) -> None:
        """Forget modifiers whose key-up the hook never saw (Ctrl+Alt+Entf, Win+L, UAC)."""
        if self._modifiers_held is None:
            return
        physical = self._modifiers_held()
        self._held_vks = {vk for vk in self._held_vks if _MODIFIER_BY_VK[vk] in physical}

    def _held_modifiers(self) -> frozenset[str]:
        return frozenset(_MODIFIER_BY_VK[vk] for vk in self._held_vks)

    def _cancel_timer(self) -> None:
        self._token += 1
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None
