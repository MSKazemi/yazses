"""Release the webcam while idle (#922): the pure policy, then the backend loop with fakes.

No camera, OpenCV or MediaPipe is touched.
"""
from __future__ import annotations

from dataclasses import replace

from yazses.config import FacegestureConfig
from yazses.facegesture.backend import FaceGestureBackend
from yazses.facegesture.camera_lease import (
    PROBE_INTERVAL_S,
    PROBE_WINDOW_S,
    CameraLeasePolicy,
)


def test_default_config_is_off_and_unchanged():
    cfg = FacegestureConfig()
    assert cfg.release_when_idle is False
    assert cfg.idle_timeout_s > 0


def test_a_new_policy_holds_nothing_and_wants_a_probe():
    p = CameraLeasePolicy(30)
    assert not p.held
    assert p.should_probe(0.0)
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
    assert not p.should_probe(30.0 + PROBE_INTERVAL_S - 0.1)
    assert p.should_probe(30.0 + PROBE_INTERVAL_S)


def test_a_probe_without_a_face_lets_go_after_the_short_window():
    p = CameraLeasePolicy(300)
    p.note_open(50.0, probe=True)
    assert not p.should_release(50.0 + PROBE_WINDOW_S - 0.1)
    assert p.should_release(50.0 + PROBE_WINDOW_S)


def test_a_probe_that_finds_a_face_is_kept_for_the_full_timeout():
    p = CameraLeasePolicy(300)
    p.note_open(50.0, probe=True)
    p.note_face(51.0)
    assert not p.should_release(51.0 + 299.0)
    assert p.should_release(51.0 + 300.0)


def test_a_busy_camera_is_retried_later_not_hammered():
    p = CameraLeasePolicy(30)
    p.note_open_failed(10.0)
    assert not p.held
    assert not p.should_probe(10.0 + PROBE_INTERVAL_S - 0.1)
    assert p.should_probe(10.0 + PROBE_INTERVAL_S)


def test_a_face_while_released_is_ignored():
    p = CameraLeasePolicy(30)
    p.note_face(5.0)
    assert not p.held


def test_a_nonsense_timeout_falls_back_instead_of_releasing_at_once():
    for bad in (0, -5, float("nan"), float("inf")):
        p = CameraLeasePolicy(bad)
        p.note_open(0.0)
        assert not p.should_release(1.0)


# ---------------------------------------------------------------- backend loop


class _Tick:
    """A clock that advances one second per reading."""

    def __init__(self):
        self.t = 0.0

    def __call__(self):
        self.t += 1.0
        return self.t


class _Cap:
    def __init__(self):
        self.released = False

    def release(self):
        self.released = True


def _backend(tick, **over):
    cfg = replace(FacegestureConfig(), release_when_idle=True, idle_timeout_s=3.0,
                  fps=60, **over)
    return FaceGestureBackend(cfg, clock=tick)


def test_loop_releases_when_idle_probes_busy_then_reopens(monkeypatch):
    tick = _Tick()
    backend = _backend(tick)
    first = _Cap()
    opens: list[object] = []
    outcomes = [None, _Cap(), None]  # busy, reopened, (never reached)

    def _open():
        opens.append(1)
        cap = outcomes.pop(0)
        if len(opens) >= 2 and cap is not None:
            backend.stop()  # one reopen is enough
        return (cap, object()) if cap is not None else (None, None)

    monkeypatch.setattr(backend, "_open_camera", _open)
    monkeypatch.setattr(backend, "_step", lambda *a: False)  # never a face
    backend._live_cap = first
    backend._loop_leased(object(), first, object(), object())
    assert first.released  # handed back while idle
    assert len(opens) == 2  # the busy probe was retried, then it opened
    assert backend._live_cap is not None  # the reopened one is the live one


def test_loop_keeps_the_camera_while_a_face_is_present(monkeypatch):
    tick = _Tick()
    backend = _backend(tick)
    cap = _Cap()
    frames = []

    def _step(*a):
        frames.append(1)
        if len(frames) >= 20:
            backend.stop()
        return True

    monkeypatch.setattr(backend, "_step", _step)
    monkeypatch.setattr(backend, "_open_camera", lambda: (_ for _ in ()).throw(AssertionError))
    backend._loop_leased(object(), cap, object(), object())
    assert not cap.released
