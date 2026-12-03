"""Release the webcam while idle (#922): the pure policy, then the backend over fakes.

The policy half takes the clock as an argument. The backend half runs the real ``run()``
loop synchronously over a simulated clock: ``_stop_event`` and ``_wake`` are replaced by
events whose ``wait`` advances the clock instead of sleeping, so the 10 s probe interval
costs nothing. One test at the end uses the real events, real threads and the real
``CameraSwitch`` with tiny intervals, and stops and joins its thread.

No camera, OpenCV or MediaPipe is touched.
"""
from __future__ import annotations

import logging
import sys
import threading
import types
from types import SimpleNamespace

import pytest

from yazses.config import FacegestureConfig
from yazses.facegesture import camera_lease
from yazses.facegesture.backend import FaceGestureBackend
from yazses.facegesture.camera_lease import (
    PROBE_INTERVAL_S,
    PROBE_WINDOW_S,
    CameraLeasePolicy,
)
from yazses.perception.switch import CameraConsumer, CameraSwitch

# ------------------------------------------------------------------ the pure policy


def _due(policy: CameraLeasePolicy, now: float) -> bool:
    """What the backend does: probe when the policy is idle and no time is left to wait."""
    return policy.idle_released and policy.seconds_until_probe(now) == 0.0


def test_default_config_is_off_and_unchanged():
    cfg = FacegestureConfig()
    assert cfg.release_when_idle is False
    assert cfg.idle_timeout_s > 0


def test_a_new_policy_holds_nothing_and_asks_for_nothing():
    p = CameraLeasePolicy(30)
    assert not p.held
    assert not p.idle_released
    assert not _due(p, 1e9)
    assert not p.should_release(1e9)


def test_releases_only_after_the_idle_timeout_without_a_face():
    p = CameraLeasePolicy(30)
    p.note_open(100.0)
    assert not p.should_release(129.9)
    assert p.should_release(130.0)


def test_a_face_restarts_the_idle_clock():
    p = CameraLeasePolicy(30)
    p.note_open(0.0)
    p.note_face(25.0)
    assert not p.should_release(54.9)
    assert p.should_release(55.0)


def test_release_then_probe_after_the_interval():
    p = CameraLeasePolicy(30)
    p.note_open(0.0)
    p.note_released(30.0)
    assert not p.held
    assert p.idle_released
    assert not _due(p, 30.0 + PROBE_INTERVAL_S - 0.1)
    assert _due(p, 30.0 + PROBE_INTERVAL_S)
    assert p.seconds_until_probe(30.0) == pytest.approx(PROBE_INTERVAL_S)
    assert p.seconds_until_probe(1e9) == 0.0


def test_a_probe_without_a_face_lets_go_after_the_short_window():
    p = CameraLeasePolicy(300)
    p.note_open(50.0, probe=True)
    assert p.probing
    assert not p.should_release(50.0 + PROBE_WINDOW_S - 0.1)
    assert p.should_release(50.0 + PROBE_WINDOW_S)


def test_a_probe_that_finds_a_face_is_kept_for_the_full_timeout():
    p = CameraLeasePolicy(300)
    p.note_open(50.0, probe=True)
    p.note_face(51.0)
    assert not p.probing
    assert not p.should_release(51.0 + 299.0)
    assert p.should_release(51.0 + 300.0)


def test_a_busy_camera_is_retried_later_not_hammered():
    p = CameraLeasePolicy(30)
    p.note_open_failed(10.0)
    assert not p.held
    assert p.idle_released
    assert not _due(p, 10.0 + PROBE_INTERVAL_S - 0.1)
    assert _due(p, 10.0 + PROBE_INTERVAL_S)


def test_a_face_while_released_is_ignored():
    p = CameraLeasePolicy(30)
    p.note_face(5.0)
    assert not p.held


def test_suspended_never_asks_for_a_probe_whatever_the_clock_says():
    # The user's `camera off`, a covered camera and a lost device all end here.
    p = CameraLeasePolicy(30)
    p.note_open(0.0)
    p.note_released(30.0)
    p.note_suspended()
    assert not p.idle_released
    assert not _due(p, 1e9)
    p.note_open_failed(0.0)
    p.note_suspended()
    assert not _due(p, 1e9)
    assert not p.should_release(1e9)


def test_a_nonsense_timeout_falls_back_instead_of_releasing_at_once():
    for bad in (0, -5, float("nan"), float("inf"), "soon", None):
        p = CameraLeasePolicy(bad)  # type: ignore[arg-type]
        p.note_open(0.0)
        assert not p.should_release(1.0)


# ------------------------------------------------------------------ the simulated rig


class _Ev:
    """An Event whose ``wait`` moves the simulated clock instead of sleeping."""

    def __init__(self, sim, name):
        self.sim, self.name, self._flag = sim, name, False

    def is_set(self):
        return self._flag

    def set(self):
        self._flag = True

    def clear(self):
        self._flag = False

    def wait(self, timeout=None):
        self.sim.waits.append((self.name, timeout))
        assert len(self.sim.waits) < 5000, "the loop is spinning"
        self.sim.hook(self.sim, self.name, timeout)
        if self._flag:
            return True
        assert timeout is not None, f"{self.name} would block forever: nothing wakes it"
        self.sim.t += timeout
        return False


class _Cap:
    def __init__(self, sim, index, opened):
        self.sim, self.index, self.opened = sim, index, opened
        self.released = False
        self.released_at = None
        self.opened_at = sim.t
        self._asked = 0

    def isOpened(self):  # noqa: N802 - OpenCV's name
        self._asked += 1
        if self.sim.lose_after_open and self._asked > 1:
            return False
        return self.opened

    def read(self):
        return (self.opened and not self.sim.lose_after_open), object()

    def release(self):
        self.released = True
        self.released_at = self.sim.t
        self.sim.events.append("release")


class _Sim:
    def __init__(self):
        self.t = 0.0
        self.busy = False
        self.face = False
        self.lose_after_open = False
        self.attempts = 0  # every cv2.VideoCapture() call
        self.caps: list[_Cap] = []
        self.waits: list[tuple[str, float | None]] = []
        self.frames = 0
        self.jaw = 0.0  # the jawOpen score a seen face reports (real-``_step`` rigs)
        self.events: list[str] = []
        self.hook = lambda sim, name, timeout: None

    def clock(self):
        return self.t

    def video_capture(self, index):
        self.attempts += 1
        cap = _Cap(self, index, opened=not self.busy)
        self.caps.append(cap)
        return cap

    @property
    def opened(self):
        return [c for c in self.caps if c.opened]


def _rig(monkeypatch, *, release=True, timeout=3.0, real_step=False, **cfg_over):
    """A backend over a simulated clock and camera.

    By default ``_step`` is a stub that reports ``sim.face``. With ``real_step`` the real
    ``_step`` runs over a fake landmarker, so "a face was seen" is whatever the real frame
    path derives from a landmarker result: ``sim.face`` says whether the landmarker found
    a face and ``sim.jaw`` is that face's jawOpen score.
    """
    sim = _Sim()
    cv2 = types.ModuleType("cv2")
    cv2.VideoCapture = sim.video_capture
    cv2.cvtColor = lambda frame, code: frame
    cv2.COLOR_BGR2RGB = 0
    monkeypatch.setitem(sys.modules, "cv2", cv2)
    cfg = FacegestureConfig(enabled=True, fps=10, release_when_idle=release,
                            idle_timeout_s=timeout, **cfg_over)
    backend = FaceGestureBackend(cfg, clock=sim.clock)
    backend._stop_event = _Ev(sim, "stop")
    backend._wake = _Ev(sim, "wake")

    if real_step:
        mp = types.ModuleType("mediapipe")
        mp.Image = lambda **kw: object()
        mp.ImageFormat = SimpleNamespace(SRGB=1)
        monkeypatch.setitem(sys.modules, "mediapipe", mp)

        def detect(image):
            sim.frames += 1
            if not sim.face:
                return SimpleNamespace(face_blendshapes=[])
            jaw = SimpleNamespace(category_name="jawOpen", score=sim.jaw)
            return SimpleNamespace(face_blendshapes=[[jaw]])

        backend._build_landmarker = lambda: SimpleNamespace(detect=detect, close=lambda: None)
        return sim, backend

    backend._build_landmarker = lambda: SimpleNamespace(close=lambda: None)

    def step(*args):
        sim.frames += 1
        backend._delivered = not sim.lose_after_open
        return sim.face and backend._delivered

    monkeypatch.setattr(backend, "_step", step)
    return sim, backend


def _user_off(backend):
    """What ``pause_camera`` does before it waits (the wait is for another thread)."""
    backend._paused.set()
    backend._pauses += 1


def _user_on(backend):
    """What ``resume_camera`` does before it waits."""
    backend._paused.clear()
    backend._wake.set()


# ------------------------------------------------------------------ the backend loop


def test_releases_when_idle_retries_a_busy_camera_then_keeps_it_for_a_face(monkeypatch, caplog):
    sim, backend = _rig(monkeypatch)
    probe_waits = []
    kept_frames = []
    seen_held = []

    def hook(s, name, timeout):
        if name == "wake":
            probe_waits.append(timeout)
            if len(probe_waits) == 1:
                s.busy = True  # a call app has the camera when the first probe comes
            elif len(probe_waits) == 2:
                s.busy, s.face = False, True  # the call ended and the user is back
        elif name == "stop" and len(s.caps) == 3 and s.caps[2].opened:
            kept_frames.append(1)
            if len(kept_frames) == 100:  # 10 s: far past the 3 s probe window
                seen_held.append(backend.camera_held)
                backend.stop()

    sim.hook = hook
    with caplog.at_level(logging.DEBUG, logger="yazses.facegesture.backend"):
        backend.run()
    assert sim.attempts == 3  # open, the busy probe, the probe that found a face
    assert sim.caps[0].released  # handed back while idle
    assert not sim.caps[1].opened and sim.caps[1].released  # the busy attempt was let go
    assert probe_waits == [pytest.approx(PROBE_INTERVAL_S)] * 2  # retried after the interval
    assert seen_held == [True]  # the probe that saw a face is kept
    assert backend.camera_failure == ""  # a busy probe is not a failure to report
    assert not [r for r in caplog.records if r.levelno >= logging.WARNING]


def test_a_probe_that_finds_no_one_is_quiet_and_lets_go_after_the_short_window(
    monkeypatch, caplog
):
    sim, backend = _rig(monkeypatch)
    probes = []

    def hook(s, name, timeout):
        if name == "wake":
            probes.append(timeout)
            if len(probes) == 4:
                backend.stop()

    sim.hook = hook
    with caplog.at_level(logging.INFO, logger="yazses.facegesture.backend"):
        backend.run()
    messages = [r.getMessage() for r in caplog.records]
    assert sim.attempts == 4  # the first open and three empty probes
    assert all(c.released for c in sim.caps)
    # One "holding" and one "released" for the real hold; the probes say nothing at INFO.
    assert len([m for m in messages if "holding camera" in m]) == 1
    assert len([m for m in messages if "other applications can use it again" in m]) == 1
    for probe in sim.caps[1:]:  # the short window, not the full idle timeout
        assert probe.released_at - probe.opened_at == pytest.approx(PROBE_WINDOW_S, abs=0.2)


def test_a_probe_that_found_a_face_is_released_a_full_timeout_after_the_last_one(monkeypatch):
    sim, backend = _rig(monkeypatch, timeout=30.0)
    probe_frames = []

    def hook(s, name, timeout):
        if name == "wake" and len(s.caps) == 2:
            backend.stop()  # the second idle wait: the probe's hold has ended
        elif name == "stop" and len(s.caps) == 2 and s.caps[1].released_at is None:
            probe_frames.append(s.t)
            s.face = len(probe_frames) <= 50  # the user is there for the first 5 s only

    sim.hook = hook
    backend.run()
    last_face = probe_frames[49]
    assert sim.caps[1].released_at - last_face == pytest.approx(30.0, abs=0.5)  # not 3 s


def test_default_off_never_releases_and_never_waits_on_a_probe(monkeypatch):
    sim, backend = _rig(monkeypatch, release=False, timeout=3.0)

    def hook(s, name, timeout):
        if s.t > 200.0:
            backend.stop()

    sim.hook = hook
    sim.face = False
    backend.run()
    assert backend._new_lease_policy() is None
    assert sim.attempts == 1  # opened once, held for the whole run
    assert not [w for w in sim.waits if w[0] == "wake"]  # the idle branch never ran
    assert sim.caps[0].released  # only by the shutdown


def test_a_missing_or_truthy_but_not_true_flag_stays_off(monkeypatch):
    sim, backend = _rig(monkeypatch)
    for value in (False, None, 0, 1, "true", "yes"):
        backend._cfg = SimpleNamespace(release_when_idle=value, idle_timeout_s=3.0)
        assert backend._new_lease_policy() is None


def test_camera_off_wins_while_idle_and_nothing_is_probed(monkeypatch):
    sim, backend = _rig(monkeypatch)
    log: list[str] = []

    def hook(s, name, timeout):
        if name != "wake":
            return
        if not log:  # the first idle wait: `camera off` arrives while the camera is released
            assert timeout is not None
            _user_off(backend)
            log.append("off")
        elif log == ["off"]:  # the off branch waits for `camera on`, with no timeout
            assert timeout is None
            assert sim.attempts == 1, "an idle probe reopened a camera the user turned off"
            s.t += 5000.0  # hours of probe intervals go by
            log.append("hours")
            _user_on(backend)
        else:  # idle again after the user's `camera on` reopened it
            backend.stop()

    sim.hook = hook
    backend.run()
    assert log == ["off", "hours"]
    assert sim.attempts == 2  # the first open, then only the user's `camera on`
    assert backend.camera_failure == ""


def test_camera_off_during_a_probe_window_releases_it_and_stays_off(monkeypatch):
    sim, backend = _rig(monkeypatch)
    state = {"off": False}

    def hook(s, name, timeout):
        if name == "stop" and len(s.caps) == 2 and not state["off"]:
            state["off"] = True  # off lands in the middle of the probe's window
            _user_off(backend)
        elif name == "wake" and timeout is None:
            assert sim.attempts == 2
            s.t += 5000.0
            backend.stop()

    sim.hook = hook
    backend.run()
    assert sim.attempts == 2
    assert all(c.released for c in sim.caps)
    # No tight loop: a handful of waits, not a spin.
    assert len(sim.waits) < 400


def test_a_covered_camera_released_during_a_probe_is_not_reopened_until_uncovered(monkeypatch):
    sim, backend = _rig(monkeypatch)
    state = {"covered": False, "uncovered": False}

    def hook(s, name, timeout):
        if name == "stop" and len(s.caps) == 2 and not state["covered"]:
            state["covered"] = True  # CameraSwitch.cover() -> backend.pause_camera()
            _user_off(backend)
        elif name == "wake" and timeout is None and not state["uncovered"]:
            assert sim.attempts == 2, "reopened while covered"
            s.t += 100.0
            state["uncovered"] = True  # CameraSwitch.uncover() -> backend.resume_camera()
            _user_on(backend)
        elif name == "stop" and state["uncovered"] and len(s.caps) == 3:
            backend.stop()

    sim.hook = hook
    backend.run()
    assert sim.attempts == 3  # first open, the probe, and the uncover's reopen
    assert sim.caps[2].released  # then the shutdown release


def test_stop_during_a_probe_releases_the_probe_and_ends(monkeypatch):
    sim, backend = _rig(monkeypatch)
    real = sim.video_capture

    def stopping_open(index):
        cap = real(index)
        if sim.attempts == 2:
            backend.stop()  # stop() arrives while the probe is opening the device
        return cap

    monkeypatch.setattr(sys.modules["cv2"], "VideoCapture", stopping_open)
    backend.run()
    assert sim.attempts == 2
    assert all(c.released for c in sim.caps)
    assert not backend.camera_held
    assert backend._idle.is_set()


def test_stop_while_released_wakes_the_wait(monkeypatch):
    sim, backend = _rig(monkeypatch)

    def hook(s, name, timeout):
        if name == "wake":
            backend.stop()

    sim.hook = hook
    backend.run()
    assert sim.attempts == 1  # never probed: the stop ended the wait


def test_a_probe_that_opens_but_cannot_read_is_a_busy_camera_not_a_lost_one(monkeypatch):
    sim, backend = _rig(monkeypatch)
    probes = []

    def hook(s, name, timeout):
        if name == "wake":
            probes.append(timeout)
            s.lose_after_open = True  # from now on a device opens but reports itself closed
            if len(probes) == 3:
                backend.stop()

    sim.hook = hook
    backend.run()
    assert len(probes) == 3  # it kept retrying on the interval
    assert sim.attempts == 3  # the first open, then two probes that could not be read
    assert backend.camera_failure == ""  # nothing waits for `camera on`


def test_a_busy_camera_at_start_keeps_waiting_for_camera_on(monkeypatch):
    sim, backend = _rig(monkeypatch)
    sim.busy = True

    def hook(s, name, timeout):
        if name == "wake":
            assert timeout is None  # the ordinary wait for `camera on`, not a probe timer
            s.t += 5000.0
            backend.stop()

    sim.hook = hook
    backend.run()
    assert sim.attempts == 1  # no probing from the lease: unchanged startup behaviour


def test_idle_release_ends_an_open_hold_before_the_camera_goes(monkeypatch):
    # Real frame path, real GestureSwitch: a hold is open when the idle deadline passes
    # (min_release_frames is long enough that the debounce has not ended it), and the
    # microphone's "end" must reach the callback before the camera is released.
    sim, backend = _rig(monkeypatch, timeout=0.3, real_step=True, min_release_frames=5)
    backend._on_hold_start = lambda n: sim.events.append("start")
    backend._on_hold_end = lambda: sim.events.append("end")
    sim.face, sim.jaw = True, 0.9
    held_at_each_frame: list[bool] = []

    def hook(s, name, timeout):
        if name == "wake":
            backend.stop()
        elif name == "stop":
            held_at_each_frame.append(backend._switch.held)
            if s.frames >= 6:
                s.face = False  # the face leaves; the debounce needs 5 such frames

    sim.hook = hook
    backend.run()
    assert held_at_each_frame[-1] is True, "the hold ended by itself: the test proves nothing"
    assert sim.events == ["start", "end", "release"]


def test_a_face_in_front_of_the_real_frame_path_keeps_the_camera_past_the_timeout(monkeypatch):
    sim, backend = _rig(monkeypatch, timeout=3.0, real_step=True)
    sim.face, sim.jaw = True, 0.0  # a relaxed face: seen, but not the gesture

    def hook(s, name, timeout):
        assert name != "wake", "released while a face was in front of the camera"
        if s.t > 30.0:  # ten times the idle timeout
            backend.stop()

    sim.hook = hook
    backend.run()
    assert sim.attempts == 1
    assert sim.caps[0].released_at > 30.0  # only the shutdown released it


def test_no_face_in_the_real_frame_path_releases_the_camera_after_the_timeout(monkeypatch):
    sim, backend = _rig(monkeypatch, timeout=3.0, real_step=True)
    sim.face = False

    def hook(s, name, timeout):
        if name == "wake":
            backend.stop()

    sim.hook = hook
    backend.run()
    assert sim.caps[0].released_at == pytest.approx(3.0, abs=0.3)


def test_a_wake_up_left_over_from_while_the_camera_was_held_is_not_a_camera_on(monkeypatch):
    # `resume_camera` on a held camera finds nothing to do but leaves `_wake` set. That
    # must not turn the next idle probe into a full reopen (which would hold the camera
    # for the whole idle timeout instead of the short probe window).
    sim, backend = _rig(monkeypatch, timeout=30.0)
    stale = []

    def hook(s, name, timeout):
        if name == "stop" and not stale:
            stale.append(True)
            backend._wake.set()  # the stray wake-up, while the camera is held
        elif name == "wake" and len(s.caps) == 2:
            backend.stop()  # the second idle wait: the probe has come and gone

    sim.hook = hook
    backend.run()
    assert sim.attempts == 2  # the first open and one probe
    probe = sim.caps[1]
    assert probe.released_at - probe.opened_at == pytest.approx(PROBE_WINDOW_S, abs=0.2)


def test_a_probing_open_after_the_user_turned_the_camera_off_is_refused(monkeypatch):
    sim, backend = _rig(monkeypatch)
    _user_off(backend)
    assert backend._open_unless_paused() == (None, None)
    assert sim.attempts == 0


# ------------------------------------------------------------------ real events, real switch


def test_the_real_camera_switch_wins_over_the_idle_probe(monkeypatch):
    # Tiny intervals, real events and a real thread; the thread is always stopped and joined.
    monkeypatch.setattr(camera_lease, "PROBE_INTERVAL_S", 0.03)
    monkeypatch.setattr(camera_lease, "PROBE_WINDOW_S", 0.03)
    sim = _Sim()
    cv2 = types.ModuleType("cv2")
    cv2.VideoCapture = sim.video_capture
    monkeypatch.setitem(sys.modules, "cv2", cv2)
    cfg = FacegestureConfig(enabled=True, fps=60, release_when_idle=True, idle_timeout_s=0.05)
    backend = FaceGestureBackend(cfg)
    backend._build_landmarker = lambda: SimpleNamespace(close=lambda: None)

    def step(*args):
        backend._delivered = True
        return False

    monkeypatch.setattr(backend, "_step", step)
    switch = CameraSwitch()
    switch.register(CameraConsumer(
        name="facegesture",
        pause=backend.pause_camera,
        resume=backend.resume_camera,
        holders=lambda: ("facegesture",) if backend.camera_held else (),
        failure=lambda: backend.camera_failure,
        camera_index=lambda: backend.camera_index,
    ))
    thread = threading.Thread(target=backend.run, name="test-face-lease", daemon=True)

    def wait_for(pred, timeout=3.0):
        gate = threading.Event()
        for _ in range(int(timeout / 0.01)):
            if pred():
                return True
            gate.wait(0.01)
        return pred()

    def quiet_for(seconds, counter):
        before = counter()
        threading.Event().wait(seconds)
        return counter() == before

    try:
        thread.start()
        assert wait_for(lambda: sim.attempts >= 4)  # it opens, idles, probes and repeats
        switch.set(False)
        assert not backend.camera_held
        assert quiet_for(0.3, lambda: sim.attempts), "an idle probe reopened an OFF camera"
        before = sim.attempts
        switch.set(True)
        assert wait_for(lambda: sim.attempts > before)
        assert wait_for(lambda: sim.attempts >= before + 3)  # idling and probing again
        assert switch.cover(0)
        assert not backend.camera_held
        assert quiet_for(0.3, lambda: sim.attempts), "an idle probe reopened a covered camera"
        before = sim.attempts
        assert switch.uncover(0)
        assert wait_for(lambda: sim.attempts > before)
    finally:
        backend.stop()
        thread.join(3.0)
    assert not thread.is_alive()
    assert all(c.released for c in sim.opened)
