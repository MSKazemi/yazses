"""A saved camera is found again by name or by-id path, not only by its old index (#924).

``camera use --save`` wrote ``[camera] device`` and nothing read it: after a reboot or a
replug the saved index could be another camera. The handle is now looked up before any
camera feature is built, on a listing that opens nothing. Missing or ambiguous falls back
to the configured index and says so.

A fake sysfs tree and fake listings only: no camera, no OpenCV, no real /sys.
"""
from __future__ import annotations

import dataclasses
import inspect
import logging
import types
from pathlib import Path

import pytest
from typer.testing import CliRunner

from yazses import cli
from yazses.config import Config, load_config
from yazses.core.daemon import Daemon
from yazses.gaze.calibrate import CalibrationMap
from yazses.gaze.camera_binding import calibration_camera_id, configured_gaze_camera_id
from yazses.gaze.store import calibration_path, save_calibration
from yazses.gaze.topology import CalibrationContext
from yazses.ipc.protocol import Request
from yazses.perception.devices import CameraDevice, list_without_opening, stable_handle
from yazses.perception.saved import camera_key, resolve_saved_camera, use_saved_camera
from yazses.platform import get_platform

BY_ID = "/dev/v4l/by-id/usb-Logitech_C920_SERIAL123-video-index0"
C920_OLD = CameraDevice(2, "Logitech C920", (BY_ID, "/dev/video2"))
C920 = CameraDevice(0, "Logitech C920", (BY_ID, "/dev/video0"))
OTHER = CameraDevice(2, "Integrated Camera", ("/dev/video2",))


def _cfg(device=BY_ID, index=2, **features) -> Config:
    cfg = Config()
    cfg.camera.device, cfg.camera.index = device, index
    for section in (cfg.gaze, cfg.facegesture, cfg.perception):
        section.camera_index = index
    cfg.facegesture.enabled = features.get("face", True)
    return cfg


def _indices(cfg):
    return (cfg.gaze.camera_index, cfg.facegesture.camera_index, cfg.perception.camera_index)


def _listing(*devices):
    return lambda: list(devices)


# ------------------------------------------------------------------ the lookup


@pytest.mark.parametrize("saved", [BY_ID, "logitech c920"])
def test_a_saved_camera_is_found_at_its_new_index(saved):
    cfg = _cfg(saved)
    found = use_saved_camera(cfg, _listing(C920, OTHER))
    assert found is not None and found.found and found.note() == ""
    assert _indices(cfg) == (0, 0, 0)
    assert cfg.camera.index == 2  # what the file says is not rewritten


@pytest.mark.parametrize("saved, devices, problem", [
    (BY_ID, [OTHER], "missing"),
    ("Logitech C920", [], "missing"),
    # a fragment is not the saved camera
    ("Logitech", [C920], "missing"),
    ("USB Camera", [CameraDevice(0, "USB Camera"), CameraDevice(4, "USB Camera")], "ambiguous"),
])
def test_missing_or_ambiguous_keeps_the_configured_index_and_says_so(saved, devices, problem):
    cfg = _cfg(saved)
    found = use_saved_camera(cfg, _listing(*devices))
    assert found is not None and found.problem == problem
    assert _indices(cfg) == (2, 2, 2)
    assert "using camera index 2" in found.note() and "yazses camera list" in found.note()
    assert "SERIAL123" not in found.note()


def test_a_listing_that_raises_is_reported_not_raised():
    def boom():
        raise OSError("sysfs gone")

    cfg = _cfg()
    found = use_saved_camera(cfg, boom)
    assert found is not None and found.problem == "unreadable" and found.note()
    assert _indices(cfg) == (2, 2, 2)


def test_no_saved_device_lists_nothing_and_changes_nothing():
    def never():
        raise AssertionError("listed cameras with no saved device")

    cfg = _cfg(device="", index=-1)
    cfg.gaze.camera_index, cfg.perception.camera_index = 3, 5
    before = dataclasses.asdict(cfg)
    assert use_saved_camera(cfg, never) is None
    assert dataclasses.asdict(cfg) == before


def test_without_sysfs_nothing_is_probed(tmp_path: Path):
    assert list_without_opening(tmp_path / "absent", tmp_path / "absent2") is None
    cfg = _cfg()
    found = use_saved_camera(cfg, lambda: None)
    assert found is not None and found.problem == "unchecked" and found.note() == ""
    assert _indices(cfg) == (2, 2, 2)


def test_the_listing_reads_a_fake_sysfs_tree(tmp_path: Path):
    sys_root, by_id, dev = tmp_path / "sys", tmp_path / "by-id", tmp_path / "dev"
    (sys_root / "video0").mkdir(parents=True)
    (sys_root / "video0" / "name").write_text("Logitech C920\n", encoding="utf-8")
    dev.mkdir()
    (dev / "video0").write_text("", encoding="utf-8")
    by_id.mkdir()
    link = by_id / "usb-Logitech_C920-video-index0"
    link.symlink_to(dev / "video0")
    listed = list_without_opening(sys_root, by_id)
    assert listed is not None and stable_handle(listed[0]) == str(link)
    found = resolve_saved_camera(_cfg(str(link)), lambda: listed)
    assert found is not None and found.found and found.index == 0


def test_the_stable_handle_is_never_dev_video_n():
    assert stable_handle(C920) == BY_ID
    assert stable_handle(OTHER) == "Integrated Camera"


# ------------------------------------------------------------------ calibration identity


def test_a_camera_keeps_its_identity_across_an_index_change():
    assert camera_key(C920, [C920]) == camera_key(C920_OLD, [C920_OLD])
    assert camera_key(C920, [C920]) != camera_key(OTHER, [OTHER])
    assert "SERIAL123" not in camera_key(C920, [C920])
    twins = [CameraDevice(0, "USB Camera"), CameraDevice(4, "USB Camera")]
    assert camera_key(twins[0], twins) != camera_key(twins[1], twins)


def test_the_calibration_camera_id():
    # nothing saved: the index, as before
    assert calibration_camera_id(2, saved=None, stored="2") == "2"
    found = resolve_saved_camera(_cfg(), _listing(C920, OTHER))
    mine = camera_key(C920, [C920, OTHER])
    assert calibration_camera_id(0, saved=found, stored="") == mine
    assert calibration_camera_id(0, saved=found, stored=mine) == mine
    # made before identities were recorded: the saved index is still accepted
    assert calibration_camera_id(0, saved=found, stored="2") == "2"
    # the saved camera is gone and another one sits at its index
    missing = resolve_saved_camera(_cfg(), _listing(OTHER))
    for stored in ("2", mine):
        assert calibration_camera_id(2, saved=missing, stored=stored) != stored
    nothing = resolve_saved_camera(_cfg(), _listing())
    assert calibration_camera_id(2, saved=nothing, stored="2") != "2"


def test_clearing_the_saved_camera_keeps_a_calibration_of_the_same_camera():
    mine = camera_key(C920, [C920])
    assert calibration_camera_id(0, saved=None, stored=mine, listing=_listing(C920)) == mine
    assert calibration_camera_id(2, saved=None, stored=mine, listing=_listing(OTHER)) == "2"


def test_the_read_only_report_changes_nothing(tmp_path: Path):
    cfg = _cfg()
    save_calibration(_identity(), tmp_path, CalibrationContext(camera_id="2"))
    assert configured_gaze_camera_id(cfg, tmp_path, _listing(C920)) == "2"
    assert configured_gaze_camera_id(cfg, tmp_path, _listing(OTHER)) != "2"
    assert _indices(cfg) == (2, 2, 2)


def _identity() -> CalibrationMap:
    import numpy as np

    return CalibrationMap(A=np.array([[1.0, 0.0, 0.0], [0.0, 1.0, 0.0]]))


# ------------------------------------------------------------------ the daemon


class _Owner:
    camera_held = False
    camera_failure = ""

    def __init__(self, index):
        self.camera_index = index

    def pause_camera(self):
        pass

    def resume_camera(self):
        pass

    def set_camera_index(self, index):
        self.camera_index = index


def _daemon(cfg, *devices):
    d = Daemon(config=cfg, platform=get_platform())
    d._camera_listing_fn = _listing(*devices)
    d._camera_enumerator_fn = _listing(*devices)
    d._saved_camera = d._resolve_saved_camera(cfg)
    d._extra_activations = [_Owner(cfg.facegesture.camera_index)]
    d._register_camera_consumers()
    return d


def _status(d):
    return d._handle_camera(Request("camera", {"action": "status"}))


def test_the_daemon_starts_on_the_saved_camera_and_names_it():
    d = _daemon(_cfg(), C920, OTHER)
    reply = _status(d)
    assert reply["active"] == {"index": 0, "name": "Logitech C920", "saved": True}
    assert reply["indexes"] == [0] and "notes" not in reply


def test_a_missing_saved_camera_is_visible_in_the_log_and_status(caplog):
    with caplog.at_level(logging.WARNING):
        d = _daemon(_cfg(), OTHER)
    assert "was not found" in caplog.text and "SERIAL123" not in caplog.text
    reply = _status(d)
    assert reply["active"] == {"index": 2, "name": "Integrated Camera", "fallback": True}
    assert "was not found" in reply["notes"][0]
    # the user picking a camera replaces the start-up note
    used = d._handle_camera(Request("camera", {"action": "use", "target": "integrated"}))
    assert "notes" not in used and used["active"]["name"] == "Integrated Camera"


def test_a_saved_camera_with_no_consumer_still_reports_why():
    d = Daemon(config=_cfg(), platform=get_platform())
    d._camera_listing_fn = _listing()
    d._saved_camera = d._resolve_saved_camera(d._config)
    d._register_camera_consumers()
    assert "was not found" in _status(d)["notes"][0]


def test_with_every_camera_feature_off_the_saved_camera_is_not_looked_up():
    def never():
        raise AssertionError("looked up a camera nothing uses")

    cfg = _cfg(face=False)
    d = Daemon(config=cfg, platform=get_platform())
    d._camera_listing_fn = never
    assert d._resolve_saved_camera(cfg) is None


def test_a_lookup_that_blows_up_never_stops_the_daemon(monkeypatch, caplog):
    def boom(*_a, **_k):
        raise RuntimeError("unexpected")

    monkeypatch.setattr("yazses.perception.saved.use_saved_camera", boom)
    d = Daemon(config=_cfg(), platform=get_platform())
    with caplog.at_level(logging.WARNING):
        assert d._resolve_saved_camera(d._config) is None
    assert "could not be looked up" in caplog.text


def test_the_saved_camera_is_resolved_before_any_camera_feature_is_built():
    source = inspect.getsource(Daemon._build_pipeline)
    resolved = source.index("self._resolve_saved_camera(cfg)")
    for builder in ("_build_perception_source", "_build_gaze_targeter",
                    "_build_activation_sources"):
        assert resolved < source.index(f"self.{builder}(cfg)")


# ------------------------------------------------------------------ the command line


@pytest.fixture()
def env(tmp_path, monkeypatch):
    cfg = tmp_path / "config.toml"
    cfg.write_text("", encoding="utf-8")
    monkeypatch.setattr(cli, "get_platform", lambda: types.SimpleNamespace(
        paths=types.SimpleNamespace(config_file=cfg, data_dir=tmp_path,
                                    ipc_socket=tmp_path / "s")))
    monkeypatch.setattr(cli, "_camera_call", lambda action, **_p: {
        "ok": True, "state": "on", "holders": [], "consumers": []})

    def devices(*listing):
        monkeypatch.setattr("yazses.perception.devices.default_enumerator",
                            lambda *a, **k: (lambda: list(listing)))

    return types.SimpleNamespace(cfg=cfg, data=tmp_path, devices=devices)


def _run(*args):
    return CliRunner().invoke(cli.app, ["camera", *args])


def test_save_without_a_by_id_link_remembers_the_name(env):
    env.devices(OTHER)
    result = _run("use", "2", "--save")
    assert result.exit_code == 0, result.output
    assert load_config(env.cfg).camera.device == "Integrated Camera"
    assert "calibration" not in result.output


def test_save_warns_when_a_name_cannot_tell_two_cameras_apart(env):
    env.devices(CameraDevice(0, "USB Camera", ("/dev/video0",)),
                CameraDevice(4, "USB Camera", ("/dev/video4",)))
    result = _run("use", "4", "--save")
    assert result.exit_code == 0, result.output
    assert load_config(env.cfg).camera.device == "USB Camera"
    assert "cannot be told apart" in result.output


def test_save_points_at_recalibration_and_leaves_the_calibration_alone(env):
    save_calibration(_identity(), env.data)
    before = calibration_path(env.data).read_bytes()
    env.devices(C920)
    result = _run("use", "0", "--save")
    assert "yazses gaze calibrate" in result.output
    assert calibration_path(env.data).read_bytes() == before


@pytest.mark.parametrize("active, unsaved", [
    ({"index": 0, "name": "Logitech C920", "saved": True}, False),
    ({"index": 2, "name": "Integrated Camera", "fallback": True}, False),
    ({"index": 0, "name": "Logitech C920"}, True),
])
def test_status_wording_for_the_camera_found_at_start(env, monkeypatch, active, unsaved):
    monkeypatch.setattr(cli, "_camera_call", lambda action, **_p: {
        "ok": True, "state": "on", "holders": [], "consumers": ["facegesture"],
        "active": active, "notes": ["A note for the user."]})
    result = _run("status")
    assert result.exit_code == 0, result.output
    assert ("not saved" in result.output) is unsaved
    assert ("not the saved camera" in result.output) is bool(active.get("fallback"))
    assert "A note for the user." in result.output
