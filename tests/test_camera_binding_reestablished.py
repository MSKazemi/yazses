"""The gaze calibration's camera is re-established on every reopen, not only on `use` (#924).

Review of the first #924 fix reproduced three ways to type dictation into the window a
*different* camera's gaze points at:

1. A replug moved the calibrated camera A to another index and camera B took A's old one.
   ``camera off``/``on``, the tray's Retry or the gaze backend's own reopen opened B, and
   gaze went on routing with A's map while ``camera status`` still named A.
2. After ``camera use --clear``, a calibration tied to camera A was applied to camera B when
   the screen layout could not be read (the context check says only "unverified").
3. A calibration recorded before cameras were identified ("0") was silently accepted for
   whichever camera was saved later at that index.

Everything is faked: the device listing, the gaze backend, the desktop. No camera, no X.
"""
from __future__ import annotations

import dataclasses
import sys
import threading
import types
from pathlib import Path

import numpy as np
import pytest

from yazses.config import Config
from yazses.core.daemon import Daemon
from yazses.gaze.calibrate import CalibrationMap
from yazses.gaze.camera_binding import (
    CameraBinding,
    CameraRef,
    camera_ref,
    legacy_calibration_refused,
    refuse_legacy_calibration,
)
from yazses.gaze.confidence import GazeSample
from yazses.gaze.display import current_context
from yazses.gaze.store import (
    RefinementInfo,
    calibration_path,
    load_calibration_record,
    promote_refinement,
    rollback_calibration,
    save_calibration,
)
from yazses.gaze.topology import Display, DisplayTopology
from yazses.ipc.protocol import Request
from yazses.perception.devices import CameraDevice
from yazses.perception.saved import camera_key
from yazses.perception.switch import CameraConsumer, CameraSwitch
from yazses.platform import get_platform

SHIFT = CalibrationMap(A=np.array([[1.0, 0.0, 600.0], [0.0, 1.0, 0.0]]))

A_PATH = "/dev/v4l/by-id/usb-Vendor_CamA_SERIALAAA-video-index0"
B_PATH = "/dev/v4l/by-id/usb-Vendor_CamB_SERIALBBB-video-index0"


def cam_a(index: int) -> CameraDevice:
    return CameraDevice(index, "Camera A", (A_PATH, f"/dev/video{index}"))


def cam_b(index: int) -> CameraDevice:
    return CameraDevice(index, "Camera B", (B_PATH, f"/dev/video{index}"))


KEY_A = camera_key(cam_a(0), [cam_a(0)])


class Provider:
    """A readable screen layout."""

    def current_topology(self):
        return DisplayTopology((Display("DP-1", 0, 0, 1000, 1000, primary=True),))


class Unreadable:
    """A session whose layout cannot be read: the context check can only say UNVERIFIED."""

    def current_topology(self):
        return DisplayTopology()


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
        self.opens = 0

    def estimate_sample(self):
        return GazeSample(100.0, 500.0, 0.9)

    def set_camera_index(self, index):
        self.index = index

    def pause_camera(self):
        pass

    def resume_camera(self):
        self.opens += 1

    camera_index = property(lambda self: self.index)
    camera_held = False
    camera_failure = ""

    def close(self):
        pass


@pytest.fixture
def rig(monkeypatch, tmp_path: Path):
    desktop, backend = Desktop(), Backend()
    provider: list[object] = [Provider()]
    monkeypatch.setattr("yazses.gaze.desktop.build_desktop", lambda: desktop)
    monkeypatch.setattr("yazses.gaze.display.build_topology_provider", lambda: provider[0])
    monkeypatch.setattr("yazses.gaze.factory.build_gaze", lambda _cfg, perception=None: backend)

    def build(devices, *, stored: str | None, saved: str = "", saved_index: int = 0,
              no_listing: bool = False, activations: tuple[object, ...] = ()):
        if stored is not None:  # None: keep the calibration file already there
            save_calibration(
                SHIFT, tmp_path, current_context(camera_id=stored, provider=Provider())
            )
        cfg = Config()
        cfg.gaze.enabled = True
        cfg.gaze.route_dictation = True
        if saved:
            cfg.camera.device, cfg.camera.index = saved, saved_index
            for section in (cfg.gaze, cfg.facegesture, cfg.perception):
                section.camera_index = saved_index
        backend.index = cfg.gaze.camera_index
        base = get_platform()
        platform = dataclasses.replace(base, paths=dataclasses.replace(base.paths, data_dir=tmp_path))
        daemon = Daemon(config=cfg, platform=platform)
        listing = list(devices)
        daemon._camera_enumerator_fn = lambda: list(listing)
        daemon._camera_listing_fn = (lambda: None) if no_listing else (lambda: list(listing))
        daemon._saved_camera = daemon._resolve_saved_camera(cfg)
        backend.index = cfg.gaze.camera_index
        daemon._gaze_targeter = daemon._build_gaze_targeter(cfg)
        daemon._extra_activations = list(activations)
        daemon._register_camera_consumers()
        return daemon, listing

    return types.SimpleNamespace(
        build=build, desktop=desktop, backend=backend, data=tmp_path, provider=provider
    )


def _camera(daemon, action, **params):
    return daemon._handle_camera(Request("camera", {"action": action, **params}))


def _routes(daemon) -> bool:
    return daemon._gaze_targeter.retarget().used_gaze


# --------------------------------------------------------------------------- finding 1


@pytest.mark.parametrize("reopen", [
    ["off", "on"],   # the reproduced path
    ["on"],          # the tray's Retry / `camera on` while already on
])
def test_a_reopen_after_a_replug_follows_the_saved_camera(rig, reopen):
    daemon, listing = rig.build([cam_a(0), cam_b(2)], stored=KEY_A, saved=A_PATH)
    assert _routes(daemon)

    listing[:] = [cam_b(0), cam_a(2)]  # A moved to index 2, B took index 0
    for action in reopen:
        reply = _camera(daemon, action)
    assert rig.backend.index == 2, "the owners must be re-pointed at A before reopening"
    assert reply["active"] == {"index": 2, "name": "Camera A", "saved": True}
    assert _routes(daemon)


@pytest.mark.parametrize("reopen", [["off", "on"], ["on"]])
def test_a_reopen_without_the_calibrated_camera_keeps_the_focused_window(rig, reopen):
    daemon, listing = rig.build([cam_a(0), cam_b(2)], stored=KEY_A, saved=A_PATH)
    listing[:] = [cam_b(0)]  # A unplugged, B now at A's index
    for action in reopen:
        reply = _camera(daemon, action)
    assert not _routes(daemon)
    assert rig.desktop.activated == []
    assert reply["active"]["name"] == "Camera B"
    assert reply["active"].get("saved") is not True
    notes = " ".join(reply.get("notes", []))
    assert "not connected" in notes and "another camera" in notes
    assert "SERIAL" not in str(reply)


def test_a_backend_reopen_on_its_own_never_routes_with_another_cameras_map(rig):
    """No switch call at all: the gaze backend lost A and reopened index 0, now B."""
    daemon, listing = rig.build([cam_a(0), cam_b(2)], stored=KEY_A, saved=A_PATH)
    assert _routes(daemon)
    rig.desktop.activated.clear()
    listing[:] = [cam_b(0), cam_a(2)]
    assert not _routes(daemon)
    assert rig.desktop.activated == []
    listing[:] = []  # lost, nothing to identify: closed, not "same index, so fine"
    assert not _routes(daemon)
    listing[:] = [cam_a(0)]  # A back where it was
    assert _routes(daemon)


def test_without_a_saved_camera_a_replug_pauses_gaze_and_moves_nothing(rig):
    daemon, listing = rig.build([cam_a(0), cam_b(2)], stored="0")
    assert _routes(daemon)
    listing[:] = [cam_b(0), cam_a(2)]
    _camera(daemon, "off")
    _camera(daemon, "on")
    assert rig.backend.index == 0  # nothing saved, nothing chosen: no camera is followed
    assert not _routes(daemon)


def test_a_session_choice_is_followed_on_reopen(rig):
    daemon, listing = rig.build([cam_a(0), cam_b(2)], stored="0")
    _camera(daemon, "use", target="Camera B")
    assert rig.backend.index == 2
    listing[:] = [cam_b(1), cam_a(0)]
    reply = _camera(daemon, "on")
    assert rig.backend.index == 1 and reply["active"]["name"] == "Camera B"
    assert not _routes(daemon)  # still not the calibrated camera
    _camera(daemon, "use", target="Camera A")
    assert _routes(daemon)


def test_a_platform_without_a_listing_behaves_as_before(rig):
    daemon, _ = rig.build([CameraDevice(0, "Camera 0"), CameraDevice(1, "Camera 1")],
                          stored="0", no_listing=True)
    assert _routes(daemon)
    _camera(daemon, "off")
    reply = _camera(daemon, "on")
    assert rig.backend.index == 0 and _routes(daemon)
    assert "notes" not in reply


def test_an_unchanged_camera_is_not_reopened_by_camera_on(rig):
    daemon, _ = rig.build([cam_a(0), cam_b(2)], stored=KEY_A, saved=A_PATH)
    opens = rig.backend.opens
    reply = _camera(daemon, "on")
    assert rig.backend.opens == opens
    assert reply["active"] == {"index": 0, "name": "Camera A", "saved": True}
    assert "notes" not in reply


def test_the_binding_fails_closed_when_the_camera_cannot_be_identified():
    devices: list[CameraDevice] | None = [cam_a(0)]

    def listing():
        if devices == "boom":
            raise OSError("sysfs gone")
        return None if devices is None else list(devices)

    binding = CameraBinding(camera_ref(0, devices), listing=listing)
    token = binding.token(verify=True)
    assert token is not None
    devices = [cam_b(0)]
    assert binding.token(verify=True) is None and binding.note()
    devices = None
    assert binding.token(verify=True) is None
    devices = "boom"  # type: ignore[assignment]
    assert binding.token(verify=True) is None
    devices = [cam_a(0)]
    again = binding.token(verify=True)
    assert again is not None and again != token  # samples from before the loss are void
    assert binding.note() == ""


def test_a_binding_known_by_index_only_reads_no_listing():
    def never():
        raise AssertionError("listed cameras for an index-only binding")

    binding = CameraBinding(CameraRef(0), listing=never)
    assert binding.token(verify=True) is not None
    assert binding.select(CameraRef(1)) is False


def test_refinement_context_reverifies_the_camera():
    from yazses.gaze.refine_runtime import _CameraContext

    devices = [cam_a(0)]
    binding = CameraBinding(camera_ref(0, devices), listing=lambda: list(devices))
    context = _CameraContext(binding, None)
    assert context() and context.confirm()
    devices[:] = [cam_b(0)]
    assert not context()
    assert not context.confirm()


# --------------------------------------------------------------------------- finding 2


@pytest.mark.parametrize("no_listing", [False, True])
def test_a_calibration_tied_to_another_camera_is_refused_with_an_unreadable_layout(
    rig, no_listing
):
    rig.provider[0] = Unreadable()
    daemon, _ = rig.build([cam_b(0)], stored=KEY_A, no_listing=no_listing)
    assert daemon._gaze_targeter is None
    reply = _camera(daemon, "status")
    assert any("another camera" in n for n in reply.get("notes", []))


def test_a_calibration_tied_to_the_live_camera_still_works_with_an_unreadable_layout(rig):
    rig.provider[0] = Unreadable()
    daemon, _ = rig.build([cam_a(0)], stored=KEY_A)
    assert daemon._gaze_targeter is not None and _routes(daemon)


# --------------------------------------------------------------------------- finding 3


def test_a_legacy_calibration_is_trusted_with_a_note_that_says_so(rig):
    daemon, _ = rig.build([cam_b(0)], stored="0", saved=B_PATH)
    assert _routes(daemon)
    notes = " ".join(_camera(daemon, "status").get("notes", []))
    assert "before cameras were identified" in notes and "yazses gaze calibrate" in notes


def test_a_camera_saved_after_a_legacy_calibration_does_not_inherit_it(rig):
    save_calibration(SHIFT, rig.data, current_context(camera_id="0", provider=Provider()))
    refuse_legacy_calibration(rig.data)
    assert legacy_calibration_refused(rig.data)
    daemon, _ = rig.build([cam_b(0)], stored=None, saved=B_PATH)
    assert daemon._gaze_targeter is None
    notes = " ".join(_camera(daemon, "status").get("notes", []))
    assert "yazses gaze calibrate" in notes


def test_the_mark_lasts_until_a_new_calibration(tmp_path: Path):
    save_calibration(SHIFT, tmp_path, current_context(camera_id="0", provider=Provider()))
    refuse_legacy_calibration(tmp_path)
    assert legacy_calibration_refused(tmp_path)
    save_calibration(SHIFT, tmp_path, current_context(camera_id=KEY_A, provider=Provider()))
    assert not legacy_calibration_refused(tmp_path)
    calibration_path(tmp_path).unlink()
    assert not legacy_calibration_refused(tmp_path)


def test_saving_a_camera_over_a_legacy_calibration_stops_trusting_it(monkeypatch, tmp_path):
    from typer.testing import CliRunner

    from yazses import cli
    from yazses.config import load_config

    config = tmp_path / "config.toml"
    config.write_text("", encoding="utf-8")
    monkeypatch.setattr(cli, "get_platform", lambda: types.SimpleNamespace(
        paths=types.SimpleNamespace(config_file=config, data_dir=tmp_path,
                                    ipc_socket=tmp_path / "s")))
    monkeypatch.setattr(cli, "_camera_call", lambda action, **_p: {
        "ok": True, "state": "on", "holders": [], "consumers": []})
    monkeypatch.setattr("yazses.perception.devices.default_enumerator",
                        lambda *a, **k: (lambda: [cam_b(0)]))
    monkeypatch.setattr("yazses.gaze.camera_binding.list_without_opening", lambda: [cam_b(0)])
    save_calibration(SHIFT, tmp_path, current_context(camera_id="0", provider=Provider()))
    before = calibration_path(tmp_path).read_bytes()

    result = CliRunner().invoke(cli.app, ["camera", "use", "0", "--save"])
    assert result.exit_code == 0, result.output
    assert "before cameras were identified" in result.output
    assert load_config(config).camera.device == B_PATH
    assert legacy_calibration_refused(tmp_path)
    assert calibration_path(tmp_path).read_bytes() == before  # kept, not deleted


def test_saving_over_a_calibration_tied_to_a_camera_leaves_it_alone(monkeypatch, tmp_path):
    from typer.testing import CliRunner

    from yazses import cli

    config = tmp_path / "config.toml"
    config.write_text("", encoding="utf-8")
    monkeypatch.setattr(cli, "get_platform", lambda: types.SimpleNamespace(
        paths=types.SimpleNamespace(config_file=config, data_dir=tmp_path,
                                    ipc_socket=tmp_path / "s")))
    monkeypatch.setattr(cli, "_camera_call", lambda action, **_p: {
        "ok": True, "state": "on", "holders": [], "consumers": []})
    monkeypatch.setattr("yazses.perception.devices.default_enumerator",
                        lambda *a, **k: (lambda: [cam_a(0)]))
    save_calibration(SHIFT, tmp_path, current_context(camera_id=KEY_A, provider=Provider()))
    result = CliRunner().invoke(cli.app, ["camera", "use", "0", "--save"])
    assert result.exit_code == 0, result.output
    assert not legacy_calibration_refused(tmp_path)


# --------------------------------------------------------------------------- the reports


def test_the_privacy_statement_names_the_mark():
    from yazses.gaze.store import CAMERA_UNKNOWN_FILENAME

    page = Path(__file__).resolve().parents[1] / "docs" / "privacy-statement.md"
    assert CAMERA_UNKNOWN_FILENAME in page.read_text(encoding="utf-8")


def _report_cfg(device: str = "") -> Config:
    cfg = Config()
    cfg.gaze.enabled = True
    cfg.camera.device = device
    return cfg


def test_doctor_and_the_panel_do_not_say_ready_for_a_map_the_daemon_refuses(
    monkeypatch, tmp_path
):
    from yazses.handsfree.probe import gaze_calibration_facts

    save_calibration(SHIFT, tmp_path, current_context(camera_id=KEY_A, provider=Provider()))
    monkeypatch.setattr("yazses.gaze.camera_binding.list_without_opening", lambda: [cam_b(0)])
    unknown = lambda: current_context(camera_id="0", provider=Unreadable())  # noqa: E731
    validity, reason = gaze_calibration_facts(_report_cfg(), tmp_path, read_context=unknown)
    assert validity == "stale" and "another camera" in reason

    monkeypatch.setattr("yazses.gaze.camera_binding.list_without_opening", lambda: [cam_a(0)])
    same = lambda: current_context(camera_id=KEY_A, provider=Unreadable())  # noqa: E731
    validity, _ = gaze_calibration_facts(_report_cfg(), tmp_path, read_context=same)
    assert validity == "unverified"


def test_gaze_status_does_not_print_ready_for_a_map_the_daemon_refuses(monkeypatch, tmp_path):
    from typer.testing import CliRunner

    from yazses import cli

    save_calibration(SHIFT, tmp_path, current_context(camera_id=KEY_A, provider=Provider()))
    cfg = _report_cfg()
    cfg.gaze.route_dictation = True
    monkeypatch.setattr(cli, "get_platform", lambda: types.SimpleNamespace(
        paths=types.SimpleNamespace(config_file=tmp_path / "config.toml", data_dir=tmp_path,
                                    ipc_socket=tmp_path / "s"),
        click_observer_factory=None))
    monkeypatch.setattr("yazses.config.load_config", lambda _p: cfg)
    monkeypatch.setattr("yazses.gaze.factory.gaze_backend_available", lambda _c: (True, ""))
    monkeypatch.setattr("yazses.gaze.desktop.build_desktop", Desktop)
    monkeypatch.setattr("yazses.gaze.display.build_topology_provider", Unreadable)
    monkeypatch.setattr("yazses.gaze.camera_binding.list_without_opening", lambda: [cam_b(0)])
    result = CliRunner().invoke(cli.app, ["gaze", "status"])
    assert result.exit_code == 0, result.output
    assert "Ready" not in result.output
    assert "another camera" in result.output


def test_the_bug_report_does_not_carry_the_saved_cameras_serial():
    from yazses.system.report import redact_config

    out = redact_config({"camera": {"device": A_PATH, "index": 0},
                         "audio": {"device": "USB Microphone"}})
    assert "SERIAL" not in str(out)
    assert out["camera"]["index"] == 0
    assert out["audio"]["device"] == "USB Microphone"
    assert redact_config({"camera": {"device": ""}})["camera"]["device"] == ""


def test_a_tray_choice_of_an_unplugged_camera_names_no_path():
    from yazses.tray.camera import USE, describe

    reply = {"ok": False, "problem": "missing",
             "reason": f"No camera matches {A_PATH!r}.\n  0: Camera B\n       {B_PATH}"}
    _title, body = describe(USE, reply)
    assert "SERIAL" not in body and "/dev/" not in body
    assert "yazses camera list" in body


def test_doctor_reads_the_shutter_of_the_saved_camera_where_it_is_now():
    from yazses.system.doctor import _camera_cover_check

    cfg = Config()
    cfg.facegesture.enabled = True
    cfg.camera.cover_detection = True
    cfg.camera.device, cfg.camera.index = A_PATH, 2
    cfg.facegesture.camera_index = 2
    asked: list[int] = []

    def signal(index):
        asked.append(index)
        return False

    _camera_cover_check(
        cfg, types.SimpleNamespace(camera_cover_factory=None), ("Camera", "OK", ""),
        daemon_covered=[], signal=signal, listing=lambda: [cam_b(2), cam_a(0)],
    )
    assert asked == [0]


# --------------------------------------------------------------------------- the mark lasts


def _legacy(data: Path) -> None:
    save_calibration(SHIFT, data, current_context(camera_id="0", provider=Provider()))


def _refine(data: Path) -> None:
    promote_refinement(data, SHIFT, RefinementInfo(10, 5, 90.0, 40.0))


def test_rolling_back_a_refined_legacy_calibration_stays_refused(rig):
    _legacy(rig.data)
    _refine(rig.data)
    assert refuse_legacy_calibration(rig.data)
    assert rollback_calibration(rig.data) is not None  # the older legacy bytes are live again
    assert legacy_calibration_refused(rig.data)
    daemon, _ = rig.build([cam_b(0)], stored=None, saved=B_PATH)
    assert daemon._gaze_targeter is None


def test_a_refinement_promoted_after_the_camera_was_saved_stays_refused(rig):
    """A running daemon goes on refining after `camera use --save`: the file changes."""
    _legacy(rig.data)
    assert refuse_legacy_calibration(rig.data)
    _refine(rig.data)
    assert legacy_calibration_refused(rig.data)
    daemon, _ = rig.build([cam_b(0)], stored=None, saved=B_PATH)
    assert daemon._gaze_targeter is None


def test_only_a_calibration_that_was_written_clears_the_mark(monkeypatch, tmp_path: Path):
    _legacy(tmp_path)
    assert refuse_legacy_calibration(tmp_path)

    def full(_path, _data):
        raise OSError("disk full")

    with monkeypatch.context() as patched:
        patched.setattr("yazses.gaze.store._atomic_write_bytes", full)
        with pytest.raises(OSError):
            _legacy(tmp_path)
    assert legacy_calibration_refused(tmp_path)
    _legacy(tmp_path)  # a new calibration without a listing is index-only, and trusted again
    assert not legacy_calibration_refused(tmp_path)


# --------------------------------------------------------------------------- new calibrations


def _wizard(monkeypatch, tmp_path: Path, listings: list[list[CameraDevice] | None]):
    """`yazses gaze calibrate` with fakes; each listing read takes the next of *listings*."""
    from typer.testing import CliRunner

    from yazses import cli

    cfg = Config()
    cfg.gaze.enabled = True
    cfg.gaze.route_dictation = True
    now = {"devices": listings[0]}
    monkeypatch.setattr(cli, "get_platform", lambda: types.SimpleNamespace(
        paths=types.SimpleNamespace(config_file=tmp_path / "c.toml", data_dir=tmp_path,
                                    ipc_socket=tmp_path / "s")))
    monkeypatch.setattr("yazses.config.load_config", lambda _p: cfg)
    monkeypatch.setattr("yazses.gaze.desktop.build_desktop",
                        lambda: types.SimpleNamespace(screen_size=lambda: (1000, 1000)))
    monkeypatch.setattr(cli, "_install_feature_deps", lambda feat, *, skip: None)
    monkeypatch.setattr("yazses.gaze.factory.build_gaze", lambda _cfg: Backend())
    monkeypatch.setattr("yazses.gaze.display.build_topology_provider", Provider)
    monkeypatch.setattr("yazses.gaze.camera_binding.list_without_opening",
                        lambda: now["devices"])

    def collect(_backend, _targets, _before):
        now["devices"] = listings[-1]  # what is listed once the samples are taken
        grid = [(0.0, 100.0), (300.0, 100.0), (100.0, 500.0), (0.0, 900.0), (300.0, 900.0)]
        return [((x, y), (x + 600.0, y)) for x, y in grid]  # the map SHIFT is

    monkeypatch.setattr("yazses.gaze.calibrate.collect_samples", collect)
    return CliRunner().invoke(cli.app, ["gaze", "calibrate", "--no-install"])


def _stored_camera(data: Path) -> str:
    record = load_calibration_record(data)
    assert record is not None and record.context is not None
    return record.context.camera_id


def test_calibrating_with_nothing_saved_records_the_physical_camera(monkeypatch, tmp_path):
    result = _wizard(monkeypatch, tmp_path, [[cam_a(0), cam_b(2)]])
    assert result.exit_code == 0, result.output
    assert _stored_camera(tmp_path) == KEY_A


@pytest.mark.parametrize("devices", [None, []])
def test_calibrating_where_no_camera_is_listed_records_the_index(monkeypatch, tmp_path, devices):
    result = _wizard(monkeypatch, tmp_path, [devices])
    assert result.exit_code == 0, result.output
    assert _stored_camera(tmp_path) == "0"


def test_a_camera_swapped_during_the_wizard_saves_nothing(monkeypatch, tmp_path):
    result = _wizard(monkeypatch, tmp_path, [[cam_a(0)], [cam_b(0)]])
    assert result.exit_code == 1, result.output
    assert "camera changed while you were calibrating" in result.output
    assert not calibration_path(tmp_path).exists()


def _save_camera(monkeypatch, tmp_path: Path, device: CameraDevice, listable: bool = True):
    """`yazses camera use <index> --save`; *listable* False is macOS/Windows."""
    from typer.testing import CliRunner

    from yazses import cli

    config = tmp_path / "config.toml"
    config.write_text("", encoding="utf-8")
    monkeypatch.setattr(cli, "get_platform", lambda: types.SimpleNamespace(
        paths=types.SimpleNamespace(config_file=config, data_dir=tmp_path,
                                    ipc_socket=tmp_path / "s")))
    monkeypatch.setattr(cli, "_camera_call", lambda action, **_p: {
        "ok": True, "state": "on", "holders": [], "consumers": []})
    monkeypatch.setattr("yazses.perception.devices.default_enumerator",
                        lambda *a, **k: (lambda: [device]))
    monkeypatch.setattr("yazses.gaze.camera_binding.list_without_opening",
                        lambda: [device] if listable else None)
    result = CliRunner().invoke(cli.app, ["camera", "use", str(device.index), "--save"])
    assert result.exit_code == 0, result.output
    return result.output


def test_saving_the_camera_a_new_calibration_was_made_on_keeps_it(monkeypatch, rig):
    with monkeypatch.context() as cli_only:  # the daemon below keeps the rig's fakes
        assert _wizard(cli_only, rig.data, [[cam_a(0)]]).exit_code == 0
        output = _save_camera(cli_only, rig.data, cam_a(0))
    assert "before cameras were identified" not in output
    daemon, _ = rig.build([cam_a(0)], stored=None)  # nothing saved
    assert _routes(daemon)
    daemon, _ = rig.build([cam_a(0)], stored=None, saved=A_PATH)
    assert _routes(daemon)


def test_saving_where_cameras_cannot_be_listed_does_not_disable_gaze(monkeypatch, rig):
    camera = CameraDevice(0, "Camera 0")
    _legacy(rig.data)
    output = _save_camera(monkeypatch, rig.data, camera, listable=False)
    assert "not used for the saved camera" not in output
    assert "by camera index" in output
    assert not legacy_calibration_refused(rig.data)
    daemon, _ = rig.build([camera], stored=None, saved="Camera 0", no_listing=True)
    assert _routes(daemon)


def test_without_a_listing_another_index_is_refused_with_an_unreadable_layout(rig):
    rig.provider[0] = Unreadable()
    daemon, _ = rig.build([], stored="0", saved="Camera 2", saved_index=2, no_listing=True)
    assert daemon._gaze_targeter is None


def test_a_mark_that_cannot_be_written_is_reported(monkeypatch, tmp_path):
    _legacy(tmp_path)

    def read_only(_path, _data):
        raise OSError("read-only")

    monkeypatch.setattr("yazses.gaze.store._atomic_write_bytes", read_only)
    output = _save_camera(monkeypatch, tmp_path, cam_b(0))
    assert "may still be used" in output and "yazses gaze calibrate" in output


def test_gaze_waits_for_the_calibrated_camera_that_is_absent_at_start(rig):
    """An unchanged single-camera setup: the webcam is plugged in after the daemon starts."""
    daemon, listing = rig.build([], stored=KEY_A)
    assert daemon._gaze_targeter is not None
    assert not _routes(daemon)
    assert any("another camera" in n for n in _camera(daemon, "status").get("notes", []))
    listing[:] = [cam_b(0)]
    assert not _routes(daemon)
    listing[:] = [cam_a(0)]
    assert _routes(daemon)


def test_reports_do_not_say_ready_while_the_calibrated_camera_is_absent(monkeypatch, tmp_path):
    from yazses.handsfree.probe import gaze_calibration_facts

    save_calibration(SHIFT, tmp_path, current_context(camera_id=KEY_A, provider=Provider()))
    monkeypatch.setattr("yazses.gaze.camera_binding.list_without_opening", lambda: [])
    same = lambda: current_context(camera_id=KEY_A, provider=Provider())  # noqa: E731
    validity, reason = gaze_calibration_facts(_report_cfg(), tmp_path, read_context=same)
    assert validity == "unverified" and "no camera is listed" in reason
    result = _gaze_status(monkeypatch, tmp_path, Provider)
    assert "Ready" not in result.output
    assert "no camera is listed" in result.output


def _gaze_status(monkeypatch, tmp_path: Path, provider):
    from typer.testing import CliRunner

    from yazses import cli

    cfg = _report_cfg()
    cfg.gaze.route_dictation = True
    monkeypatch.setattr(cli, "get_platform", lambda: types.SimpleNamespace(
        paths=types.SimpleNamespace(config_file=tmp_path / "config.toml", data_dir=tmp_path,
                                    ipc_socket=tmp_path / "s"),
        click_observer_factory=None))
    monkeypatch.setattr("yazses.config.load_config", lambda _p: cfg)
    monkeypatch.setattr("yazses.gaze.factory.gaze_backend_available", lambda _c: (True, ""))
    monkeypatch.setattr("yazses.gaze.desktop.build_desktop", Desktop)
    monkeypatch.setattr("yazses.gaze.display.build_topology_provider", provider)
    result = CliRunner().invoke(cli.app, ["gaze", "status"])
    assert result.exit_code == 0, result.output
    return result


def test_rollback_says_a_restored_map_belongs_to_another_camera(monkeypatch, tmp_path):
    from typer.testing import CliRunner

    from yazses import cli

    save_calibration(SHIFT, tmp_path, current_context(camera_id=KEY_A, provider=Provider()))
    _refine(tmp_path)
    monkeypatch.setattr(cli, "get_platform", lambda: types.SimpleNamespace(
        paths=types.SimpleNamespace(config_file=tmp_path / "config.toml", data_dir=tmp_path)))
    monkeypatch.setattr("yazses.config.load_config", lambda _p: _report_cfg())
    monkeypatch.setattr("yazses.gaze.display.build_topology_provider", Unreadable)
    monkeypatch.setattr("yazses.gaze.camera_binding.list_without_opening", lambda: [cam_b(0)])
    result = CliRunner().invoke(cli.app, ["gaze", "rollback"])
    assert result.exit_code == 0, result.output
    assert "will not be used" in result.output and "another camera" in result.output


# --------------------------------------------------------------------------- nothing at start


def test_an_index_only_calibration_is_held_to_the_first_camera_that_appears(rig):
    daemon, listing = rig.build([], stored="0")
    listing[:] = [cam_a(0)]
    assert _routes(daemon)
    listing[:] = [cam_b(0)]
    assert not _routes(daemon)
    listing[:] = [cam_a(0)]
    assert _routes(daemon)


# --------------------------------------------------------------------------- the held device


class Kernel:
    """V4L minors: a camera takes the lowest number no camera and no open handle has."""

    def __init__(self):
        self.nodes: dict[int, object] = {}
        self.caps: list[KernelCap] = []

    def plug(self, camera) -> int:
        busy = set(self.nodes) | {c.minor for c in self.caps if c.held}
        minor = next(i for i in range(16) if i not in busy)
        self.nodes[minor] = camera
        return minor

    def unplug(self, minor: int) -> None:
        del self.nodes[minor]
        for cap in self.caps:
            if cap.minor == minor:
                cap.dead = True

    def listing(self):
        return [camera(minor) for minor, camera in sorted(self.nodes.items())]

    def open(self, index: int):
        cap = KernelCap(index, index in self.nodes)
        self.caps.append(cap)
        return cap

    def held(self) -> list[int]:
        return [c.minor for c in self.caps if c.held]


class KernelCap:
    def __init__(self, minor: int, opened: bool):
        self.minor, self.held, self.dead = minor, opened, False

    def isOpened(self):
        return self.held

    def read(self):
        return (False, None) if self.dead else (True, object())

    def release(self):
        self.held = False


@pytest.fixture(params=["mediapipe", "l2cs"])
def own_capture(request, monkeypatch, rig):
    """The daemon over a real own-capture gaze backend whose cv2 is a fake kernel."""
    from tests.test_camera_own_capture_loss import _gaze

    kernel = Kernel()
    kernel.plug(cam_a)
    backend, _caps, _clock = _gaze(monkeypatch, request.param)
    sys.modules["cv2"].VideoCapture = kernel.open
    backend._cv2 = sys.modules["cv2"]
    if request.param == "l2cs":
        backend._pipeline = types.SimpleNamespace(
            step=lambda _f: types.SimpleNamespace(yaw=[100.0], pitch=[500.0]))
    else:
        backend.estimate_sample = lambda: (
            None if backend._read_frame() is None else GazeSample(100.0, 500.0, 0.9))
    monkeypatch.setattr("yazses.gaze.factory.build_gaze", lambda _cfg, perception=None: backend)
    daemon, _ = rig.build(kernel.listing(), stored=KEY_A)
    daemon._camera_listing_fn = kernel.listing
    assert _routes(daemon) and kernel.held() == [0]
    return types.SimpleNamespace(daemon=daemon, kernel=kernel, backend=backend)


def test_a_failed_identity_check_releases_the_device_so_a_replug_recovers(own_capture):
    daemon, kernel = own_capture.daemon, own_capture.kernel
    kernel.unplug(0)
    assert kernel.plug(cam_a) == 1, "the dead handle keeps video0 taken"
    assert not _routes(daemon)
    assert kernel.held() == []
    reply = _camera(daemon, "status")
    assert "released" in reply["failures"]["gaze"] and reply["holders"] == []
    reply = _camera(daemon, "on")  # it is still video1: say so
    assert "could not be reopened" in reply["failures"]["gaze"]
    kernel.unplug(1)
    assert kernel.plug(cam_a) == 0
    _camera(daemon, "on")
    assert kernel.held() == [0] and _routes(daemon)
    assert _camera(daemon, "status")["failures"] == {}


def test_camera_on_releases_a_dead_device_without_waiting_for_a_hold(own_capture):
    daemon, kernel = own_capture.daemon, own_capture.kernel
    kernel.unplug(0)
    assert kernel.plug(cam_a) == 1
    reply = _camera(daemon, "on")
    assert kernel.held() == []
    assert "could not be reopened" in reply["failures"]["gaze"]


def test_camera_use_still_follows_the_calibrated_camera_after_the_release(own_capture):
    daemon, kernel = own_capture.daemon, own_capture.kernel
    kernel.unplug(0)
    kernel.plug(cam_a)
    assert not _routes(daemon)
    daemon._camera_enumerator_fn = kernel.listing
    reply = _camera(daemon, "use", target="Camera A")
    assert reply["ok"] and kernel.held() == [1] and _routes(daemon)


def test_the_release_never_happens_under_a_read(monkeypatch, own_capture):
    module = type(own_capture.backend).__module__
    monkeypatch.setattr(f"{module}._CLOSE_WAIT_S", 0.05)
    taken, done = threading.Event(), threading.Event()

    def reading():
        with own_capture.backend._camera_lock:
            taken.set()
            done.wait(5)

    reader = threading.Thread(target=reading)
    reader.start()
    try:
        assert taken.wait(5)
        own_capture.kernel.unplug(0)
        assert not _routes(own_capture.daemon)
        assert own_capture.kernel.held() == [0]
    finally:
        done.set()
        reader.join(5)
    assert not _routes(own_capture.daemon)
    assert own_capture.kernel.held() == []


# --------------------------------------------------------------------------- the hook


def _owner(switch: CameraSwitch, resumed: list[int]):
    switch.register(CameraConsumer(
        name="gaze", pause=lambda: None, resume=lambda: resumed.append(0),
        set_index=lambda _i: pytest.fail("an uncover moved an owner"),
        camera_index=lambda: 0,
    ))


def test_uncovering_checks_the_camera_but_moves_nothing():
    switch, asked, resumed = CameraSwitch(), [], []
    _owner(switch, resumed)

    def hook(index, may_move):
        asked.append((index, may_move))
        return 3, {"index": 3, "name": "Camera A"}

    switch.set_before_open(hook)
    assert switch.cover(0) and switch.uncover(0)
    assert asked == [(0, False)] and resumed == [0]


def test_a_hook_that_raises_changes_nothing_and_the_owners_still_reopen(caplog):
    switch, resumed = CameraSwitch(), []
    _owner(switch, resumed)

    def hook(_index, _may_move):
        raise RuntimeError("listing broke")

    switch.set_before_open(hook)
    switch.set(False)
    assert switch.set(True)
    assert switch.cover(0) and switch.uncover(0)
    assert resumed == [0, 0] and switch.is_on
    assert "Camera check before reopening failed" in caplog.text
