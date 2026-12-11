"""A run of failing frames ends an open face-gesture hold (#816, threat model S5 / gap G3).

A frame that raises leaves the detectors untouched, which is right for one bad frame and
wrong for a landmarker that raises on every frame: the hold that was open stayed open, and
with it the microphone. These pin the bound (``_FAILED_FRAMES_RELEASE_S`` on the injected
clock), that a short burst still leaves a hold alone, that the loop keeps running and a later
good frame starts a new hold, and the same on the shared-camera path. The last group pins the
watchdog thread that ends a hold while a ``cap.read()`` blocks and never returns, and that
a slow model (only the read is timed) does not.

Everything is faked: no camera, no model, a fake clock, and a stop event that does not sleep.
The watchdog tests are the only ones with real threads; they wait on events, with bounds.
Every score is a synthetic fixture.
"""
from __future__ import annotations

import sys
import threading
import types
from dataclasses import replace

import pytest

from yazses.config import FacegestureConfig
from yazses.facegesture import backend as backend_mod
from yazses.facegesture.backend import FaceGestureBackend
from yazses.perception import FaceSignal, PerceptionSample

FPS = 60
DT = 1.0 / FPS


class _Clock:
    def __init__(self, now: float = 1000.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


class _NoWaitEvent(threading.Event):
    """A stop event whose waits return at once: the fake clock is the only time here."""

    def wait(self, timeout: float | None = None) -> bool:
        return self.is_set()


class _Cat:
    def __init__(self, name, score):
        self.category_name, self.score = name, score


class _Cv2:
    COLOR_BGR2RGB = 0

    def cvtColor(self, frame, code):
        return frame


class _Mp:
    ImageFormat = type("F", (), {"SRGB": 0})

    def Image(self, image_format, data):
        return data


class _Cap:
    def __init__(self, read) -> None:
        self.read = read

    def isOpened(self) -> bool:
        return True


def _backend(clock: _Clock, events: list[str], **cfg) -> FaceGestureBackend:
    config = replace(
        FacegestureConfig(), min_hold_frames=2, min_release_frames=2, fps=FPS, **cfg
    )
    backend = FaceGestureBackend(
        config, lambda n: events.append("start"), lambda: events.append("end"), clock=clock
    )
    backend._stop_event = _NoWaitEvent()
    return backend


class _ScriptedLandmarker:
    """Each ``detect`` takes the next step of *script*: a jawOpen score, or ``"raise"``."""

    def __init__(self, script) -> None:
        self.script = list(script)
        self.calls = 0

    def detect(self, image):
        step = self.script[min(self.calls, len(self.script) - 1)]
        self.calls += 1
        if step == "raise":
            raise RuntimeError("landmarker failed")
        return type("R", (), {"face_blendshapes": [[_Cat("jawOpen", step)]]})


def _run_own(backend, landmarker, clock, frames: int, events_at=None) -> None:
    """Drive ``_loop`` for *frames* reads, advancing the clock one frame per read."""
    count = [0]

    def _read():
        count[0] += 1
        clock.now += DT
        if events_at is not None:
            events_at(count[0])
        if count[0] >= frames:
            backend.stop()
        return True, object()

    backend._loop(landmarker, _Cap(_read), _Cv2(), _Mp())


# -- own capture --------------------------------------------------------------------------


def test_a_landmarker_that_raises_on_every_frame_ends_the_open_hold():
    """The reproduced bug: jawOpen held, then every frame raises; before #816 only 'start'."""
    clock, events = _Clock(), []
    backend = _backend(clock, events)
    landmarker = _ScriptedLandmarker([0.9] * 5 + ["raise"])
    ended_at: list[float] = []
    start_t = [0.0]

    def _watch(n):
        if n == 6:
            start_t[0] = clock.now  # the first failing frame
        if events[-1:] == ["end"] and not ended_at:
            ended_at.append(clock.now)

    _run_own(backend, landmarker, clock, frames=300, events_at=_watch)
    assert events == ["start", "end"]
    assert backend._switch.held is False
    # Ended after about the bound, not on the first failures and not never.
    assert ended_at, "the hold never ended: no 'end' event after the frames began to fail"
    waited = ended_at[0] - start_t[0]
    assert backend_mod._FAILED_FRAMES_RELEASE_S <= waited + DT
    assert waited <= backend_mod._FAILED_FRAMES_RELEASE_S + 3 * DT
    # The loop kept running long after the release: the switch was not torn down.
    assert landmarker.calls >= 299


def test_a_burst_shorter_than_the_bound_leaves_the_hold_alone():
    clock, events = _Clock(), []
    backend = _backend(clock, events)
    burst = int(backend_mod._FAILED_FRAMES_RELEASE_S * FPS) // 2
    landmarker = _ScriptedLandmarker([0.9] * 5 + ["raise"] * burst + [0.9] * 20)
    _run_own(backend, landmarker, clock, frames=5 + burst + 20)
    assert events == ["start"]
    assert backend._switch.held is True


def test_a_good_frame_resets_the_count():
    """Two bursts each under the bound, with good frames between, are two bursts."""
    clock, events = _Clock(), []
    backend = _backend(clock, events)
    burst = int(backend_mod._FAILED_FRAMES_RELEASE_S * FPS * 0.75)
    script = [0.9] * 5 + ["raise"] * burst + [0.9] + ["raise"] * burst + [0.9] * 5
    _run_own(backend, _ScriptedLandmarker(script), clock, frames=len(script))
    assert events == ["start"]


def test_a_later_good_frame_starts_a_new_hold():
    clock, events = _Clock(), []
    backend = _backend(clock, events)
    failing = int(backend_mod._FAILED_FRAMES_RELEASE_S * FPS) + 10
    script = [0.9] * 5 + ["raise"] * failing + [0.9] * 5
    _run_own(backend, _ScriptedLandmarker(script), clock, frames=len(script))
    assert events == ["start", "end", "start"]


def test_a_single_failing_frame_leaves_the_hold_alone():
    clock, events = _Clock(), []
    backend = _backend(clock, events)
    script = [0.9] * 5 + ["raise"] + [0.9] * 5
    _run_own(backend, _ScriptedLandmarker(script), clock, frames=len(script))
    assert events == ["start"]


def test_a_read_that_raises_on_every_call_ends_the_open_hold_within_the_bound():
    """S5's other half: the read itself raises. The 5 s lost-camera rule would end it too,
    but only after the camera is given up; the failed-frame bound ends the hold first."""
    clock, events = _Clock(), []
    backend = _backend(clock, events)
    landmarker = _ScriptedLandmarker([0.9])
    count = [0]
    first_fail = [0.0]

    def _read():
        count[0] += 1
        clock.now += DT
        if count[0] >= 300:
            backend.stop()
        if count[0] > 5:
            if not first_fail[0]:
                first_fail[0] = clock.now
            if events == ["start", "end"] and len(first_fail) == 1:
                first_fail.append(clock.now)
            raise OSError("read failed")
        return True, object()

    lost = backend._loop(landmarker, _Cap(_read), _Cv2(), _Mp())
    assert events == ["start", "end"]
    assert len(first_fail) == 2, "the hold never ended while the camera read kept raising"
    assert first_fail[1] - first_fail[0] <= backend_mod._FAILED_FRAMES_RELEASE_S + 3 * DT
    assert lost == ""  # 300 frames at 60 fps is under the 5 s lost-camera timeout


# -- shared camera (ADR-v2-145) -----------------------------------------------------------


class _Lease:
    """A lease whose ``latest`` gives fresh jawOpen samples, then raises, per *script*."""

    def __init__(self, clock: _Clock, script, stop_after: int, backend_ref) -> None:
        self.clock, self.script, self.stop_after = clock, list(script), stop_after
        self.backend_ref = backend_ref
        self.calls = 0

    def start(self) -> None:
        pass

    def stop(self) -> None:
        pass

    def latest(self):
        step = self.script[min(self.calls, len(self.script) - 1)]
        self.calls += 1
        self.clock.now += DT
        if self.calls >= self.stop_after:
            self.backend_ref[0].stop()
        if step == "raise":
            raise RuntimeError("lease failed")
        ts = self.clock.now
        return PerceptionSample(ts, face=FaceSignal(ts, 0.9, {"jawOpen": step}))


def _shared_backend(clock, events, script, stop_after):
    ref: list[FaceGestureBackend] = []
    lease = _Lease(clock, script, stop_after, ref)
    config = replace(
        FacegestureConfig(), min_hold_frames=2, min_release_frames=2, fps=FPS
    )
    backend = FaceGestureBackend(
        config, lambda n: events.append("start"), lambda: events.append("end"),
        perception=lease, clock=clock,
    )
    backend._stop_event = _NoWaitEvent()
    ref.append(backend)
    return backend


def test_the_shared_path_ends_an_open_hold_when_every_poll_raises():
    clock, events = _Clock(), []
    script = [0.9] * 5 + ["raise"]
    backend = _shared_backend(clock, events, script, stop_after=300)
    # Stop while failures continue, then look before run()'s shutdown drain: the
    # 'end' must come from the bound, not from stop.
    seen_before_stop: list[list[str]] = []
    original_stop = backend.stop

    def _stop():
        seen_before_stop.append(list(events))
        original_stop()

    backend.stop = _stop
    backend.run()
    assert seen_before_stop == [["start", "end"]]
    assert events == ["start", "end"]


def test_the_shared_path_leaves_a_short_burst_alone():
    clock, events = _Clock(), []
    burst = int(backend_mod._FAILED_FRAMES_RELEASE_S * FPS) // 2
    script = [0.9] * 5 + ["raise"] * burst + [0.9] * 20
    backend = _shared_backend(clock, events, script, stop_after=len(script))
    seen: list[list[str]] = []
    original_stop = backend.stop

    def _stop():
        seen.append(list(events))
        original_stop()

    backend.stop = _stop
    backend.run()
    assert seen == [["start"]]


# -- a read that blocks (the watchdog) ----------------------------------------------------


@pytest.fixture
def fast_watchdog(monkeypatch):
    """Look every 5 ms of real time: the fake clock decides *whether*, this only *how soon*."""
    monkeypatch.setattr(backend_mod, "_STUCK_STEP_POLL_S", 0.005)


class _BlockingRead:
    """Frames 1..5 return at once; frame 6 (or every frame, with ``always``) blocks until
    ``unblock`` is set. ``blocked`` is set while a read is hung."""

    def __init__(self, clock: _Clock, backend, block_from: int = 6) -> None:
        self.clock, self.backend, self.block_from = clock, backend, block_from
        self.blocked, self.unblock = threading.Event(), threading.Event()
        self.count = 0
        self.stop_after_unblock = True

    def __call__(self):
        self.count += 1
        self.clock.now += DT
        if self.count == self.block_from:
            self.blocked.set()
            self.unblock.wait(10.0)  # a hung driver; bounded only so the test cannot hang
            self.blocked.clear()
            if self.stop_after_unblock:
                self.backend.stop()
        return True, object()


def _start_loop(backend, read) -> threading.Thread:
    thread = threading.Thread(
        target=backend._loop,
        args=(_ScriptedLandmarker([0.9]), _Cap(read), _Cv2(), _Mp()),
        daemon=True,
    )
    thread.start()
    return thread


def _finish(backend, read, thread) -> None:
    backend.stop()
    read.unblock.set()
    thread.join(5.0)
    assert not thread.is_alive()


def test_a_read_that_blocks_releases_the_open_hold(fast_watchdog):
    """The reproduced bug: the read hangs with a hold open; before #816 nothing ended it."""
    clock, events = _Clock(), []
    backend = _backend(clock, events)
    ended = threading.Event()
    backend._on_hold_end = lambda: (events.append("end"), ended.set())
    read = _BlockingRead(clock, backend)
    thread = _start_loop(backend, read)
    try:
        assert read.blocked.wait(5.0)
        assert events == ["start"]
        clock.now += 60.0  # a minute of the injected clock with the read still hung
        backend.stop()  # an explicit stop is not seen while the read blocks
        assert ended.wait(5.0), "the hold was still open with the read blocked"
        assert events == ["start", "end"]
        assert backend._switch.held is False
    finally:
        _finish(backend, read, thread)


def test_the_watchdog_waits_for_the_bound(fast_watchdog):
    """Just under the bound on the injected clock: still held. Just over: released."""
    clock, events = _Clock(), []
    backend = _backend(clock, events)
    ended = threading.Event()
    backend._on_hold_end = lambda: (events.append("end"), ended.set())
    read = _BlockingRead(clock, backend)
    thread = _start_loop(backend, read)
    try:
        assert read.blocked.wait(5.0)
        clock.now += backend_mod._FAILED_FRAMES_RELEASE_S - 2 * DT
        # Many watchdog looks (5 ms each) at an unchanged clock must not end it.
        assert not ended.wait(0.1)
        assert events == ["start"]
        clock.now += 3 * DT
        assert ended.wait(5.0)
        assert events == ["start", "end"]
    finally:
        _finish(backend, read, thread)


def test_no_second_end_when_the_read_returns_or_the_loop_drains(fast_watchdog):
    """One 'end' for one stuck read: not again when it returns, nor at run()'s drain."""
    clock, events = _Clock(), []
    backend = _backend(clock, events)
    ended = threading.Event()
    backend._on_hold_end = lambda: (events.append("end"), ended.set())
    read = _BlockingRead(clock, backend)
    thread = _start_loop(backend, read)
    try:
        assert read.blocked.wait(5.0)
        clock.now += 10.0
        assert ended.wait(5.0)
        # Give the watchdog many more looks while still stuck: it acts once per step.
        assert not threading.Event().wait(0.1)
        assert events == ["start", "end"]
    finally:
        _finish(backend, read, thread)
    backend._drain()  # what run()'s finally does next
    assert events == ["start", "end"]


def test_a_new_stuck_read_after_a_new_hold_is_released_again(fast_watchdog):
    """Once per stuck *step*: a later hang with a new hold open ends that hold too."""
    clock, events = _Clock(), []
    backend = _backend(clock, events)
    ends = threading.Semaphore(0)
    backend._on_hold_end = lambda: (events.append("end"), ends.release())
    hangs = {6: (threading.Event(), threading.Event()), 15: (threading.Event(), threading.Event())}
    count = [0]

    def _read():
        count[0] += 1
        clock.now += DT
        hang = hangs.get(count[0])
        if hang is not None:
            hang[0].set()
            hang[1].wait(10.0)
        if count[0] >= 20:
            backend.stop()
        return True, object()

    thread = _start_loop(backend, _read)
    try:
        assert hangs[6][0].wait(5.0)
        clock.now += 10.0
        assert ends.acquire(timeout=5.0)
        hangs[6][1].set()  # the camera answers; the face is still held: a new hold
        assert hangs[15][0].wait(5.0)
        assert events == ["start", "end", "start"]
        clock.now += 10.0
        assert ends.acquire(timeout=5.0)
        assert events == ["start", "end", "start", "end"]
    finally:
        for _, release in hangs.values():
            release.set()
        backend.stop()
        thread.join(5.0)
        assert not thread.is_alive()


def test_a_steady_stream_never_triggers_the_watchdog(fast_watchdog):
    """Frames that return on time, with a hold open throughout: no 'end' from the watchdog."""
    clock, events = _Clock(), []
    backend = _backend(clock, events)
    backend._stop_event = threading.Event()  # real waits, so the watchdog gets looks
    backend._interval = 0.001
    count = [0]

    def _read():
        count[0] += 1
        clock.now += DT
        if count[0] >= 200:
            backend.stop()
        return True, object()

    lost = backend._loop(_ScriptedLandmarker([0.9]), _Cap(_read), _Cv2(), _Mp())
    assert lost == ""
    assert count[0] == 200
    assert events == ["start"]
    assert backend._switch.held is True


class _SlowLandmarker:
    """jawOpen held on every frame; from frame *slow_from* each ``detect`` takes longer
    than the bound on the injected clock, and lingers in real time so the watchdog looks."""

    def __init__(self, clock: _Clock, slow_from: int = 5) -> None:
        self.clock, self.slow_from = clock, slow_from
        self.calls = 0
        self.step = 2 * backend_mod._FAILED_FRAMES_RELEASE_S

    def detect(self, image):
        self.calls += 1
        if self.calls >= self.slow_from:
            self.clock.now += self.step
            threading.Event().wait(0.05)  # ~10 watchdog looks at the advanced clock
        return type("R", (), {"face_blendshapes": [[_Cat("jawOpen", 0.9)]]})


def test_a_slow_model_with_a_held_gesture_does_not_end_the_hold(fast_watchdog):
    """The read bound does not cover the model: a detect slower than it (a CPU busy with
    a transcription) still sees the held gesture, so the hold stays one hold."""
    clock, events = _Clock(), []
    backend = _backend(clock, events)
    landmarker = _SlowLandmarker(clock)
    _run_own(backend, landmarker, clock, frames=12)
    assert landmarker.calls == 12
    assert events == ["start"]
    assert backend._switch.held is True


class _FrozenLandmarker:
    """jawOpen held; from frame *freeze_at*, ``detect`` blocks until ``unblock`` is set
    (a model that froze outright). ``blocked`` is set while it is frozen."""

    def __init__(self, backend, freeze_at: int = 6) -> None:
        self.backend, self.freeze_at = backend, freeze_at
        self.blocked, self.unblock = threading.Event(), threading.Event()
        self.calls = 0

    def detect(self, image):
        self.calls += 1
        if self.calls == self.freeze_at:
            self.blocked.set()
            self.unblock.wait(10.0)  # bounded only so the test cannot hang
            self.blocked.clear()
            self.backend.stop()
        return type("R", (), {"face_blendshapes": [[_Cat("jawOpen", 0.9)]]})


def _start_frozen(backend, landmarker, clock) -> threading.Thread:
    def _read():
        clock.now += DT
        return True, object()

    thread = threading.Thread(
        target=backend._loop, args=(landmarker, _Cap(_read), _Cv2(), _Mp()), daemon=True)
    thread.start()
    return thread


def test_a_frozen_model_with_a_held_gesture_ends_the_hold_once(fast_watchdog):
    """The loose whole-step bound: a detect that never returns no longer keeps the
    microphone open forever. Under the bound it is a slow model; over it, one 'end'."""
    clock, events = _Clock(), []
    backend = _backend(clock, events)
    ended = threading.Event()
    backend._on_hold_end = lambda: (events.append("end"), ended.set())
    landmarker = _FrozenLandmarker(backend)
    thread = _start_frozen(backend, landmarker, clock)
    try:
        assert landmarker.blocked.wait(5.0)
        assert events == ["start"]
        # Well past the read bound, still under the step bound: a slow model, held.
        clock.now += backend_mod._STUCK_STEP_RELEASE_S - 2 * DT
        assert not ended.wait(0.1)
        assert events == ["start"]
        clock.now += 3 * DT
        assert ended.wait(5.0), "the hold was still open with the model frozen"
        assert events == ["start", "end"]
        assert backend._switch.held is False
        clock.now += 60.0  # many more looks while still frozen: once per step
        assert not threading.Event().wait(0.1)
        assert events == ["start", "end"]
    finally:
        backend.stop()
        landmarker.unblock.set()
        thread.join(5.0)
        assert not thread.is_alive()
    assert backend._watchdog is None
    assert not [t for t in threading.enumerate() if t.name == "facegesture-watchdog"]
    backend._drain()  # what run()'s finally does next
    assert events == ["start", "end"]


def test_a_step_just_under_the_loose_bound_does_not_end_the_hold(fast_watchdog):
    """A detect that takes most of the step bound on every frame is slow, not frozen."""
    clock, events = _Clock(), []
    backend = _backend(clock, events)
    landmarker = _SlowLandmarker(clock)
    landmarker.step = backend_mod._STUCK_STEP_RELEASE_S - 4 * DT
    _run_own(backend, landmarker, clock, frames=8)
    assert landmarker.calls == 8
    assert events == ["start"]
    assert backend._switch.held is True


def test_the_step_timing_ends_before_the_switch_update():
    """A step whose timing has ended is never due, however long ago it began."""
    stuck = backend_mod._StuckStep()
    stuck.begin_step(0.0)
    stuck.begin(0.0)
    stuck.end()
    stuck.end_step()
    assert stuck.due(1e6) is None
    stuck.begin_step(0.0)
    assert stuck.due(backend_mod._STUCK_STEP_RELEASE_S) == "step"
    assert stuck.due(1e6) is None  # once per step


def test_a_read_that_raises_still_ends_its_timing():
    """A raising read clears the watchdog's timing, so the next slow model is not a hang."""
    clock, events = _Clock(), []
    backend = _backend(clock, events)
    stuck = backend_mod._StuckStep()

    def _read():
        raise RuntimeError("camera gone")

    with pytest.raises(RuntimeError):
        backend._read_frame(_Cap(_read), stuck)
    clock.now += 60.0
    assert stuck.due(clock()) is None


def test_the_watchdog_thread_is_gone_when_the_loop_ends(fast_watchdog):
    clock, events = _Clock(), []
    backend = _backend(clock, events)
    read = _BlockingRead(clock, backend)
    thread = _start_loop(backend, read)
    try:
        assert read.blocked.wait(5.0)
        watchdog = backend._watchdog
        assert watchdog is not None and watchdog.is_alive()
        assert watchdog.daemon
    finally:
        _finish(backend, read, thread)
    watchdog.join(5.0)
    assert not watchdog.is_alive()
    assert backend._watchdog is None
    assert not [t for t in threading.enumerate() if t.name == "facegesture-watchdog"]


def test_run_stops_the_watchdog_on_stop(monkeypatch, fast_watchdog):
    """Through run(): stop() ends the loop, and run() returns with no watchdog left."""
    clock, events = _Clock(), []
    backend = _backend(clock, events)
    backend._stop_event = threading.Event()
    read = _BlockingRead(clock, backend, block_from=10**9)  # never blocks
    cap = _Cap(read)
    cap.release = lambda: None
    monkeypatch.setattr(backend, "_build_landmarker", lambda: _ScriptedLandmarker([0.9]))
    monkeypatch.setattr(backend, "_open_unless_paused", lambda: (cap, _Cv2()))
    started = threading.Event()
    backend._on_hold_start = lambda n: (events.append("start"), started.set())
    monkeypatch.setitem(sys.modules, "mediapipe", types.SimpleNamespace(
        Image=_Mp().Image, ImageFormat=_Mp.ImageFormat))
    runner = threading.Thread(target=backend.run, daemon=True)
    runner.start()
    assert started.wait(5.0)  # a hold is open, so the loop and its watchdog are up
    watchdog = backend._watchdog
    assert watchdog is not None
    backend.stop()
    runner.join(5.0)
    assert not runner.is_alive()
    watchdog.join(5.0)
    assert not watchdog.is_alive()
    assert events == ["start", "end"]  # run()'s own shutdown drain, once
