"""A gaze calibration belongs to one camera (#924).

``yazses camera use`` moves gaze to another webcam while the daemon runs. The stored map was
fitted on the old one, so applying it to the new camera's samples answers confidently with
the wrong window, and implicit refinement would let the new camera's clicks rewrite the old
camera's map. While the live camera differs: no routing, no refinement; switching back
restores both. The stored file is never touched.

Everything is faked: no camera, no X server, no click hook.
"""
from __future__ import annotations

import dataclasses
import logging
import types
from pathlib import Path

import numpy as np
import pytest

from yazses.config import Config
from yazses.core.daemon import Daemon
from yazses.gaze.calibrate import CalibrationMap
from yazses.gaze.confidence import GazeSample
from yazses.gaze.display import current_context
from yazses.gaze.store import calibration_path, save_calibration
from yazses.gaze.topology import Display, DisplayTopology
from yazses.ipc.protocol import Request
from yazses.perception.devices import CameraDevice
from yazses.platform import get_platform

SHIFT = CalibrationMap(A=np.array([[1.0, 0.0, 600.0], [0.0, 1.0, 0.0]]))

CAM_A = CameraDevice(0, "Camera A", ("/dev/v4l/by-id/usb-A-video-index0", "/dev/video0"))
CAM_B = CameraDevice(2, "Camera B", ("/dev/v4l/by-id/usb-B-video-index0", "/dev/video2"))


class Provider:
    def current_topology(self):
        return DisplayTopology((Display("DP-1", 0, 0, 1000, 1000, primary=True),))


class Desktop:
    def __init__(self):
        self.activated: list[object] = []

    def focused_window(self):
        return "editor"

    def list_windows(self):
        return [("editor", 0, 0, 500, 1000), ("browser", 500, 0, 500, 1000)]

    def activate(self, window):
        self.activated.append(window)


class Backend:
    """Own-capture gaze backend: x=100, which SHIFT maps into the browser."""

    name = "fake"

    def __init__(self):
        self.index = 0
        self.samples = 0
        self.during_sample = None

    def estimate_sample(self):
        self.samples += 1
        if self.during_sample is not None:
            self.during_sample()
        return GazeSample(100.0, 500.0, 0.9)

    def set_camera_index(self, index):
        self.index = index

    def pause_camera(self):
        pass

    def resume_camera(self):
        pass

    camera_index = property(lambda self: self.index)
    camera_held = False
    camera_failure = ""

    def close(self):
        pass


@pytest.fixture
def rig(monkeypatch, tmp_path: Path):
    desktop, backend = Desktop(), Backend()
    monkeypatch.setattr("yazses.gaze.desktop.build_desktop", lambda: desktop)
    monkeypatch.setattr("yazses.gaze.display.build_topology_provider", Provider)
    monkeypatch.setattr("yazses.gaze.factory.build_gaze", lambda _cfg, perception=None: backend)

    def build(devices=(CAM_A, CAM_B), camera_id="0", cfg=None):
        save_calibration(SHIFT, tmp_path, current_context(camera_id=camera_id, provider=Provider()))
        cfg = cfg or Config()
        cfg.gaze.enabled = True
        cfg.gaze.route_dictation = True
        base = get_platform()
        platform = dataclasses.replace(base, paths=dataclasses.replace(base.paths, data_dir=tmp_path))
        daemon = Daemon(config=cfg, platform=platform)
        listing = list(devices)
        daemon._camera_enumerator_fn = lambda: list(listing)
        daemon._camera_listing_fn = lambda: list(listing)
        daemon._saved_camera = daemon._resolve_saved_camera(cfg)
        daemon._gaze_targeter = daemon._build_gaze_targeter(cfg)
        daemon._register_camera_consumers()
        return daemon, listing

    return types.SimpleNamespace(build=build, desktop=desktop, backend=backend, data=tmp_path)


def _use(daemon, target):
    reply = daemon._handle_camera(Request("camera", {"action": "use", "target": target}))
    assert reply["ok"], reply
    return reply


def test_another_camera_does_not_use_the_old_calibration_and_switching_back_restores(rig, caplog):
    daemon, _ = rig.build()
    targeter = daemon._gaze_targeter
    stored = calibration_path(rig.data).read_bytes()
    assert targeter.retarget().target == "browser"

    rig.desktop.activated.clear()
    with caplog.at_level(logging.WARNING):
        reply = _use(daemon, "Camera B")
        decision = targeter.retarget()
    assert not decision.used_gaze and decision.target == "editor"
    assert rig.desktop.activated == []
    assert any("another camera" in note for note in reply.get("notes", []))
    assert "another camera" in caplog.text

    reply = _use(daemon, "Camera A")
    assert targeter.retarget().target == "browser"
    assert "notes" not in reply
    assert calibration_path(rig.data).read_bytes() == stored


def test_a_switch_while_the_camera_is_off_is_judged_too(rig):
    daemon, _ = rig.build()
    daemon._handle_camera(Request("camera", {"action": "off"}))
    _use(daemon, "Camera B")
    daemon._handle_camera(Request("camera", {"action": "on"}))
    assert not daemon._gaze_targeter.retarget().used_gaze


def test_a_sample_that_straddles_a_switch_is_not_routed(rig):
    daemon, _ = rig.build()
    rig.backend.during_sample = lambda: _use(daemon, "Camera B")
    assert not daemon._gaze_targeter.retarget().used_gaze
    assert rig.desktop.activated == []


def test_a_different_camera_that_took_the_calibrated_index_does_not_match(rig):
    """Replug: camera B now sits at index 0, where A was when the daemon started."""
    daemon, listing = rig.build()
    listing[:] = [dataclasses.replace(CAM_B, index=0)]
    _use(daemon, "Camera B")
    assert not daemon._gaze_targeter.retarget().used_gaze


def test_the_same_camera_on_a_new_index_still_matches(rig):
    daemon, listing = rig.build()
    listing[:] = [dataclasses.replace(CAM_A, index=4)]
    _use(daemon, "Camera A")
    assert daemon._gaze_targeter.retarget().used_gaze


def test_without_a_device_listing_the_index_decides(rig):
    daemon, listing = rig.build(devices=())
    listing[:] = [CameraDevice(0, "Camera 0"), CameraDevice(1, "Camera 1")]
    _use(daemon, "1")
    assert not daemon._gaze_targeter.retarget().used_gaze
    _use(daemon, "0")
    assert daemon._gaze_targeter.retarget().used_gaze


# --------------------------------------------------------------------------- #
# Implicit refinement
# --------------------------------------------------------------------------- #


class Observer:
    def start(self, on_click):
        self.click = on_click

    def stop(self):
        pass


class Lease:
    def __init__(self):
        self.sample = None

    def start(self):
        pass

    def stop(self):
        pass

    def latest(self):
        return self.sample


def _refinement(rig):
    from yazses.gaze.camera_binding import CameraBinding, CameraRef
    from yazses.gaze.refine_runtime import build_refinement_runtime, refinement_status_payload
    from yazses.gaze.targeter import GazeTargeter

    binding = CameraBinding(CameraRef(0))
    lease = Lease()
    perception = types.SimpleNamespace(consumer=lambda _n: lease)
    save_calibration(SHIFT, rig.data)
    cfg = Config()
    cfg.gaze_refine.enabled = True
    now = [100.0]
    runtime, reason = build_refinement_runtime(
        cfg.gaze_refine,
        targeter=GazeTargeter(Backend(), SHIFT, Desktop(), camera=binding),
        perception=perception,
        gaze_on_shared_source=True,
        observer_factory=Observer,
        data_dir=rig.data,
        calibration_verified=True,
        spawn=lambda _body: None,
        clock=lambda: now[0],
        camera=binding,
    )
    assert runtime is not None, reason
    payload = lambda: refinement_status_payload(enabled=True, runtime=runtime, reason=reason)  # noqa: E731
    return binding, lease, runtime, now, payload


def _gaze_at(t):
    from yazses.perception.signals import GazeSignal

    return types.SimpleNamespace(gaze=GazeSignal(raw_x=100.0, raw_y=500.0, confidence=0.9,
                                                 timestamp_s=t))


def _click(t):
    from yazses.gaze.clicks import ClickEvent

    return ClickEvent(x=700.0, y=500.0, timestamp_s=t)


def test_refinement_pairs_nothing_from_another_camera_and_resumes_on_the_calibrated_one(rig):
    from yazses.gaze.camera_binding import CameraRef

    binding, lease, runtime, now, payload = _refinement(rig)
    lease.sample = _gaze_at(99.9)
    assert runtime.capture.handle_click(_click(100.0)).association is None  # ring still empty
    assert runtime.service.poll()
    assert payload()["active"]

    binding.select(CameraRef(2))
    now[0] = 101.0
    lease.sample = _gaze_at(100.9)
    assert not runtime.service.poll()
    assert runtime.capture.handle_click(_click(101.0)).association is None
    assert runtime.refiner.status().train_samples == 0
    assert runtime.refiner.status().holdout_samples == 0
    status = payload()
    assert not status["active"] and "another camera" in status["reason"]

    binding.select(CameraRef(0))
    # Nothing the other camera saw survives the switch back.
    assert runtime.capture.handle_click(_click(101.0)).association is None
    now[0] = 102.0
    lease.sample = _gaze_at(101.9)
    assert runtime.service.poll()
    assert runtime.capture.handle_click(_click(102.0)).association is not None
    assert payload()["active"]


def test_a_promotion_is_refused_while_the_live_camera_differs(rig):
    from yazses.gaze.camera_binding import CameraRef

    binding, _lease, runtime, _now, _payload = _refinement(rig)
    binding.select(CameraRef(2))
    from yazses.gaze.refine import RefinementOutcome

    before = calibration_path(rig.data).read_bytes()
    assert runtime.refiner.evaluate().outcome is RefinementOutcome.STALE_CONTEXT
    assert calibration_path(rig.data).read_bytes() == before
