"""Which threads are in the middle of a dictation, so shutdown can wait for them.

A burst is transcribed and typed on whichever thread ended the hold: the hotkey
listener, the command key, a toggle or auto-stop watcher, the recording-cap thread or
a switch source. All but the first are daemon threads, so the interpreter kills them as
soon as the main thread returns. Pure: standard library only.
"""

from __future__ import annotations

import contextlib
import threading
import time
from collections import Counter
from collections.abc import Iterator


class InFlight:
    """Counts the work running per thread; `wait_idle` waits for the other threads'."""

    def __init__(self) -> None:
        self._cond = threading.Condition()
        self._active: Counter[int] = Counter()

    @contextlib.contextmanager
    def track(self) -> Iterator[None]:
        me = threading.get_ident()
        with self._cond:
            self._active[me] += 1
        try:
            yield
        finally:
            with self._cond:
                self._active[me] -= 1
                if not self._active[me]:
                    del self._active[me]
                self._cond.notify_all()

    def wait_idle(self, timeout: float, settle: float = 0.2) -> bool:
        """True once no *other* thread has work running; False after ``timeout`` seconds.

        The caller's own work is ignored: it cannot finish while the caller waits. With
        nothing running this returns at once. After a wait, the quiet has to last
        ``settle`` seconds, so a burst queued behind the one that just ended is seen
        (the Windows callback thread runs them back to back).
        """
        me = threading.get_ident()
        deadline = time.monotonic() + timeout

        def busy() -> bool:
            return any(ident != me for ident in self._active)

        with self._cond:
            while busy():
                if not self._cond.wait_for(
                    lambda: not busy(), max(0.0, deadline - time.monotonic())
                ):
                    return False
                if not self._cond.wait_for(
                    busy, min(settle, max(0.0, deadline - time.monotonic()))
                ):
                    break
        return True
