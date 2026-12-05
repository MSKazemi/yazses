"""Release a covered camera and take it back when the cover is gone (#923).

The lifecycle half of ``perception/cover.py``. Three inputs decide whether a camera is
covered: a hardware privacy signal where the platform has one
(``platform.base.CameraCoverSignal``), the frames the camera features are already reading,
and -- once the camera has been released -- a short, infrequent probe. The one output is
``CameraSwitch.cover`` / ``uncover``, so a covered camera is released by exactly the path
``yazses camera off`` uses, and the user's own switch always wins: while it is off nothing
here touches a camera, and any ``camera on`` / ``off`` / ``use`` forgets the verdict.

A reader that looks only now and then (:meth:`CoverWatch.observe_sparse`: gaze on its own
capture reads one frame per key hold) cannot show an unbroken picture, so its blank frames
only get the camera released and probed; the probe has to see a blank picture too before it
counts as covered, and anything else gives the camera straight back and makes the next
check need a longer run, until a picture arrives or the user switches. A covered camera whose
probes stop getting any frame (unplugged, or taken by another application) stays released
and probed, and is reported as one that cannot be checked. So is one whose index now holds
another camera (``CameraSwitch.same_camera``, #924): that one is not opened, neither to
probe it nor to read its hardware signal, and a probe or reading it was swapped under does
not count.

Frames arrive on capture threads (:meth:`CoverWatch.observe`), which only count them. The
switch is driven from this object's own thread (:meth:`CoverWatch.tick`), because
releasing a camera joins the very loop that delivered the frame.

Pure apart from that thread: the probe, the signal and the clock are injected.
"""
from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable

from yazses.perception.cover import (
    PROBE_BLANK,
    PROBE_CLEAR,
    PROBE_UNKNOWN,
    UNREADABLE_AFTER,
    CoverDetector,
    FrameStats,
    frame_stats,
    is_blank,
    probe_delay,
    sparse_detector,
)
from yazses.perception.switch import CameraSwitch

__all__ = ["SAMPLE_INTERVAL_S", "TICK_S", "CoverWatch"]

log = logging.getLogger(__name__)

#: Seconds between two frames that are actually measured; the rest are ignored.
SAMPLE_INTERVAL_S = 0.25
#: How often the hardware signal is read, verdicts applied and a due probe run.
TICK_S = 1.0
#: Longest ``camera off`` waits for a probe in progress to let the camera go.
_PROBE_YIELD_S = 5.0
#: A probe that was not made, or does not count: the index does not hold the covered camera.
_ELSEWHERE = "elsewhere"

#: ``(camera index, cancelled)`` -> one of the ``PROBE_*`` verdicts.
Probe = Callable[[int, Callable[[], bool]], str]
#: Camera index -> ``True`` covered, ``False`` the hardware says open, ``None`` no signal.
Signal = Callable[[int], "bool | None"]


class CoverWatch:
    """Watch the cameras a :class:`CameraSwitch` drives, and cover or uncover them."""

    def __init__(
        self,
        switch: CameraSwitch,
        *,
        probe: Probe,
        signal: Signal | None = None,
        clock: Callable[[], float] = time.monotonic,
        tick_s: float = TICK_S,
    ) -> None:
        self._switch = switch
        self._probe = probe
        self._signal = signal
        self._clock = clock
        self._tick_s = float(tick_s)
        self._lock = threading.Lock()
        self._probe_lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._generation = switch.generation
        self._detectors: dict[int, CoverDetector] = {}
        self._measured_at: dict[int, float] = {}
        self._pending: dict[int, FrameStats] = {}
        #: The same two for the readers that only look now and then.
        self._sparse: dict[int, CoverDetector] = {}
        self._suspects: dict[int, FrameStats] = {}
        #: Checks in a row, asked for by those readers, that did not confirm a cover.
        self._unconfirmed: dict[int, int] = {}
        #: Probes in a row that got no frame from a covered camera.
        self._unknown: dict[int, int] = {}
        #: Covered cameras whose hardware signal said so: its "open" uncovers them.
        self._by_signal: set[int] = set()
        self._next_probe: dict[int, float] = {}
        self._attempts: dict[int, int] = {}
        switch.add_guard(self._yield_probe)

    # -- the camera features' own threads ----------------------------------- #

    def observe(self, index: int, frame: object) -> None:
        """Count one frame from camera *index*. Never raises, never keeps the frame."""
        try:
            if not self._switch.is_on or index in self._switch.released:
                return
            now = self._clock()
            with self._lock:
                self._sync_locked()
                last = self._measured_at.get(index)
                if index in self._pending or (
                    last is not None and now - last < SAMPLE_INTERVAL_S
                ):
                    return
                stats = frame_stats(frame)
                if stats is None:
                    return
                self._measured_at[index] = now
                if not is_blank(stats):  # any reader's picture speaks for the camera
                    self._saw_picture_locked(index)
                detector = self._detectors.setdefault(index, CoverDetector())
                if detector.observe(stats, now):
                    self._pending[index] = stats
        except Exception as exc:  # the type only: nothing about a frame reaches a log
            log.debug("camera cover: %s while measuring a frame", type(exc).__name__)

    def observe_sparse(self, index: int, frame: object) -> None:
        """:meth:`observe` for a reader that looks only now and then. Never raises.

        Every frame counts and the time between two of them does not restart the run; a
        run long enough only gets the camera released and probed by the next :meth:`tick`.
        How long that is grows with the checks that confirmed nothing.
        """
        try:
            if not self._switch.is_on or index in self._switch.released:
                return
            stats = frame_stats(frame)
            if stats is None:
                return
            now = self._clock()
            with self._lock:
                self._sync_locked()
                if not is_blank(stats):
                    self._saw_picture_locked(index)
                    return
                detector = self._sparse.get(index)
                if detector is None:
                    detector = sparse_detector(self._unconfirmed.get(index, 0))
                    self._sparse[index] = detector
                if detector.observe(stats, now):
                    self._suspects[index] = stats
        except Exception as exc:  # the type only: nothing about a frame reaches a log
            log.debug("camera cover: %s while measuring a frame", type(exc).__name__)

    def discard_sparse(self, index: int) -> None:
        """Drop what :meth:`observe_sparse` collected from *index* and has not acted on.

        For a reader that let go of the camera there as not the one it reads (#924): its
        blank frames must neither release that camera for a check nor count towards one
        later. A camera already released stays as it is.
        """
        with self._lock:
            self._forget_sparse_locked(index)

    # -- the watch ---------------------------------------------------------- #

    def tick(self) -> None:
        """One pass: hardware signals, then frame verdicts, then any probe that is due."""
        with self._lock:
            generation = self._sync_locked()
        if not self._switch.is_on:
            return
        released = set(self._switch.released)
        closed: set[int] = set()
        for index in sorted(released | set(self._switch.held_indices())):
            reading = self._read_signal(index, released=index in released)
            if reading is True:
                if index in released or self._cover(
                    index, generation, "its privacy shutter or switch reports closed"
                ):
                    closed.add(index)
                    self._by_signal.add(index)
                    self._switch.confirm(index, generation)
                    self._answered(index, generation)
            elif reading is False and index in self._by_signal:
                self._uncover(index, generation)
        with self._lock:
            pending, self._pending = self._pending, {}
            suspects, self._suspects = self._suspects, {}
        for index, stats in sorted(pending.items()):
            self._cover(
                index, generation,
                f"blank frames: mean {stats.mean:.0f}, spread {stats.spread:.1f}",
            )
        for index, stats in sorted(suspects.items()):
            self._check(index, generation, stats)
        for index in self._switch.covered:
            if index not in closed:
                self._probe_if_due(index, generation)

    def start(self) -> None:
        """Run :meth:`tick` on a daemon thread until :meth:`stop`."""
        if self._thread is not None:
            return
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._run, name="yazses-camera-cover", daemon=True
        )
        self._thread.start()

    def stop(self) -> None:
        """End the watch and cancel a probe in progress. Idempotent."""
        self._stop.set()
        thread, self._thread = self._thread, None
        if thread is not None:
            thread.join(_PROBE_YIELD_S)

    # -- internals ---------------------------------------------------------- #

    def _run(self) -> None:
        while not self._stop.wait(self._tick_s):
            try:
                self.tick()
            except Exception:
                log.debug("camera cover: a check failed", exc_info=True)

    def _sync_locked(self) -> int:
        """Forget everything after a user transition (``camera on`` / ``off`` / ``use``)."""
        generation = self._switch.generation
        if generation != self._generation:
            self._generation = generation
            self._detectors.clear()
            self._measured_at.clear()
            self._pending.clear()
            self._sparse.clear()
            self._suspects.clear()
            self._unconfirmed.clear()
            self._unknown.clear()
            self._by_signal.clear()
            self._next_probe.clear()
            self._attempts.clear()
        return generation

    def _forget(self, index: int) -> None:
        with self._lock:
            self._detectors.pop(index, None)
            self._measured_at.pop(index, None)
            self._pending.pop(index, None)
            self._forget_sparse_locked(index)
            self._unknown.pop(index, None)
            self._by_signal.discard(index)
            self._next_probe.pop(index, None)
            self._attempts.pop(index, None)

    def _forget_sparse_locked(self, index: int) -> None:
        self._sparse.pop(index, None)
        self._suspects.pop(index, None)

    def _saw_picture_locked(self, index: int) -> None:
        self._forget_sparse_locked(index)
        self._unconfirmed.pop(index, None)

    def _read_signal(self, index: int, *, released: bool) -> bool | None:
        """The hardware's word on camera *index*; ``None`` when there is none to be had.

        Reading it may open the device node, so for a *released* camera it is not read at
        all unless the index still holds that camera, and an answer it was swapped under
        is dropped (#924).
        """
        if self._signal is None or (released and not self._switch.same_camera(index)):
            return None
        try:
            reading = self._signal(index)
        except Exception:
            log.debug("camera cover: the privacy signal could not be read", exc_info=True)
            return None
        if released and reading is not None and not self._switch.same_camera(index):
            return None
        return reading

    def _cover(self, index: int, generation: int, why: str) -> bool:
        if not self._switch.cover(index, generation):
            return False
        self._forget(index)
        with self._lock:
            self._unconfirmed.pop(index, None)
        self._next_probe[index] = self._clock() + probe_delay(0)
        log.info(
            "Camera %d looks covered (%s). YazSes released it and resumes when it is "
            "uncovered; `yazses camera on` checks now.", index, why,
        )
        return True

    def _uncover(self, index: int, generation: int) -> None:
        # Forget first: a resumed camera delivers frames before `uncover` returns, and
        # they must start a new run rather than extend the old one.
        self._forget(index)
        if self._switch.uncover(index, generation):
            log.info("Camera %d is no longer covered; camera features resume.", index)

    def _check(self, index: int, generation: int, stats: FrameStats) -> None:
        """Release a camera a sparse reader saw only blank, and let a probe decide."""
        if not self._switch.cover(index, generation, confirmed=False):
            return
        self._forget(index)
        log.info(
            "Camera %d gave only blank frames over several reads (mean %.0f, spread %.1f). "
            "YazSes released it to check whether it is covered.",
            index, stats.mean, stats.spread,
        )
        verdict = self._run_probe(index, generation)
        if verdict is None:
            return
        if verdict in (PROBE_BLANK, _ELSEWHERE):
            # Elsewhere: nothing can say the camera is not covered, so it is kept as covered.
            if self._keep_covered(index, generation) and verdict == PROBE_BLANK:
                log.info(
                    "Camera %d looks covered. It stays released and resumes when it is "
                    "uncovered; `yazses camera on` checks now.", index,
                )
            return
        self._forget(index)
        with self._lock:  # counted before the camera is back and delivers again
            if self._sync_locked() == generation:
                self._unconfirmed[index] = self._unconfirmed.get(index, 0) + 1
        if self._switch.uncover(index, generation):
            log.info("Camera %d: the check did not confirm a cover (%s); camera features "
                     "resume.", index, verdict)
            return
        # Refused: the index changed between the probe's last look and this one. Left in
        # the check it would stay released and never be probed again. (After a user switch
        # there is nothing left to keep, and this does nothing.)
        self._keep_covered(index, generation)

    def _keep_covered(self, index: int, generation: int) -> bool:
        """Call a camera released for a check covered and schedule its next probe.

        False when it is not being checked any more.
        """
        if not self._switch.confirm(index, generation):
            return False
        with self._lock:
            self._unconfirmed.pop(index, None)
        self._next_probe[index] = self._clock() + probe_delay(0)
        return True

    def _run_probe(self, index: int, generation: int) -> str | None:
        """Probe camera *index*; ``None`` when a stop or a user switch overtook it.

        :data:`_ELSEWHERE` when the index does not hold the covered camera before the
        probe, which then opens nothing, or after it.
        """

        def cancelled() -> bool:
            return self._stop.is_set() or self._switch.generation != generation

        # Looked up outside the probe lock: `camera off` waits on that one.
        if not self._switch.same_camera(index):
            return None if cancelled() else _ELSEWHERE
        with self._probe_lock:
            if cancelled():
                return None
            try:
                verdict = self._probe(index, cancelled)
            except Exception:
                log.debug("camera cover: probing camera %d failed", index, exc_info=True)
                verdict = PROBE_UNKNOWN
        if cancelled():
            return None
        if not self._switch.same_camera(index):  # swapped while it was being looked at
            verdict = _ELSEWHERE
        return None if cancelled() else verdict

    def _probe_if_due(self, index: int, generation: int) -> None:
        due = self._next_probe.setdefault(index, self._clock() + probe_delay(0))
        if self._clock() < due:
            return
        verdict = self._run_probe(index, generation)
        if verdict is None:
            return
        if verdict == PROBE_CLEAR:
            self._uncover(index, generation)
            return
        attempts = self._attempts.get(index, 0) + 1
        self._attempts[index] = attempts
        self._next_probe[index] = self._clock() + probe_delay(attempts)
        if verdict not in (PROBE_UNKNOWN, _ELSEWHERE):
            self._answered(index, generation)
            return
        self._unknown[index] = self._unknown.get(index, 0) + 1
        if self._unknown[index] >= UNREADABLE_AFTER and self._switch.set_unreadable(
            index, True, generation
        ):
            log.warning(
                "Camera %d looked covered and now cannot be checked: it is not readable "
                "(unplugged, or in use by another application). YazSes keeps it released "
                "and keeps checking.", index,
            )

    def _answered(self, index: int, generation: int) -> None:
        """Covered camera *index* said something again: it can be checked."""
        self._unknown.pop(index, None)
        if self._switch.set_unreadable(index, False, generation):
            log.info("Camera %d can be checked again; it still counts as covered.", index)

    def _yield_probe(self) -> None:
        """Wait for a probe to release the camera: ``camera off`` means free *now*."""
        if self._probe_lock.acquire(timeout=_PROBE_YIELD_S):
            self._probe_lock.release()
        else:
            log.warning("A camera check is still holding the camera; it is released as "
                        "soon as the device returns.")
