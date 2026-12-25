"""A switch-held turn that a hands-free pause can end exactly once (ADR-v2-148).

An ``[emg]`` device sends edges (``HOLD_START`` / ``HOLD_END``) from its own thread, while a
pause arrives on the IPC thread, or on the gate from a chord or a face switch. This pairs the
two: a press is refused while paused, a pause ends an open hold without waiting for the muscle
to relax, and the device's later release is then a no-op. No device or daemon import: the
start, end and paused checks are injected.
"""
from __future__ import annotations

import logging
import threading
from collections.abc import Callable

log = logging.getLogger(__name__)

#: How often an open hold looks for a pause nothing told it about (a chord or face switch).
PAUSE_POLL_S = 0.1


class SwitchHold:
    """At most one open hold, shared by every transport of one switch."""

    def __init__(
        self,
        *,
        paused: Callable[[], bool],
        watch: Callable[[], bool] = lambda: False,
        poll_s: float = PAUSE_POLL_S,
    ) -> None:
        self._paused = paused
        #: True when a pause can arrive without :meth:`release` being called.
        self._watch = watch
        self._poll_s = poll_s
        self._lock = threading.Lock()
        self._closed = threading.Event()
        #: Ends the open hold, or None while nothing is held.
        self._end: Callable[[], None] | None = None
        #: Numbers each hold, so a watcher left from an earlier one exits.
        self._gen = 0
        self._starting = False
        self._end_deferred: Callable[[], None] | None = None
        #: The hold whose end is running, and whether a release arrived meanwhile.
        self._ending: int | None = None
        self._late = False
        #: That release is being acted on: no new hold may open under the retried end.
        self._retrying = False

    def start(self, begin: Callable[[], None], end: Callable[[], None]) -> bool:
        """Run ``begin`` and remember ``end``; False (nothing run) while paused."""
        with self._lock:
            if self._closed.is_set() or self._retrying or self._paused():
                return False
            self._gen += 1
            gen = self._gen
            self._end = end
            self._starting = True
            self._end_deferred = None
            self._ending, self._late = None, False
        try:
            begin()
        finally:
            # A release that arrived while `begin` ran only left a note: ending the turn
            # before it had opened would leave the microphone open with no owner.
            with self._lock:
                self._starting = False
                deferred, self._end_deferred = self._end_deferred, None
            if deferred is not None:
                self._finish(deferred, gen)
        with self._lock:
            still_held = self._end is not None and gen == self._gen
        if still_held and self._watch():
            threading.Thread(
                target=self._poll, args=(gen,), name="switch-hold-pause", daemon=True
            ).start()
        return True

    def release(self) -> bool:
        """End the open hold, on a device release or a pause. False when nothing is held.

        If ending it raises, the hold is kept so that a later release tries again. One that
        arrives while that end is still running is remembered, and the end is retried.
        """
        with self._lock:
            end, self._end = self._end, None
            if end is None:
                if self._ending == self._gen:
                    self._late = True
                return False
            self._ending, self._late = self._gen, False
            if self._starting:
                self._end_deferred = end
                return True
            gen = self._gen
        self._finish(end, gen)
        return True

    def _finish(self, end: Callable[[], None], gen: int) -> None:
        while True:
            try:
                end()
            except BaseException:
                with self._lock:
                    # A newer hold owns the state now: this end is not repeated over it.
                    current = gen == self._gen and not self._closed.is_set()
                    retry = current and self._late
                    if current:
                        self._late, self._retrying = False, retry
                        if not retry:
                            self._ending = None
                            if self._end is None:
                                self._end = end
                if not retry:
                    raise
                log.warning("Ending a switch hold failed after its release; retrying.",
                            exc_info=True)
                continue
            with self._lock:
                if gen == self._gen:
                    self._ending, self._late, self._retrying = None, False, False
            return

    def close(self) -> None:
        """Forget any hold without ending it: shutdown discards the recording."""
        self._closed.set()
        with self._lock:
            self._end = None
            self._end_deferred = None

    def _poll(self, gen: int) -> None:
        while not self._closed.wait(self._poll_s):
            with self._lock:
                if gen != self._gen or self._end is None:
                    return
            try:
                if self._paused():
                    log.info("Hands-free pause during a held switch; releasing it.")
                    self.release()
                    return
            except Exception:
                log.warning("Could not release a switch hold on pause", exc_info=True)
                return
