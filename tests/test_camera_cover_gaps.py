"""Covered camera, the two cases the first pass missed (#923).

* gaze on its own capture reads one frame per key hold, so its blank frames were never
  judged: a closed shutter was only found through a hardware signal or another reader;
* a covered camera that was then unplugged stayed "covered" for ever, although nothing
  could be learned about it any more.

Fake captures, fake models, a fake clock and generated frames: no camera is opened.
"""
from __future__ import annotations

import sys
import threading
from dataclasses import replace
from types import SimpleNamespace

import numpy as np
import pytest

from tests.test_camera_binding_reestablished import cam_a, cam_b
from tests.test_camera_own_capture_loss import GAZE, _gaze
from yazses.config import Config
from yazses.core.daemon import Daemon
from yazses.gaze.camera_binding import CameraBinding, camera_ref
from yazses.gaze.targeter import GazeTargeter
from yazses.ipc.protocol import Request
from yazses.perception.cover import (
    PROBE_BLANK,
    PROBE_CLEAR,
    PROBE_DELAY_S,
    PROBE_MAX_DELAY_S,
    PROBE_UNCLEAR,
    PROBE_UNKNOWN,
    FrameStats,
    ProbeJudge,
)
from yazses.perception.coverwatch import CoverWatch
from yazses.perception.switch import CameraConsumer, CameraSwitch
from yazses.platform.factory import get_platform
from yazses.system.doctor import _camera_cover_check
from yazses.tray import camera as tray_camera

BLACK = np.zeros((48, 64, 3), dtype=np.uint8)
WALL = np.full((48, 64, 3), 120, dtype=np.uint8)  # even and bright: no face, no cover
DIM_TEXTURED = np.zeros((48, 64, 3), dtype=np.uint8)
DIM_TEXTURED[:, ::8] = 40  # dark on average, but far from even
BETWEEN = np.full((48, 64, 3), 20, dtype=np.uint8)  # neither blank nor clearly a picture


class _Desktop:
    def focused_window(self):
        return "editor"

    def list_windows(self):
        return []

    def activate(self, window):
        raise AssertionError("nothing to focus")


class _Gaze:
    """The daemon's own registration around a real gaze backend over fake modules."""

    def __init__(
        self, monkeypatch, which="mediapipe", *, detection=True, verdicts=(), cameras=None
    ):
        self.backend, self.caps, self.clock = _gaze(monkeypatch, which)
        config = Config()
        config.camera.cover_detection = detection
        platform = replace(get_platform(), camera_cover_factory=None)
        self.daemon = Daemon(config=config, platform=platform)
        binding = None
        if cameras is not None:  # a calibration bound to the camera listed now (#924)
            def listing():
                return list(cameras)  # read on every call: tests swap the cameras

            binding = CameraBinding(camera_ref(0, cameras), listing=listing)
            self.daemon._camera_listing_fn = listing
            self.daemon._gaze_camera = binding
        self.targeter = GazeTargeter(
            self.backend, calibration=None, desktop=_Desktop(), camera=binding
        )
        self.daemon._gaze_targeter = self.targeter
        self.daemon._extra_activations = []
        monkeypatch.setattr(CoverWatch, "start", lambda self: None)  # ticked by hand
        self.daemon._register_camera_consumers()
        self.watch = self.daemon._cover_watch
        self.probes: list[tuple[int, bool, list]] = []
        self.verdicts = list(verdicts)
        self.frame = WALL
        cv2 = sys.modules["cv2"]
        make = cv2.VideoCapture

        def open_on_the_scene(index):  # a capture opened by a hold reads the same scene
            cap = make(index)
            cap.result = (True, self.frame)
            return cap

        monkeypatch.setattr(cv2, "VideoCapture", open_on_the_scene)
        if self.watch is not None:
            self.watch._clock = self.clock
            self.watch._probe = self._probe
        self.hold()  # opens the camera

    def _probe(self, index, cancelled):
        self.probes.append((index, self.backend.camera_held, self.status()["covered"]))
        return self.verdicts.pop(0) if self.verdicts else PROBE_BLANK

    def hold(self, frame=None, *, apart=2.0):
        """One key hold: one read, then a pass of the watch."""
        if frame is not None:
            self.frame = frame
        for cap in self.caps:
            cap.result = (True, self.frame)
        self.clock.now += apart
        decision = self.targeter.retarget(activate=False)
        if self.watch is not None:
            self.watch.tick()
        return decision

    def status(self):
        return self.daemon._handle_camera(Request("camera", {}))

    @property
    def reads(self):
        return sum(cap.reads for cap in self.caps)


# ---------------------------------------------------------------- gaze on its own capture


@pytest.mark.parametrize("which", GAZE)
def test_blank_holds_release_gaze_and_a_probe_confirms_the_cover(monkeypatch, which):
    gaze = _Gaze(monkeypatch, which)
    for _ in range(4):
        gaze.hold(BLACK)
    assert gaze.probes == [] and gaze.backend.camera_held  # four frames are not enough
    gaze.hold(BLACK)
    # Released first, probed second, and not called covered until the probe agreed.
    assert gaze.probes == [(0, False, [])]
    assert gaze.status()["covered"] == [0]
    assert not gaze.backend.camera_held and gaze.caps[0].releases == 1
    reads = gaze.reads
    decision = gaze.hold()
    assert gaze.reads == reads and len(gaze.caps) == 1
    assert not decision.used_gaze and decision.target == "editor"


def test_a_cover_found_from_gaze_holds_is_left_again_by_the_probe(monkeypatch):
    gaze = _Gaze(monkeypatch, verdicts=[PROBE_BLANK, PROBE_CLEAR])
    for _ in range(5):
        gaze.hold(BLACK)
    assert gaze.status()["covered"] == [0]
    gaze.frame = WALL
    gaze.clock.now += PROBE_DELAY_S
    gaze.watch.tick()
    assert gaze.status()["covered"] == [] and gaze.backend.camera_held


@pytest.mark.parametrize("verdict", [PROBE_CLEAR, PROBE_UNKNOWN, PROBE_UNCLEAR])
def test_a_probe_that_does_not_see_a_blank_picture_gives_the_camera_back(monkeypatch, verdict):
    gaze = _Gaze(monkeypatch, verdicts=[verdict])
    reopens: list[bool] = []
    gaze.daemon._camera_switch.set_before_open(lambda index, may_move: reopens.append(may_move))
    for _ in range(5):
        gaze.hold(BLACK)
    assert len(gaze.probes) == 1
    assert gaze.status()["covered"] == [] and gaze.backend.camera_held
    assert reopens == [False]  # the camera identity check still runs before the reopen
    for _ in range(4):
        gaze.hold(BLACK)
    assert len(gaze.probes) == 1  # a whole new run is needed


@pytest.mark.parametrize("frame", [WALL, DIM_TEXTURED, BETWEEN], ids=["wall", "dim", "between"])
def test_gaze_frames_that_are_not_dark_and_even_never_count(monkeypatch, frame):
    gaze = _Gaze(monkeypatch)
    for _ in range(20):
        gaze.hold(frame)
    assert gaze.probes == [] and gaze.backend.camera_held


def test_one_picture_between_blank_holds_restarts_the_gaze_run(monkeypatch):
    gaze = _Gaze(monkeypatch)
    for _ in range(3):
        for _ in range(4):
            gaze.hold(BLACK)
        gaze.hold(DIM_TEXTURED)
    assert gaze.probes == [] and gaze.backend.camera_held


def test_a_warm_up_frame_or_a_quick_burst_of_blank_holds_does_not_count(monkeypatch):
    gaze = _Gaze(monkeypatch)
    gaze.hold(BLACK, apart=3600.0)
    gaze.hold(WALL)
    for _ in range(12):
        gaze.hold(BLACK, apart=0.4)  # enough frames, under five seconds from the first
    assert gaze.probes == []
    gaze.hold(BLACK)
    assert len(gaze.probes) == 1


def test_blank_holds_hours_apart_still_add_up(monkeypatch):
    gaze = _Gaze(monkeypatch)
    for _ in range(5):
        gaze.hold(BLACK, apart=3600.0)
    assert gaze.status()["covered"] == [0]


def test_camera_on_forgets_the_gaze_run(monkeypatch):
    gaze = _Gaze(monkeypatch)
    for _ in range(4):
        gaze.hold(BLACK)
    gaze.daemon._camera_switch.set(True)
    for _ in range(4):
        gaze.hold(BLACK)
    assert gaze.probes == []


def test_with_detection_off_gaze_frames_are_not_looked_at(monkeypatch):
    gaze = _Gaze(monkeypatch, detection=False)
    for _ in range(30):
        gaze.hold(BLACK)
    assert gaze.watch is None and gaze.backend._frame_observer is None
    assert gaze.backend.camera_held and len(gaze.caps) == 1
    assert gaze.status()["covered"] == []


def test_camera_off_during_the_confirming_probe_wins(monkeypatch):
    gaze = _Gaze(monkeypatch)
    probing = threading.Event()

    def probe(index, cancelled):
        probing.set()
        pause = threading.Event()
        for _ in range(500):
            if cancelled():
                break
            pause.wait(0.01)
        return PROBE_BLANK

    gaze.watch._probe = probe
    for _ in range(4):
        gaze.hold(BLACK)
    holder = threading.Thread(target=gaze.hold, daemon=True)
    holder.start()
    try:
        assert probing.wait(3.0)
        gaze.daemon._camera_switch.set(False)
    finally:
        gaze.watch.stop()
        holder.join(3.0)
    assert not holder.is_alive()
    status = gaze.status()
    assert status["state"] == "off" and status["covered"] == []
    assert not gaze.backend.camera_held and len(gaze.caps) == 1


# ---------------------------------------------------------- checks that confirm nothing


def _checks_at(gaze, holds, *, frame=BLACK, apart=2.0):
    """The numbers (from 1) of those of the next *holds* holds that ran a check."""
    at = []
    for number in range(1, holds + 1):
        before = len(gaze.probes)
        gaze.hold(frame, apart=apart)
        if len(gaze.probes) > before:
            at.append(number)
    return at


@pytest.mark.parametrize("apart", [2.0, 3600.0], ids=["seconds", "hours"])
@pytest.mark.parametrize("verdict", [PROBE_UNCLEAR, PROBE_UNKNOWN, PROBE_CLEAR])
def test_each_check_that_confirms_nothing_needs_a_longer_run_up_to_a_cap(
    monkeypatch, verdict, apart
):
    gaze = _Gaze(monkeypatch, verdicts=[verdict] * 10)
    assert _checks_at(gaze, 95, apart=apart) == [5, 15, 35, 65, 95]
    assert gaze.backend.camera_held and gaze.status()["covered"] == []


def test_the_longer_run_has_to_last_longer_too(monkeypatch):
    gaze = _Gaze(monkeypatch, verdicts=[PROBE_UNCLEAR] * 10)
    assert _checks_at(gaze, 5) == [5]
    # Ten holds are enough by count after 4.5 s; the run also has to span 10 s.
    assert _checks_at(gaze, 30, apart=0.5) == [21]


@pytest.mark.parametrize("reset", ["gaze picture", "another reader's picture", "camera on"])
def test_a_picture_or_camera_on_ends_the_longer_runs(monkeypatch, reset):
    gaze = _Gaze(monkeypatch, verdicts=[PROBE_UNCLEAR] * 10)
    assert _checks_at(gaze, 15) == [5, 15]
    if reset == "gaze picture":
        gaze.hold(WALL)
    elif reset == "another reader's picture":
        gaze.watch.observe(0, WALL)
    else:
        gaze.daemon._camera_switch.set(True)
    assert _checks_at(gaze, 5) == [5]


def test_a_confirmed_cover_ends_the_longer_runs(monkeypatch):
    gaze = _Gaze(monkeypatch, verdicts=[PROBE_UNCLEAR, PROBE_BLANK, PROBE_CLEAR])
    assert _checks_at(gaze, 15) == [5, 15]
    assert gaze.status()["covered"] == [0]
    gaze.clock.now += PROBE_DELAY_S
    gaze.watch.tick()
    assert gaze.status()["covered"] == []
    assert _checks_at(gaze, 5) == [5]


def test_letting_go_of_another_camera_keeps_the_longer_run(monkeypatch):
    cameras = [cam_a(0)]
    gaze = _Gaze(monkeypatch, cameras=cameras, verdicts=[PROBE_UNCLEAR] * 10)
    assert _checks_at(gaze, 5) == [5]
    cameras[:] = [cam_b(0)]
    gaze.hold()
    cameras[:] = [cam_a(0)]
    assert _checks_at(gaze, 10) == [10]


# ------------------------------------------------- blank holds and the calibrated camera


def _released_once(gaze):
    """No capture is ever released twice."""
    return all(cap.releases <= 1 for cap in gaze.caps)


@pytest.mark.parametrize("which", GAZE)
def test_a_blank_run_does_not_outlive_a_camera_gaze_let_go_as_not_calibrated(monkeypatch, which):
    cameras = [cam_a(0)]
    gaze = _Gaze(monkeypatch, which, cameras=cameras)
    for _ in range(4):
        gaze.hold(BLACK)
    cameras[:] = [cam_b(0)]  # another camera took the index
    gaze.hold()
    assert not gaze.backend.camera_held and gaze.caps[0].releases == 1
    assert gaze.probes == []
    cameras[:] = [cam_a(0)]
    gaze.hold(BLACK)  # one frame from the camera that came back is not a fifth
    assert gaze.probes == [] and gaze.backend.camera_held
    for _ in range(4):
        gaze.hold(BLACK)
    assert len(gaze.probes) == 1 and _released_once(gaze)


def test_a_camera_swapped_during_the_fifth_blank_read_is_not_probed(monkeypatch):
    cameras = [cam_a(0)]
    gaze = _Gaze(monkeypatch, cameras=cameras)
    for _ in range(4):
        gaze.hold(BLACK)
    read = gaze.caps[0].read

    def swapping_read():
        cameras[:] = [cam_b(0)]
        return read()

    gaze.caps[0].read = swapping_read
    gaze.hold(BLACK)
    assert gaze.probes == []  # the camera there now is one gaze must not open
    assert not gaze.backend.camera_held and len(gaze.caps) == 1
    assert gaze.caps[0].releases == 1 and gaze.status()["covered"] == []


@pytest.mark.parametrize("verdict", [PROBE_UNCLEAR, PROBE_CLEAR, PROBE_BLANK])
def test_a_camera_swapped_during_a_check_is_released_once_and_not_reopened(monkeypatch, verdict):
    cameras = [cam_a(0)]
    gaze = _Gaze(monkeypatch, cameras=cameras)

    def probe(index, cancelled):
        gaze.probes.append((index, gaze.backend.camera_held, []))
        cameras[:] = [cam_b(0)]
        return PROBE_CLEAR if len(gaze.probes) > 1 else verdict

    gaze.watch._probe = probe
    for _ in range(5):
        gaze.hold(BLACK)
    if verdict == PROBE_BLANK:  # confirmed: a later look at it finds a picture
        assert gaze.status()["covered"] == [0]
        gaze.clock.now += PROBE_DELAY_S
        gaze.watch.tick()
    assert gaze.status()["covered"] == []
    probes = len(gaze.probes)
    gaze.hold(BLACK)  # the uncover reopened the index; this hold lets it go
    assert not gaze.backend.camera_held
    opened = len(gaze.caps)
    for _ in range(40):
        gaze.hold(BLACK)
    assert len(gaze.caps) == opened and len(gaze.probes) == probes
    assert not gaze.backend.camera_held and _released_once(gaze)
    assert "released" in gaze.status()["failures"]["gaze"]


# ---------------------------------------------------------------- the switch and the judge


def _owner(switch, log):
    switch.register(CameraConsumer(
        "gaze", lambda: log.append("pause"), lambda: log.append("resume"),
        camera_index=lambda: 0,
    ))


def test_a_release_for_a_check_is_not_reported_as_covered():
    switch, log = CameraSwitch(), []
    _owner(switch, log)
    assert switch.cover(0, confirmed=False) is True
    assert switch.released == (0,) and switch.covered == ()
    assert switch.status().as_payload()["covered"] == []
    late: list[str] = []
    _owner(switch, late)
    assert late == ["pause"]
    assert switch.confirm(0) is True and switch.covered == (0,)
    assert switch.confirm(0) is False and switch.confirm(3) is False
    switch.set(False)
    assert switch.released == () and switch.confirm(0) is False


@pytest.mark.parametrize("last,verdict", [
    (FrameStats(3.0, 1.0), PROBE_BLANK),
    (FrameStats(20.0, 3.0), PROBE_UNCLEAR),
    (FrameStats(14.0, 7.0), PROBE_UNCLEAR),
    (FrameStats(90.0, 40.0), PROBE_UNCLEAR),  # one picture is not yet "clear"
])
def test_a_probe_ending_on_anything_but_a_blank_frame_is_not_blank(last, verdict):
    judge = ProbeJudge()
    judge.feed(FrameStats(3.0, 1.0))
    judge.feed(last)
    assert judge.verdict == verdict


# ---------------------------------------------------------------- covered, then unreadable


class _Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def _covered_rig(*, signal=None):
    switch, log = CameraSwitch(), []
    _owner(switch, log)
    clock, probes, verdicts = _Clock(), [], []

    def probe(index, cancelled):
        probes.append(index)
        return verdicts.pop(0)

    watch = CoverWatch(switch, probe=probe, signal=signal, clock=clock)
    for _ in range(25):
        watch.observe(0, BLACK)
        clock.now += 0.25
    watch.tick()
    assert switch.covered == (0,)

    def probe_once(verdict):
        verdicts.append(verdict)
        before = len(probes)
        clock.now += PROBE_MAX_DELAY_S
        watch.tick()
        assert len(probes) == before + 1
        return switch.status().as_payload()

    return SimpleNamespace(
        switch=switch, log=log, watch=watch, clock=clock, probes=probes,
        verdicts=verdicts, probe=probe_once,
    )


def test_a_covered_camera_that_stops_answering_is_reported_as_unreadable():
    rig = _covered_rig()
    for _ in range(2):
        assert "unreadable" not in rig.probe(PROBE_UNKNOWN)
    status = rig.probe(PROBE_UNKNOWN)
    assert status["covered"] == [0] and status["unreadable"] == [0]
    assert rig.log == ["pause"]  # still released
    assert rig.probes == [0, 0, 0]  # and no other camera was tried
    status = rig.probe(PROBE_BLANK)  # it answers again, still covered
    assert status["covered"] == [0] and "unreadable" not in status
    for _ in range(2):
        assert "unreadable" not in rig.probe(PROBE_UNKNOWN)  # consecutive ones count
    rig.probe(PROBE_UNKNOWN)
    status = rig.probe(PROBE_CLEAR)
    assert status["covered"] == [] and "unreadable" not in status
    assert rig.log == ["pause", "resume"]


def test_unreadable_probes_keep_the_backoff():
    rig = _covered_rig()
    for wait in (PROBE_DELAY_S, 10.0, 20.0, PROBE_MAX_DELAY_S, PROBE_MAX_DELAY_S):
        rig.verdicts.append(PROBE_UNKNOWN)
        before = len(rig.probes)
        rig.clock.now += wait - 0.5
        rig.watch.tick()
        assert len(rig.probes) == before
        rig.clock.now += 0.6
        rig.watch.tick()
        assert len(rig.probes) == before + 1


def test_camera_on_forgets_that_a_camera_was_unreadable():
    rig = _covered_rig()
    for _ in range(3):
        rig.probe(PROBE_UNKNOWN)
    rig.switch.set(True)
    assert "unreadable" not in rig.switch.status().as_payload()
    assert rig.switch.cover(0) is True
    assert "unreadable" not in rig.switch.status().as_payload()


def test_a_hardware_signal_that_answers_closed_ends_the_unreadable_report():
    state: dict[str, bool | None] = {"closed": None}
    rig = _covered_rig(signal=lambda index: state["closed"])
    for _ in range(3):
        rig.probe(PROBE_UNKNOWN)
    state["closed"] = True
    rig.watch.tick()
    status = rig.switch.status().as_payload()
    assert status["covered"] == [0] and "unreadable" not in status


UNREADABLE = {
    "state": "on", "holders": [], "consumers": ["gaze"], "covered": [0], "unreadable": [0],
}


def test_camera_status_says_it_cannot_check(capsys):
    from yazses import cli

    cli._echo_camera(UNREADABLE)
    out = capsys.readouterr().out
    assert "cannot be checked" in out and "not readable" in out
    assert "resumes when it is uncovered" not in out and "yazses camera on" in out


def test_the_tray_says_it_cannot_check():
    entry = tray_camera.camera_entry({"camera": UNREADABLE})
    assert entry is not None and entry.covered
    assert "cannot be checked" in entry.indicator and "not readable" in entry.indicator


def test_doctor_says_it_cannot_check():
    cfg = Config()
    cfg.facegesture.enabled = True
    cfg.camera.cover_detection = True
    client = SimpleNamespace(call=lambda method, **kw: dict(UNREADABLE))
    platform = SimpleNamespace(
        camera_cover_factory=None,
        lifecycle=SimpleNamespace(is_running=lambda: True),
        ipc_client_factory=lambda socket: client,
        paths=SimpleNamespace(ipc_socket="unused"),
    )
    row = _camera_cover_check(cfg, platform, ("Camera", "OK", ""))
    assert row is not None and row[1] == "WARN"
    assert "cannot be checked" in row[2] and "not readable" in row[2]
    assert "uncover it and it comes back" not in row[2]


def test_doctor_names_a_covered_camera_beside_the_unreadable_one():
    cfg = Config()
    cfg.facegesture.enabled = True
    cfg.camera.cover_detection = True
    row = _camera_cover_check(
        cfg, None, ("Camera", "OK", ""), daemon_covered=[0, 1], daemon_unreadable=[1]
    )
    assert row is not None and row[1] == "WARN"
    assert "camera 1 looked covered and now cannot be checked" in row[2]
    assert "camera 0 looks covered" in row[2]
    assert "camera 0, 1" not in row[2] and "yazses camera on" in row[2]


def test_status_health_says_it_cannot_check():
    from yazses.facegesture.backend import FaceGestureBackend
    from yazses.handsfree.observability import facts_from_payload, health_rows

    config = Config()
    config.facegesture.enabled = True
    daemon = Daemon(config=config, platform=get_platform())
    daemon._extra_activations = [FaceGestureBackend(config.facegesture)]
    switch = daemon._camera_switch
    _owner(switch, [])
    switch.cover(0)
    switch.set_unreadable(0, True)
    payload = daemon._handsfree_payload()
    assert payload is not None
    row = next(
        r for r in health_rows(facts_from_payload(payload)) if r.label == "Hands-free perception"
    )
    assert "cannot be checked" in row.reason and "not readable" in row.reason
    assert "yazses camera on" in row.remedy
