"""The face switch's idle probe looks the camera up like every other reopen (#922, #924).

With ``[facegesture] release_when_idle`` the switch reopens the camera from its own thread.
A replug while the camera is released renumbers cameras, so a probe that opened the old
index could open another camera than the saved or chosen one.

The daemon and the camera switch are real, and so is the backend's ``run()`` loop over the
simulated clock and camera of the idle-release tests. No camera is touched.
"""
from __future__ import annotations

import logging
import threading

import pytest

from tests.test_camera_binding_reestablished import (
    A_PATH,
    KEY_A,
    _camera,
    _routes,
    cam_a,
    cam_b,
    rig,  # noqa: F401 - the daemon fixture
)
from tests.test_facegesture_camera_lease import _rig
from yazses.facegesture.camera_lease import PROBE_INTERVAL_S, PROBE_WINDOW_S
from yazses.perception.switch import CameraConsumer, CameraSwitch


def _probes(monkeypatch, rig, devices, count, replug, **build):  # noqa: F811
    """Run the face switch over *devices* for *count* idle probes.

    *replug* is applied to the listing during the first idle wait, before the first probe.
    """
    sim, face = _rig(monkeypatch)
    daemon, listing = rig.build(devices, activations=(face,), **build)
    waits: list[float | None] = []

    def hook(s, name, timeout):
        if name != "wake":
            return
        waits.append(timeout)
        if len(waits) == 1:
            replug(daemon, listing)
        if len(waits) > count:
            face.stop()

    sim.hook = hook
    return sim, face, daemon, listing


def _moved(_daemon, listing):
    listing[:] = [cam_b(0), cam_a(2)]  # A moved to index 2, B took index 0


def test_an_idle_probe_follows_the_saved_camera_after_a_replug(monkeypatch, rig):  # noqa: F811
    sim, face, daemon, _ = _probes(
        monkeypatch, rig, [cam_a(0), cam_b(2)], 1, _moved, stored=KEY_A, saved=A_PATH
    )
    face.run()
    assert [c.index for c in sim.caps] == [0, 2], "the probe opened the old index"
    probe = sim.caps[1]  # still an ordinary short probe, not a full reopen
    assert probe.released_at - probe.opened_at == pytest.approx(PROBE_WINDOW_S, abs=0.2)
    reply = _camera(daemon, "status")
    assert reply["active"] == {"index": 2, "name": "Camera A", "saved": True}
    assert reply["indexes"] == [2] and rig.backend.index == 2, "every owner moves together"
    assert _routes(daemon)


def test_an_idle_probe_follows_a_session_choice(monkeypatch, rig):  # noqa: F811
    def replug(_daemon, listing):
        listing[:] = [cam_a(0), cam_b(1)]

    sim, face, daemon, _ = _probes(
        monkeypatch, rig, [cam_a(0), cam_b(2)], 1, replug, stored="0"
    )
    _camera(daemon, "use", target="Camera B")
    face.run()
    assert [c.index for c in sim.caps] == [2, 1]
    assert _camera(daemon, "status")["active"] == {"index": 1, "name": "Camera B"}


def test_an_idle_probe_marks_a_missing_saved_camera_once(monkeypatch, rig, caplog):  # noqa: F811
    def replug(_daemon, listing):
        listing[:] = [cam_b(0)]  # A unplugged, B now at A's index

    sim, face, daemon, _ = _probes(
        monkeypatch, rig, [cam_a(0), cam_b(2)], 4, replug, stored=KEY_A, saved=A_PATH
    )
    with caplog.at_level(logging.WARNING):
        face.run()
    # The same rule as `camera on`: the set index is used, and everything says it is not A.
    assert [c.index for c in sim.caps] == [0] * 5
    reply = _camera(daemon, "status")
    assert reply["active"] == {"index": 0, "name": "Camera B", "fallback": True}
    notes = " ".join(reply["notes"])
    assert "not connected" in notes and "another camera" in notes
    assert not _routes(daemon) and "SERIAL" not in str(reply) + caplog.text
    said = [r for r in caplog.records if "is not connected" in r.getMessage()]
    assert len(said) == 1, "a probe every few seconds must not repeat the warning"


def test_idle_probes_of_an_unchanged_camera_disturb_nothing(monkeypatch, rig):  # noqa: F811
    sim, face, daemon, _ = _probes(
        monkeypatch, rig, [cam_a(0), cam_b(2)], 3, lambda *_: None, stored=KEY_A, saved=A_PATH
    )
    opens, token = rig.backend.opens, daemon._gaze_camera.token()
    face.run()
    assert [c.index for c in sim.caps] == [0] * 4
    assert rig.backend.opens == opens
    # A new token would drop the refinement's gaze ring and any sample in flight.
    assert daemon._gaze_camera.token() == token
    _camera(daemon, "on")  # a user's reopen renews it, as before
    assert daemon._gaze_camera.token() != token


def test_an_idle_probe_on_a_platform_without_a_listing_keeps_the_index(monkeypatch, rig):  # noqa: F811
    sim, face, daemon, _ = _probes(
        monkeypatch, rig, [cam_a(0), cam_b(2)], 2, _moved, stored="0", no_listing=True
    )
    face.run()
    assert [c.index for c in sim.caps] == [0] * 3
    assert "notes" not in _camera(daemon, "status")


def test_camera_off_arriving_during_the_lookup_wins(monkeypatch, rig):  # noqa: F811
    sim, face, daemon, listing = _probes(
        monkeypatch, rig, [cam_a(0), cam_b(2)], 1, _moved, stored=KEY_A, saved=A_PATH
    )
    check = face._before_probe
    results: list[bool] = []

    def off_right_after_the_check():
        results.append(check())
        _camera(daemon, "off")
        return results[-1]

    face.set_before_probe(off_right_after_the_check)
    waited = sim.hook

    def hook(s, name, timeout):
        if name == "wake" and timeout is None:  # the off branch
            face.stop()
        else:
            waited(s, name, timeout)

    sim.hook = hook
    face.run()
    assert results == [True] and sim.attempts == 1, "a probe opened a camera switched off"


def test_the_daemons_shutdown_ends_the_probes_lookup(monkeypatch, rig, mocker):  # noqa: F811
    _sim, face, daemon, listing = _probes(
        monkeypatch, rig, [cam_a(0), cam_b(2)], 1, _moved, stored=KEY_A, saved=A_PATH
    )
    mocker.patch.object(daemon._platform.lifecycle, "clear_pid")  # not the host's pid file
    assert face._before_probe() is True
    daemon._shutdown()
    _moved(daemon, listing)
    assert face._before_probe() is False
    assert rig.backend.index == 0, "an owner was moved while the daemon was closing them"


# --------------------------------------------------------------------------- the backend


@pytest.mark.parametrize("answer", ["no", "raises"])
def test_a_refused_probe_opens_nothing_and_is_asked_again(monkeypatch, answer):
    sim, face = _rig(monkeypatch)
    asked: list[int] = []

    def check():
        asked.append(sim.attempts)
        if len(asked) < 3:
            if answer == "raises":
                raise RuntimeError("lookup broke")
            return False
        return True

    face.set_before_probe(check)
    waits: list[float | None] = []

    def hook(s, name, timeout):
        if name == "wake":
            waits.append(timeout)
            if len(waits) == 4:
                face.stop()

    sim.hook = hook
    face.run()
    assert asked == [1, 1, 1] and sim.attempts == 2  # the first open, then the third probe
    assert waits[:3] == [pytest.approx(PROBE_INTERVAL_S)] * 3  # retried, not spun on
    assert face.camera_failure == ""


def test_stop_during_the_check_opens_nothing(monkeypatch):
    sim, face = _rig(monkeypatch)

    def check():
        face.stop()
        return True

    face.set_before_probe(check)
    face.run()
    assert sim.attempts == 1


# --------------------------------------------------------------------------- the switch


def _owner(switch, name, index, calls, *, pause=None):
    at = [index]

    def point(new):
        calls.append((name, "point", new))
        at[0] = new

    consumer = CameraConsumer(
        name=name,
        pause=pause or (lambda: calls.append((name, "pause"))),
        resume=lambda: calls.append((name, "resume")),
        set_index=point,
        camera_index=lambda: at[0],
    )
    switch.register(consumer)
    return consumer


def test_a_probe_moves_the_other_owners_and_only_points_the_prober():
    switch, calls = CameraSwitch(), []
    _owner(switch, "gaze", 0, calls)
    face = _owner(switch, "face", 0, calls)
    switch.set_before_open(lambda _index, _may_move: (2, None))
    assert switch.prepare_probe(face)
    assert calls == [("gaze", "pause"), ("gaze", "point", 2), ("face", "point", 2),
                     ("gaze", "resume")]


def test_a_probe_is_refused_while_off_or_covered_and_moves_nothing_beside_a_cover():
    switch, calls, asked = CameraSwitch(), [], []
    gaze = _owner(switch, "gaze", 1, calls)
    face = _owner(switch, "face", 0, calls)

    def hook(_index, may_move):
        asked.append(may_move)
        return None

    switch.set_before_open(hook)
    assert switch.cover(1)
    assert not switch.prepare_probe(gaze) and asked == []
    assert switch.prepare_probe(face) and asked == [False]
    switch.set(False)
    asked.clear()
    assert not switch.prepare_probe(face) and asked == []


def test_a_probe_never_waits_for_a_transition_in_progress():
    # The transition may be waiting for the probing thread, so waiting would stall both.
    switch, calls = CameraSwitch(), []
    entered, done = threading.Event(), threading.Event()

    def slow_pause():
        entered.set()
        assert done.wait(5)

    _owner(switch, "gaze", 0, calls, pause=slow_pause)
    face = _owner(switch, "face", 0, calls)
    switch.set_before_open(lambda _index, _may_move: pytest.fail("looked up mid-transition"))
    off = threading.Thread(target=switch.set, args=(False,))
    off.start()
    try:
        assert entered.wait(5)
        assert switch.prepare_probe(face) is False
    finally:
        done.set()
        off.join(5)
    assert not off.is_alive()
