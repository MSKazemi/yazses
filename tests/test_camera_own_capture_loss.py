"""A camera feature on its own capture: cover release, and a camera that stops answering.

Two audit findings on the camera switch (#923, #924), both on the *own-capture* path, where a
feature holds a device itself instead of leasing the shared source:

* the L2CS gaze backend reported no ``camera_index``, so the switch could not match it to a
  covered camera and never released it;
* an unplugged or dead camera stayed "held, no failure" forever, because only the shared
  source (``perception/camera.py``) turned a run of failed reads into a release.

Every capture, model and clock here is a fake. No camera is opened.
"""
from __future__ import annotations

import sys
import threading
import types
from types import SimpleNamespace

import pytest

from yazses.config import Config, FacegestureConfig, GazeConfig
from yazses.core.daemon import Daemon
from yazses.facegesture.backend import FaceGestureBackend
from yazses.gaze.targeter import GazeTargeter
from yazses.perception.camera import STALL_TIMEOUT_S, ReadStall
from yazses.platform.factory import get_platform

GAZE = ("mediapipe", "l2cs")
OK = (True, object())
DROPPED = (False, None)


class _Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


class _Cap:
    """A fake ``cv2.VideoCapture``: ``result`` is what the next read says."""

    def __init__(self, result=OK):
        self.result = result
        self.opened = True
        self.releases = 0
        self.reads = 0

    def isOpened(self):
        return self.opened

    def read(self):
        self.reads += 1
        if isinstance(self.result, Exception):
            raise self.result
        return self.result

    def release(self):
        self.releases += 1


def _gaze(monkeypatch, which):
    """A gaze backend built by its real constructor over fake heavy modules."""
    caps: list[_Cap] = []
    cv2 = types.ModuleType("cv2")
    cv2.VideoCapture = lambda i: caps.append(_Cap()) or caps[-1]
    cv2.cvtColor = lambda frame, code: frame
    cv2.COLOR_BGR2RGB = 4
    monkeypatch.setitem(sys.modules, "cv2", cv2)
    config = GazeConfig(enabled=True, camera_index=0, model_path="/nonexistent/fake.task")
    if which == "l2cs":
        torch = types.ModuleType("torch")
        torch.device = lambda name: name
        l2cs = types.ModuleType("l2cs")
        l2cs.Pipeline = lambda **kw: SimpleNamespace(step=lambda frame: None)
        monkeypatch.setitem(sys.modules, "torch", torch)
        monkeypatch.setitem(sys.modules, "l2cs", l2cs)
        from yazses.gaze.l2cs import L2csGazeBackend as cls
    else:
        mp = types.ModuleType("mediapipe")
        mp.Image = lambda **kw: object()
        mp.ImageFormat = SimpleNamespace(SRGB=1)
        tasks = types.ModuleType("mediapipe.tasks")
        python = types.ModuleType("mediapipe.tasks.python")
        python.BaseOptions = lambda **kw: kw
        vision = types.ModuleType("mediapipe.tasks.python.vision")
        vision.FaceLandmarkerOptions = lambda **kw: kw
        vision.RunningMode = SimpleNamespace(IMAGE="image")
        vision.FaceLandmarker = SimpleNamespace(
            create_from_options=lambda opts: SimpleNamespace(
                detect=lambda image: SimpleNamespace(face_landmarks=[])
            )
        )
        tasks.python = python
        python.vision = vision
        for name, mod in {
            "mediapipe": mp, "mediapipe.tasks": tasks, "mediapipe.tasks.python": python,
            "mediapipe.tasks.python.vision": vision,
        }.items():
            monkeypatch.setitem(sys.modules, name, mod)
        from yazses.gaze.mediapipe_backend import MediapipeGazeBackend as cls
    backend = cls(config)
    clock = _Clock()
    backend._clock = clock
    return backend, caps, clock


def _switch_over(backend):
    """The daemon's own camera registration around *backend* as the gaze targeter."""
    daemon = Daemon(config=Config(), platform=get_platform())
    daemon._gaze_targeter = GazeTargeter(backend, calibration=None, desktop=None)
    daemon._extra_activations = []
    daemon._register_camera_consumers()
    return daemon._camera_switch


# ------------------------------------------------------------------ the pure rule


def test_a_read_stall_needs_both_the_count_and_the_time():
    stall = ReadStall(min_reads=3, timeout_s=5.0)
    assert not stall.failed(0.0)
    assert not stall.failed(100.0)  # long enough, too few
    assert stall.failed(100.0)
    stall.good()
    assert not any(stall.failed(200.0 + i) for i in range(5))  # enough reads, only 4 s
    assert stall.failed(205.0)


def test_a_read_stall_counts_only_so_much_of_one_pause():
    stall = ReadStall(timeout_s=5.0, max_step_s=1.0)
    assert not stall.failed(0.0)
    assert not stall.failed(3600.0)  # a suspend: one second of it
    assert not any(stall.failed(3600.0 + i) for i in (1, 2, 3))
    assert stall.failed(3604.0)


def test_a_read_stall_still_ends_when_every_read_is_slow():
    stall = ReadStall(timeout_s=5.0, max_step_s=1.0)
    assert [stall.failed(10.0 * i) for i in range(6)] == [False] * 5 + [True]


# ------------------------------------------------------------------ covered camera


@pytest.mark.parametrize("which", GAZE)
def test_a_covered_camera_releases_either_gaze_backend(monkeypatch, which):
    backend, caps, _clock = _gaze(monkeypatch, which)
    switch = _switch_over(backend)
    backend.estimate()
    assert switch.held_indices() == (0,)
    assert switch.cover(0) is True
    assert caps[0].releases == 1 and not backend.camera_held
    assert switch.held_indices() == ()
    assert switch.uncover(0) is True
    assert backend.camera_held and len(caps) == 2


# ------------------------------------------------------------------ gaze: dead camera


def _holds(backend, clock, n, *, apart=2.0):
    """*n* hold-starts, *apart* seconds from each other: one read each."""
    for _ in range(n):
        clock.now += apart
        backend.estimate()


@pytest.mark.parametrize("which", GAZE)
@pytest.mark.parametrize("failure", [DROPPED, (True, None), OSError("device gone")])
def test_gaze_gives_up_a_camera_that_stops_delivering(monkeypatch, which, failure):
    backend, caps, clock = _gaze(monkeypatch, which)
    switch = _switch_over(backend)
    backend.estimate()
    caps[0].result = failure
    for _ in range(8):
        clock.now += 2.0
        try:
            backend.estimate()
        except OSError:
            pass  # a raising driver still reaches the caller, as before
        if not backend.camera_held:
            break
    assert not backend.camera_held
    assert caps[0].releases == 1
    assert "delivered no frame" in backend.camera_failure
    status = switch.status()
    assert status.holders == () and "delivered no frame" in status.failures["gaze"]


@pytest.mark.parametrize("which", GAZE)
def test_gaze_needs_five_failed_holds_not_fewer(monkeypatch, which):
    backend, caps, clock = _gaze(monkeypatch, which)
    backend.estimate()
    caps[0].result = DROPPED
    _holds(backend, clock, 4, apart=600.0)  # a long idle between holds changes nothing
    assert backend.camera_held and backend.camera_failure == ""
    _holds(backend, clock, 1)
    assert not backend.camera_held


@pytest.mark.parametrize("which", GAZE)
def test_gaze_keeps_a_camera_that_only_drops_frames_now_and_then(monkeypatch, which):
    backend, caps, clock = _gaze(monkeypatch, which)
    backend.estimate()
    for _ in range(10):
        caps[0].result = DROPPED
        _holds(backend, clock, 4)
        caps[0].result = OK
        _holds(backend, clock, 1)
    assert backend.camera_held and caps[0].releases == 0 and backend.camera_failure == ""


@pytest.mark.parametrize("which", GAZE)
def test_gaze_warm_up_failures_in_a_tight_loop_do_not_release(monkeypatch, which):
    backend, caps, clock = _gaze(monkeypatch, which)
    backend.estimate()
    caps[0].result = DROPPED
    # Calibration reads back to back: many failures inside the window are warm-up.
    _holds(backend, clock, 100, apart=(STALL_TIMEOUT_S - 1.0) / 100)
    assert backend.camera_held
    caps[0].result = OK
    _holds(backend, clock, 1)
    assert backend.camera_held and len(caps) == 1


@pytest.mark.parametrize("which", GAZE)
def test_gaze_releases_at_once_a_capture_that_reports_itself_closed(monkeypatch, which):
    backend, caps, _clock = _gaze(monkeypatch, which)
    backend.estimate()
    caps[0].result, caps[0].opened = DROPPED, False
    backend.estimate()
    assert not backend.camera_held and "disconnected" in backend.camera_failure


@pytest.mark.parametrize("which", GAZE)
@pytest.mark.parametrize("retry", ["camera on", "next hold after the backoff"])
def test_gaze_reopens_a_lost_camera_on_a_later_retry(monkeypatch, which, retry):
    backend, caps, clock = _gaze(monkeypatch, which)
    switch = _switch_over(backend)
    backend.estimate()
    caps[0].result = DROPPED
    _holds(backend, clock, 5)
    assert not backend.camera_held
    backend.estimate()  # straight away: still backing off, nothing reopens
    assert len(caps) == 1
    if retry == "camera on":
        switch.set(True)  # already ON: retries the owner that reports a failure
    else:
        backend._open_retry_at = 0.0  # the backoff has passed
        backend.estimate()
    assert len(caps) == 2 and backend.camera_held and backend.camera_failure == ""
    # The new device starts with a clean count.
    caps[1].result = DROPPED
    _holds(backend, clock, 4)
    assert backend.camera_held


@pytest.mark.parametrize("which", GAZE)
def test_gaze_failures_before_camera_off_do_not_count_against_the_new_device(monkeypatch, which):
    backend, caps, clock = _gaze(monkeypatch, which)
    backend.estimate()
    caps[0].result = DROPPED
    _holds(backend, clock, 4)
    backend.pause_camera()
    backend.resume_camera()
    caps[1].result = DROPPED
    _holds(backend, clock, 1)
    assert backend.camera_held


@pytest.mark.parametrize("which", GAZE)
@pytest.mark.parametrize("how", ["pause_camera", "close"])
def test_gaze_release_from_another_thread_waits_for_the_read_and_happens_once(
    monkeypatch, which, how
):
    backend, caps, clock = _gaze(monkeypatch, which)
    backend.estimate()
    caps[0].result = DROPPED
    _holds(backend, clock, 4)
    entered, gate = threading.Event(), threading.Event()

    def slow_read():
        entered.set()
        gate.wait(2.0)
        assert caps[0].releases == 0, "released under a read in progress"
        return DROPPED

    caps[0].read = slow_read
    clock.now += STALL_TIMEOUT_S
    errors: list[BaseException] = []

    def hold():
        try:
            backend.estimate()
        except BaseException as exc:  # noqa: BLE001 - surfaced on the test thread
            errors.append(exc)

    reader = threading.Thread(target=hold, daemon=True)
    reader.start()
    assert entered.wait(2.0)
    other = threading.Thread(target=getattr(backend, how), daemon=True)
    other.start()
    other.join(0.1)
    gate.set()
    reader.join(3.0)
    other.join(3.0)
    assert not reader.is_alive() and not other.is_alive() and errors == []
    assert caps[0].releases == 1 and not backend.camera_held


# ------------------------------------------------------------------ face switch: dead camera


class _FaceRig:
    """A running face switch over a fake camera and a clock that moves per read."""

    def __init__(self, monkeypatch, script, *, step_s=0.5):
        """*script(read_number, cap_number)* is what that read returns."""
        mp = types.ModuleType("mediapipe")
        mp.Image = lambda **kw: object()
        mp.ImageFormat = SimpleNamespace(SRGB=1)
        monkeypatch.setitem(sys.modules, "mediapipe", mp)
        self.clock = _Clock()
        self.caps: list[_Cap] = []
        self.backend = FaceGestureBackend(
            FacegestureConfig(enabled=True, fps=60), clock=self.clock
        )
        self.backend._interval = 0.001
        self.backend._build_landmarker = lambda: SimpleNamespace(
            detect=lambda image: SimpleNamespace(face_blendshapes=[]), close=lambda: None
        )
        rig = self

        class _Scripted(_Cap):
            def read(self):
                number, self.reads = self.reads, self.reads + 1
                rig.clock.now += step_s
                result = script(number, len(rig.caps) - 1)
                if result == "closed":
                    self.opened = False
                    return DROPPED
                if isinstance(result, Exception):
                    raise result
                return result

        def open_camera():
            self.caps.append(_Scripted())
            self.backend._camera_failure = ""
            self.backend._camera_open = True
            self.backend._idle.clear()
            return self.caps[-1], SimpleNamespace(cvtColor=lambda f, c: f, COLOR_BGR2RGB=0)

        self.backend._open_camera = open_camera
        self.thread = threading.Thread(target=self.backend.run, daemon=True)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.backend.stop()
        self.thread.join(3.0)
        assert not self.thread.is_alive()

    def wait(self, predicate, timeout=3.0):
        tick = threading.Event()
        for _ in range(int(timeout / 0.005)):
            if predicate():
                return True
            tick.wait(0.005)
        return predicate()


@pytest.mark.parametrize("failure", [DROPPED, (True, None), OSError("device gone")])
def test_face_switch_gives_up_a_camera_that_stops_delivering(monkeypatch, failure):
    with _FaceRig(monkeypatch, lambda n, cap: OK if n < 3 or cap else failure) as rig:
        backend = rig.backend
        assert rig.wait(lambda: "delivered no frame" in backend.camera_failure)
        assert not backend.camera_held and rig.caps[0].releases == 1
        assert rig.thread.is_alive()  # waiting for a retry, model still loaded
        reads = rig.caps[0].reads
        # 3 good reads, then failures 0.5 s apart until they have lasted the timeout.
        assert reads == 3 + int(STALL_TIMEOUT_S / 0.5) + 1
        threading.Event().wait(0.05)
        assert len(rig.caps) == 1  # nothing reopens by itself

        backend.resume_camera()  # `yazses camera on`
        assert backend.camera_held and backend.camera_failure == ""
        assert len(rig.caps) == 2
    assert rig.caps[0].releases == 1 and rig.caps[1].releases == 1


def test_face_switch_keeps_a_camera_through_warm_up_and_dropped_frames(monkeypatch):
    def script(n, _cap):
        # 4.5 s of warm-up failures, then runs of nine drops (4.5 s) between good frames.
        return DROPPED if n < 9 or n % 10 else OK

    with _FaceRig(monkeypatch, script) as rig:
        assert rig.wait(lambda: rig.caps and rig.caps[0].reads > 200)
        assert rig.backend.camera_held and rig.backend.camera_failure == ""
        assert len(rig.caps) == 1 and rig.caps[0].releases == 0


def test_face_switch_does_not_count_one_dropped_frame_after_a_long_gap(monkeypatch):
    # A suspend or a starved thread: far apart in time, but only one read failed.
    with _FaceRig(monkeypatch, lambda n, _c: DROPPED if n % 2 else OK, step_s=60.0) as rig:
        assert rig.wait(lambda: rig.caps and rig.caps[0].reads > 20)
        assert rig.backend.camera_held and rig.backend.camera_failure == ""


def test_face_switch_does_not_count_a_suspend_between_two_failed_reads(monkeypatch):
    # A clock that counts the sleep (Windows): failures either side of it, then frames.
    def script(n, _cap):
        if n == 3:
            rig.clock.now += 3600.0
        return DROPPED if 2 <= n < 6 else OK

    rig = _FaceRig(monkeypatch, script)
    with rig:
        assert rig.wait(lambda: rig.caps and rig.caps[0].reads > 20)
        assert rig.backend.camera_held and rig.backend.camera_failure == ""
        assert len(rig.caps) == 1 and rig.caps[0].releases == 0


def test_an_earlier_camera_on_does_not_reopen_a_camera_lost_afterwards(monkeypatch):
    dead = threading.Event()

    def script(_n, cap):
        return DROPPED if dead.is_set() and not cap else OK

    with _FaceRig(monkeypatch, script) as rig:
        assert rig.wait(lambda: rig.caps and rig.caps[0].reads > 2)
        rig.backend.resume_camera()  # a redundant `camera on` while all is well
        dead.set()
        assert rig.wait(lambda: rig.caps[0].releases == 1)
        threading.Event().wait(0.1)
        assert len(rig.caps) == 1 and not rig.backend.camera_held
        assert "delivered no frame" in rig.backend.camera_failure
        rig.backend.resume_camera()
        assert len(rig.caps) == 2 and rig.backend.camera_held


def test_face_switch_releases_at_once_a_capture_that_reports_itself_closed(monkeypatch):
    with _FaceRig(monkeypatch, lambda n, cap: OK if n < 2 or cap else "closed") as rig:
        assert rig.wait(lambda: "disconnected" in rig.backend.camera_failure)
        assert not rig.backend.camera_held and rig.caps[0].reads == 3


def test_face_switch_closes_an_open_hold_when_the_camera_dies(monkeypatch):
    events: list[str] = []
    rig = _FaceRig(monkeypatch, lambda n, _c: OK if n < 6 else DROPPED)
    rig.backend._on_hold_start = lambda n: events.append("start")
    rig.backend._on_hold_end = lambda: events.append("end")
    real = rig.backend._blendshapes

    def mouth_open_while_the_camera_works(*args):
        shapes = real(*args)
        return {"jawOpen": 0.9} if rig.caps[0].reads <= 6 else shapes

    rig.backend._blendshapes = mouth_open_while_the_camera_works
    with rig:
        assert rig.wait(lambda: rig.backend.camera_failure != "")
        assert events == ["start", "end"]


def test_camera_status_and_camera_on_cover_a_lost_face_switch_camera(monkeypatch):
    with _FaceRig(monkeypatch, lambda n, cap: OK if n < 2 or cap else DROPPED) as rig:
        daemon = Daemon(config=Config(), platform=get_platform())
        daemon._extra_activations = [rig.backend]
        daemon._register_camera_consumers()
        switch = daemon._camera_switch
        assert rig.wait(lambda: "facegesture" in switch.status().failures)
        assert switch.status().holders == () and switch.held_indices() == ()
        switch.set(True)  # already ON: the retry
        status = switch.status()
        assert status.holders == ("facegesture",) and status.failures == {}


@pytest.mark.parametrize("how", ["stop", "pause_camera"])
def test_face_switch_loss_racing_stop_or_camera_off_releases_once(monkeypatch, how):
    entered, gate = threading.Event(), threading.Event()

    def script(n, cap):
        if n < 2 or cap:
            return OK
        if n >= 12:  # the read that would complete the stall: hold it for the other call
            entered.set()
            gate.wait(2.0)
        return DROPPED

    with _FaceRig(monkeypatch, script) as rig:
        assert entered.wait(3.0)
        other = threading.Thread(target=getattr(rig.backend, how), daemon=True)
        other.start()
        other.join(0.05)
        gate.set()
        other.join(3.0)
        assert not other.is_alive()
        assert rig.wait(lambda: not rig.backend.camera_held)
        if how == "pause_camera":
            rig.backend.resume_camera()
            assert rig.wait(lambda: rig.backend.camera_held)
            assert len(rig.caps) == 2
    assert [cap.releases for cap in rig.caps] == [1] * len(rig.caps)
