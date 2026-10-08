"""Tk runs on the main thread only; other threads hand work over via `TkDispatcher`."""

from __future__ import annotations

import logging
import queue
from collections.abc import Callable

logger = logging.getLogger(__name__)

POLL_MS = 20


class TkDispatcher:
    """Queue polled by the Tk main loop; `call` is safe from any thread."""

    def __init__(self, root) -> None:
        self._root = root
        self._queue: queue.Queue = queue.Queue()
        root.after(POLL_MS, self._pump)

    def call(self, job: Callable[[], None]) -> None:
        self._queue.put(job)

    def _pump(self) -> None:
        while True:
            try:
                job = self._queue.get_nowait()
            except queue.Empty:
                break
            try:
                job()
            except Exception:
                logger.exception("Fehler in der Oberfläche")
        self._root.after(POLL_MS, self._pump)
