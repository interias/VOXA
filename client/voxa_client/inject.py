"""Insert text at the cursor: clipboard plus Ctrl+V (ADR 0003, Consequences).

Ctrl+V is sent only after all modifiers are released; otherwise a still held
Ctrl or Alt would trigger other shortcuts in the target application. The
previous clipboard text is restored afterwards, unless something else has
changed the clipboard in the meantime. Only text is restored: other formats
(images, files) would need format-by-format copying with GDI handles and
delayed rendering, which is not robust; they are replaced by the Diktat text,
and `insert` says so.

A window with a higher integrity level (run as administrator) drops the
simulated Ctrl+V (UIPI); the text then only goes to the clipboard.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from typing import Protocol

logger = logging.getLogger(__name__)

VK_CONTROL = 0xA2
VK_V = 0x56
# Longer than holding a Diktat (60 s): a following Diktat may hold Ctrl while
# the previous text waits to be inserted.
MODIFIER_TIMEOUT_SECONDS = 65.0
POLL_SECONDS = 0.01
SETTLE_SECONDS = 0.05
RESTORE_DELAY_SECONDS = 0.5
WINDOW_CHANGED = "Fenster gewechselt – Text liegt in der Zwischenablage"
ADMIN_WINDOW = "Admin-Fenster – Text liegt in der Zwischenablage"


class InsertError(RuntimeError):
    """Insert failed; the message is shown to the user."""


class Keyboard(Protocol):
    def send(self, events: list[tuple[int, bool]]) -> None: ...
    def modifiers_down(self) -> bool: ...


class Clipboard(Protocol):
    def get_text(self) -> str | None: ...
    def has_data(self) -> bool: ...
    def set_text(self, text: str) -> int: ...
    def sequence(self) -> int: ...


CTRL_V = [(VK_CONTROL, True), (VK_V, True), (VK_V, False), (VK_CONTROL, False)]


class Inserter:
    def __init__(
        self,
        keyboard: Keyboard,
        clipboard: Clipboard,
        *,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
        modifier_timeout: float = MODIFIER_TIMEOUT_SECONDS,
        restore_delay: float = RESTORE_DELAY_SECONDS,
        elevated: Callable[[], bool] = lambda: False,
    ) -> None:
        self._keyboard = keyboard
        self._clipboard = clipboard
        self._elevated = elevated
        self._sleep = sleep
        self._clock = clock
        self._modifier_timeout = modifier_timeout
        self._restore_delay = restore_delay

    def wait_for_modifiers_released(self) -> bool:
        deadline = self._clock() + self._modifier_timeout
        while self._keyboard.modifiers_down():
            if self._clock() >= deadline:
                return False
            self._sleep(POLL_SECONDS)
        return True

    def copy(self, text: str) -> None:
        """Only put `text` on the clipboard."""
        try:
            self._clipboard.set_text(text)
        except OSError as exc:
            raise InsertError("Zwischenablage belegt") from exc

    def insert(
        self,
        text: str,
        same_window: Callable[[], bool] = lambda: True,
        pasted: Callable[[], None] = lambda: None,
    ) -> bool:
        """Paste `text`; if `same_window()` is False, only leave it on the clipboard.

        The window is checked after the modifiers are released: Alt+Tab ends
        with releasing Alt. `pasted` runs as soon as Ctrl+V is sent, before the
        clipboard is restored. Returns True when the clipboard held something
        other than text (an image, files), which is now gone.
        """
        released = self.wait_for_modifiers_released()
        if not same_window():
            self.copy(text)
            raise InsertError(WINDOW_CHANGED)
        if self._elevated():
            self.copy(text)
            raise InsertError(ADMIN_WINDOW)
        try:
            previous = self._clipboard.get_text()
            replaced = previous is None and self._clipboard.has_data()
        except OSError:
            previous, replaced = None, False
        try:
            ours = self._clipboard.set_text(text)
        except OSError as exc:
            raise InsertError("Zwischenablage belegt") from exc
        if not released:
            raise InsertError("Zusatztaste gedrückt, Text liegt in der Zwischenablage")
        self._sleep(SETTLE_SECONDS)
        try:
            self._keyboard.send(CTRL_V)
        except OSError as exc:
            raise InsertError("Einfügen blockiert, Text liegt in der Zwischenablage") from exc
        pasted()
        if previous is None:
            return replaced
        # The target reads the clipboard asynchronously after Ctrl+V.
        self._sleep(self._restore_delay)
        try:
            if self._clipboard.sequence() == ours:
                self._clipboard.set_text(previous)
        except OSError as exc:
            logger.warning("Zwischenablage nicht wiederhergestellt: %s", exc)
        return False
