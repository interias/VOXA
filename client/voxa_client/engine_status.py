"""Whether the engine is reachable: checked in the background, read without waiting.

`restart` checks at once on a background thread (client start, new engine
URL) and then every 60 s. `on_change(reachable, previous, model_missing)` runs
on that thread whenever the state changes; `previous` is None for the first
result after a restart, `model_missing` is True while the engine is reachable
but speaches lacks the model (first start). A Diktat start asks `ready()`: when
the engine was last seen reachable (or not checked yet) it answers at once,
otherwise it checks again briefly on the caller's thread. A missing model does
not refuse the start: the Diktat is kept and can be sent again.
"""

from __future__ import annotations

import threading
from collections.abc import Callable

from .engine import EngineClient
from .hotkey import Schedule, thread_timer

CHECK_INTERVAL_SECONDS = 60.0
CHECK_TIMEOUT_SECONDS = 3.0
START_TIMEOUT_SECONDS = 2.0


def _background(job: Callable[[], None]) -> None:
    threading.Thread(target=job, name="voxa-engine-status", daemon=True).start()


class EngineStatus:
    def __init__(
        self,
        engine: Callable[[], EngineClient],
        on_change: Callable[[bool, bool | None, bool], None],
        *,
        run: Callable[[Callable[[], None]], None] = _background,
        schedule: Schedule = thread_timer,
        interval: float = CHECK_INTERVAL_SECONDS,
    ) -> None:
        self._engine = engine
        self._on_change = on_change
        self._run = run
        self._schedule = schedule
        self._interval = interval
        self._lock = threading.Lock()
        self._reachable: bool | None = None
        self._model_missing = False
        self._round = 0  # counts restarts; checks of an older round are dropped
        self._timer = None

    @property
    def reachable(self) -> bool | None:
        """Last known state; None until the first check after a restart."""
        return self._reachable

    def restart(self) -> None:
        """Forget the state and check now, then every interval."""
        with self._lock:
            self._round += 1
            self._reachable = None
            self._model_missing = False
            if self._timer is not None:
                self._timer.cancel()
                self._timer = None
            current = self._round
        self._run(lambda: self._periodic(current))

    def stop(self) -> None:
        with self._lock:
            self._round += 1
            if self._timer is not None:
                self._timer.cancel()
                self._timer = None

    def ready(self) -> bool:
        """For a Diktat start: True at once unless the engine was last seen unreachable."""
        if self._reachable is not False:
            return True
        with self._lock:
            current = self._round
        return self._check(current, START_TIMEOUT_SECONDS)

    def _periodic(self, current: int) -> None:
        self._check(current, CHECK_TIMEOUT_SECONDS)
        with self._lock:
            if current == self._round:
                self._timer = self._schedule(self._interval, lambda: self._periodic(current))

    def _check(self, current: int, timeout: float) -> bool:
        health = self._engine().health(timeout=timeout)
        reachable = health is not None
        model_missing = reachable and _model_missing(health)
        with self._lock:
            if current != self._round:
                return reachable  # the engine URL changed meanwhile
            previous, self._reachable = self._reachable, reachable
            was_missing, self._model_missing = self._model_missing, model_missing
        if previous != reachable or was_missing != model_missing:
            self._on_change(reachable, previous, model_missing)
        return reachable


def _model_missing(health: dict) -> bool:
    """`degraded` because speaches is up but does not have the model."""
    speaches = health.get("speaches")
    return (
        health.get("status") == "degraded"
        and isinstance(speaches, dict)
        and speaches.get("reachable") is True
        and speaches.get("model_available") is False
    )
