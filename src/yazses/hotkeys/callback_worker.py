"""One worker thread that runs hold callbacks away from the OS keyboard listener."""

from __future__ import annotations

import logging
import queue
import threading
from collections.abc import Callable

log = logging.getLogger(__name__)


class CallbackWorker:
    """Runs the hold callbacks in order, on one thread that is not the listener's.

    Started on first use rather than in ``run()``, so the press/hold state
    machine behaves the same whether or not a hook is installed. ``close()``
    lets queued work finish — a release already seen still gets its
    transcription — and a later ``submit`` starts a fresh thread with a fresh
    queue, so nothing from before a restart leaks into it.
    """

    def __init__(self, name: str) -> None:
        self._name = name
        self._lock = threading.Lock()
        self._queue: queue.SimpleQueue | None = None
        self._thread: threading.Thread | None = None

    def submit(self, fn: Callable[..., None], *args) -> None:
        with self._lock:
            work = self._queue
            if work is None:
                work = self._queue = queue.SimpleQueue()
                self._thread = threading.Thread(
                    target=self._loop, args=(work,), name=self._name, daemon=True
                )
                self._thread.start()
            work.put((fn, args))

    def close(self, join_timeout: float | None = None) -> None:
        """Stop the thread after the queued work; wait for it if *join_timeout* is given."""
        with self._lock:
            if self._queue is not None:
                self._queue.put(None)
            thread, self._thread = self._thread, None
            self._queue = None
        if join_timeout is not None and thread is not None:
            thread.join(join_timeout)

    @staticmethod
    def _loop(work: queue.SimpleQueue) -> None:
        while True:
            item = work.get()
            if item is None:
                return
            fn, args = item
            try:
                fn(*args)
            except Exception:
                log.exception("Hotkey callback raised")
