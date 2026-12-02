"""The tray names the camera, lets another be chosen, and offers a retry (#924).

Also the Linux tray's slow switch: it went through the controller's generic call, so a
daemon still releasing the camera was reported as "Daemon not reachable".

Pure entries and fake clients. The Qt menu is built offscreen where PySide6 is installed;
a real desktop tray is not exercised.
"""
from __future__ import annotations

import os

import pytest

from yazses.ipc.client import IpcTimeoutError, IpcUnreachableError
from yazses.perception.devices import CameraDevice
from yazses.tray import camera as cam
from yazses.tray.controller import TrayController

C920 = CameraDevice(0, "Logitech C920", ("/dev/v4l/by-id/usb-C920-video-index0", "/dev/video0"))
INTEGRATED = CameraDevice(2, "Integrated Camera", ("/dev/video2",))


def _status(state="on", holders=(), failures=None, **extra):
    return {"camera": {"state": state, "holders": list(holders),
                       "failures": dict(failures or {}), "consumers": ["gaze"], **extra}}


class _Client:
    def __init__(self, reply=None, boom=None):
        self.calls, self._reply, self._boom = [], reply, boom

    def call(self, method, **params):
        self.calls.append((method, params))
        if self._boom:
            raise self._boom
        return self._reply if self._reply is not None else {"ok": True}


# ---------------------------------------------------------------- a slow switch


@pytest.mark.parametrize("on", [True, False])
def test_the_linux_controller_reports_a_slow_switch_as_still_switching(on):
    ctrl = TrayController(_Client(boom=IpcTimeoutError("/run/yazses.sock")))
    title, body = cam.describe("on" if on else "off", ctrl.set_camera(on))
    assert "still switching" in body.lower()
    assert "not reachable" not in body.lower()


def test_the_controller_still_says_when_the_daemon_is_gone():
    ctrl = TrayController(_Client(boom=IpcUnreachableError("/run/yazses.sock")))
    reply = ctrl.set_camera(True)
    assert reply["ok"] is False and reply["reason"].startswith("Could not reach YazSes")


def test_the_controller_chooses_a_camera_with_the_switch_wait():
    client = _Client()
    TrayController(client).use_camera("/dev/video2")
    assert client.calls == [
        ("camera", {"action": "use", "target": "/dev/video2", "wait_s": 15.0})]
    slow = TrayController(_Client(boom=IpcTimeoutError("s"))).use_camera("0")
    assert "still switching" in slow["reason"].lower()


def test_listing_for_the_menu_opens_no_camera(monkeypatch):
    import yazses.perception.devices as devices

    monkeypatch.setattr(devices, "list_without_opening", lambda: [C920])
    monkeypatch.setattr(devices, "_cv2_probe", lambda _i: pytest.fail("probed a camera"))
    assert TrayController(_Client()).list_cameras() == [C920]
    monkeypatch.setattr(devices, "list_without_opening", lambda: None)
    assert TrayController(_Client()).list_cameras() is None


# ---------------------------------------------------------------- the entry


def test_the_active_camera_is_named():
    entry = cam.camera_entry(_status(active={"index": 0, "name": "Logitech C920"}))
    assert entry.name_line == "Using: Logitech C920" and entry.index == 0
    off = cam.camera_entry(_status(state="off", active={"index": 0, "name": "Logitech C920"}))
    assert off.name_line == "Selected: Logitech C920"


def test_with_nothing_chosen_the_configured_index_is_named_from_the_listing():
    status = _status(indexes=[2])
    assert cam.camera_entry(status).name_line == "Using: camera 2"
    assert cam.camera_entry(status, [C920, INTEGRATED]).name_line == "Using: Integrated Camera"
    assert cam.camera_entry(_status(indexes=[0, 2])).name_line == ""
    assert cam.camera_entry(_status()).name_line == ""


def test_a_fallback_camera_and_the_notes_are_shown():
    entry = cam.camera_entry(_status(
        active={"index": 2, "name": "Integrated Camera", "fallback": True},
        notes=["The saved camera was not found; using camera index 2 instead."]))
    assert entry.name_line == "Using: Integrated Camera (not the saved camera)"
    assert entry.notes == ("The saved camera was not found; using camera index 2 instead.",)


def test_a_note_is_shown_even_when_no_feature_took_the_camera():
    # Only gaze enabled and the saved camera gone: gaze stays off, so nothing registers.
    status = _status(notes=["The saved camera was not found."])
    status["camera"]["consumers"] = []
    entry = cam.camera_entry(status)
    assert entry is not None and entry.notes == ("The saved camera was not found.",)


def test_a_failed_reopen_offers_a_one_click_retry():
    entry = cam.camera_entry(_status(failures={"gaze": "busy"}))
    assert entry.retry is True and entry.action == "off"
    assert cam.camera_entry(_status()).retry is False
    assert cam.camera_entry(_status(state="off", failures={"gaze": "busy"})).retry is False


def test_a_holder_and_a_failure_are_both_shown():
    entry = cam.camera_entry(_status(holders=("gaze",), failures={"facegesture": "busy"}))
    assert "held by: gaze" in entry.indicator and "facegesture" in entry.indicator


def test_the_choices_mark_the_camera_in_use_and_tell_twins_apart():
    entry = cam.camera_entry(_status(indexes=[2]))
    choices = cam.camera_choices(entry, [C920, INTEGRATED])
    assert [(c.label, c.target, c.checked) for c in choices] == [
        ("Logitech C920", C920.paths[0], False), ("Integrated Camera", "/dev/video2", True)]
    twins = [CameraDevice(0, "USB Camera"), CameraDevice(4, "USB Camera")]
    assert [(c.label, c.target) for c in cam.camera_choices(entry, twins)] == [
        ("USB Camera (index 0)", "0"), ("USB Camera (index 4)", "4")]


def test_the_notification_after_choosing_says_which_camera_and_that_it_is_not_saved():
    _, body = cam.describe("use", {"ok": True, "state": "on",
                                   "active": {"index": 2, "name": "Integrated Camera"},
                                   "notes": ["Look-to-pane paused."]})
    assert "Integrated Camera" in body and "--save" in body and "Look-to-pane paused." in body
    _, off = cam.describe("use", {"ok": True, "state": "off",
                                  "active": {"index": 2, "name": "Integrated Camera"}})
    assert "turned on" in off
    assert cam.describe("use", {"ok": False, "reason": "No camera matches"})[1] == (
        "No camera matches")


# ---------------------------------------------------------------- the macOS items


def test_macos_apply_camera_shows_the_name_note_and_retry():
    from types import SimpleNamespace

    from yazses.platform.macos import tray as mac_tray

    items = [SimpleNamespace(hidden=True, state=0, title="") for _ in range(5)]
    mac_tray._apply_camera(items, cam.camera_entry(_status(
        failures={"gaze": "busy"}, active={"index": 0, "name": "Logitech C920"},
        notes=["A note."])))
    assert [i.hidden for i in items] == [False] * 5
    assert items[2].title == "Using: Logitech C920" and items[3].title == "A note."
    mac_tray._apply_camera(items, cam.camera_entry(_status()))
    assert [i.hidden for i in items[2:]] == [True, True, True]
    mac_tray._apply_camera(items, None)
    assert all(i.hidden for i in items)


# ---------------------------------------------------------------- the Linux menu


def test_the_linux_menu_names_the_camera_lists_others_and_retries():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication, QMenu

    from yazses.platform.linux.tray import LinuxTray

    _app = QApplication.instance() or QApplication([])
    sent: list[tuple] = []

    class Ctl:
        def status(self):
            return {"state": "idle", **_status(
                failures={"gaze": "busy"}, indexes=[2], notes=["A note."])}

        def list_devices(self):
            return []

        def list_cameras(self):
            return [C920, INTEGRATED]

    tray = LinuxTray()
    tray._controller = Ctl()
    tray._on_camera = lambda action: sent.append(("switch", action))
    tray._on_camera_use = lambda target: sent.append(("use", target))
    menu = QMenu()
    tray._populate_menu(menu)
    texts = {a.text(): a for a in menu.actions()}
    assert not texts["Using: Integrated Camera"].isEnabled()
    assert not texts["A note."].isEnabled()
    texts[cam.RETRY_LABEL].trigger()
    submenu = texts[cam.CHOOSE_LABEL].menu()
    choices = {a.text(): a for a in submenu.actions()}
    assert choices["Integrated Camera"].isChecked()
    assert not choices["Logitech C920"].isChecked()
    choices["Logitech C920"].trigger()
    assert sent == [("switch", "on"), ("use", C920.paths[0])]
