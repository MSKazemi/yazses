"""`yazses handsfree resume` with an empty gate, and a truthful reply when it cannot (#1022).

Maintainer decision on #1022:

* A resume without names lifts the user pause when the gate has **no registered source at
  all**. An empty gate has nothing to hold back, and the inputs that read only ``user_paused``
  (Voice Mouse Grid, Vocal Morse, Vocal Joystick, Mouth-Sound Switch) must come back.
* When sources exist but every one is refused (stale or faulted) the pause **keeps holding**,
  and the `handsfree` reply says so instead of "Resumed". The inputs that read only the flag
  stay paused rather than being restarted under it, so a later gate-only stop still has a
  False-to-True edge to close their microphones on.
* The Voice Mouse Grid is in the handler's scope, so a grid-only config with the gate on is
  not told "nothing hands-free is running".

Named resumes are unchanged by this (#1015 pins them in test_handsfree_partial_resume.py).
"""
from __future__ import annotations

import dataclasses

import pytest

from tests.pointer_fake import FakePointerSink
from tests.test_vocaljoystick_wiring import FakeRecorder, _i, _moves, _wait_for
from yazses.config import Config, MousegridConfig
from yazses.handsfree.safety import HandsFreeSafety, SafetyState
from yazses.ipc.protocol import Request
from yazses.mousegrid.runtime import build_mousegrid
from yazses.platform import get_platform
from yazses.platform.base import TrayState

CHORDS = "gesture"
SCREEN = (0.0, 0.0, 900.0, 900.0)


class _Clock:
    def __init__(self) -> None:
        self.ms = 10_000.0

    def __call__(self) -> float:
        return self.ms


# --------------------------------------------------------------------------- the gate itself
def test_an_empty_gate_resume_lifts_the_pause():
    gate = HandsFreeSafety((), clock=_Clock())
    gate.pause("paused by the user")
    assert gate.status().user_paused is True

    result = gate.resume()
    assert result.ok is True
    assert result.armed == () and result.refused == ()
    status = gate.status()
    assert status.user_paused is False
    # Nothing is armed, so the summary still says why nothing camera-driven acts.
    assert status.state is SafetyState.PAUSED and status.reason == "no input sources"


def test_after_an_empty_gate_resume_a_later_pause_is_a_fresh_edge():
    """The stop-edge note in #1022: the flag must go False so the next pause sets it again."""
    gate = HandsFreeSafety((), clock=_Clock())
    gate.pause("first")
    gate.resume()
    gate.pause("chord stop")
    status = gate.status()
    assert status.user_paused is True and status.reason == "chord stop"


def test_a_source_registering_after_an_empty_gate_resume_starts_disarmed():
    gate = HandsFreeSafety((), clock=_Clock())
    gate.pause("paused by the user")
    gate.resume()
    gate.sample("facegesture")  # the face switch registers itself on its first sample
    assert not gate.gate("facegesture").allowed
    assert gate.resume().ok and gate.gate("facegesture").allowed


@pytest.mark.parametrize("cause", ["stale", "faulted"])
def test_every_source_refused_keeps_the_pause(cause):
    clock = _Clock()
    gate = HandsFreeSafety((CHORDS,), clock=clock)
    gate.sample(CHORDS)
    assert gate.resume().ok
    gate.pause("paused by the user")
    if cause == "stale":
        clock.ms += 60_000
    else:
        gate.fault(CHORDS, "camera closed")

    result = gate.resume()
    assert result.ok is False
    assert result.armed == () and result.refused == (CHORDS,)
    assert gate.status().user_paused is True


def test_a_named_resume_on_an_empty_gate_still_never_lifts_the_pause():
    """#1015 holds: naming a source registers it, refuses it (no signal) and keeps the pause."""
    gate = HandsFreeSafety((), clock=_Clock())
    gate.pause("paused by the user")
    result = gate.resume([CHORDS])
    assert result.ok is False and result.refused == (CHORDS,)
    assert gate.status().user_paused is True


def test_a_named_resume_of_a_fresh_source_still_keeps_the_pause():
    gate = HandsFreeSafety((CHORDS,), clock=_Clock())
    gate.sample(CHORDS)
    gate.pause("paused by the user")
    assert gate.resume([CHORDS]).ok
    assert gate.status().user_paused is True


# --------------------------------------------------------------------------- the daemon
def _daemon(cfg: Config, sink=None):
    from yazses.core.daemon import Daemon

    platform = get_platform()
    if sink is not None:
        platform = dataclasses.replace(platform, pointer_factory=lambda: sink)
    return Daemon(config=cfg, platform=platform)


def _call(daemon, action: str) -> dict:
    return daemon._handle_handsfree(Request("handsfree", {"action": action}))


def _grid_only_daemon():
    cfg = Config()
    cfg.mousegrid.enabled = True
    cfg.handsfree_safety.enabled = True
    daemon = _daemon(cfg)
    daemon._handsfree_safety = daemon._build_handsfree_safety(cfg)
    # Built directly so the platform's absolute-pointer support cannot decide the test.
    grid = build_mousegrid(MousegridConfig(enabled=True), pointer_factory=FakePointerSink,
                           safety=daemon._handsfree_safety)
    grid._region_provider = lambda: SCREEN
    daemon._mousegrid = grid
    return daemon, grid


def test_a_grid_only_config_is_paused_and_resumed_by_handsfree():
    daemon, grid = _grid_only_daemon()
    gate = daemon._handsfree_safety
    assert gate is not None and gate.status().sources == ()  # nothing registers for the grid

    assert _call(daemon, "pause") == {
        "ok": True, "scope": ["all hands-free input", "Voice Mouse Grid"],
    }
    assert grid.handle_transcript("mouse grid") == "refused"

    # Was {"ok": False, "reason": "nothing hands-free is running"}, with the grid stuck.
    assert _call(daemon, "resume") == {"ok": True, "scope": ["Voice Mouse Grid"]}
    assert gate.status().user_paused is False
    assert grid.handle_transcript("mouse grid") == "opened"


def test_the_grid_is_not_named_when_the_global_stop_is_off():
    """Without the gate a pause cannot reach the grid, so the reply must not claim it."""
    cfg = Config()
    cfg.mousegrid.enabled = True
    daemon = _daemon(cfg)
    daemon._mousegrid = object()
    reply = _call(daemon, "pause")
    assert reply["ok"] is False and "nothing hands-free is running" in str(reply["reason"])


@pytest.fixture
def joystick_with_a_chord_source(monkeypatch):
    """Vocal Joystick on, the gate on, and one registered gate source on a fake clock."""
    import yazses.core.daemon as daemon_mod

    FakeRecorder.instances.clear()
    monkeypatch.setattr(daemon_mod, "AudioRecorder", lambda **kw: FakeRecorder(kw["on_chunk"]))
    sink = FakePointerSink()
    cfg = Config()
    cfg.vocaljoystick.enabled = True
    cfg.handsfree_safety.enabled = True
    daemon = _daemon(cfg, sink)
    clock = _Clock()
    gate = HandsFreeSafety((CHORDS,), clock=clock)
    daemon._handsfree_safety = gate  # before the build: the joystick reads this gate's flag
    daemon._vocaljoystick = daemon._build_vocaljoystick(cfg)
    daemon._state.state = TrayState.IDLE
    yield daemon, gate, clock, sink
    daemon._vocaljoystick.stop()


def test_a_resume_with_every_source_refused_says_the_pause_still_holds(
    joystick_with_a_chord_source,
):
    daemon, gate, clock, _sink = joystick_with_a_chord_source
    gate.sample(CHORDS)
    assert _call(daemon, "resume") == {"ok": True, "scope": ["Vocal Joystick", CHORDS]}
    assert _call(daemon, "pause")["ok"] is True
    assert not FakeRecorder.instances[-1].open
    opened = len(FakeRecorder.instances)

    clock.ms += 60_000  # the camera went quiet during the pause
    reply = _call(daemon, "resume")
    # Was {"ok": True, "scope": ["Vocal Joystick"]}: "Resumed" under a pause still in force.
    assert set(reply) == {"ok", "scope", "reason"}
    assert reply["ok"] is False
    assert reply["scope"] == []
    reason = str(reply["reason"])
    assert f"not ready to re-arm: {CHORDS}" in reason
    assert "the pause is still in force" in reason
    assert "still paused: Vocal Joystick" in reason
    assert gate.status().user_paused is True
    # Not restarted under the pause: no microphone opened.
    assert len(FakeRecorder.instances) == opened


def test_once_the_source_is_back_resume_works_and_a_gate_stop_closes_the_mic(
    joystick_with_a_chord_source,
):
    """The edge #1022 warned about: after the refused resume, a gate-only stop still closes."""
    daemon, gate, clock, sink = joystick_with_a_chord_source
    gate.sample(CHORDS)
    _call(daemon, "resume")
    _call(daemon, "pause")
    clock.ms += 60_000
    assert _call(daemon, "resume")["ok"] is False

    gate.sample(CHORDS)  # the camera is back
    assert _call(daemon, "resume") == {"ok": True, "scope": ["Vocal Joystick", CHORDS]}
    rec = FakeRecorder.instances[-1]
    assert rec.open and gate.status().user_paused is False

    gate.pause("chord stop")  # a gate-only stop, not through the IPC
    rec.push(_i(0.1))
    assert _wait_for(lambda: not rec.open)
    assert _moves(sink) == []


# --------------------------------------------------------------------------- the start race
def test_a_gate_stop_landing_between_the_check_and_the_start_closes_the_joystick(
    joystick_with_a_chord_source,
):
    """Review follow-up on #1022: the handler reads ``held`` (False), then a chord or face
    switch pauses the gate, then the joystick starts. Recording that flag as already seen
    left the microphone open under a pause the status reports, with no edge to close it."""
    daemon, gate, _clock, sink = joystick_with_a_chord_source
    gate.sample(CHORDS)
    joystick = daemon._vocaljoystick
    real_toggle = joystick.toggle

    def stop_lands_first(action, scope, reasons):
        gate.pause("chord stop")  # after `held` was computed, before start()
        return real_toggle(action, scope, reasons)

    joystick.toggle = stop_lands_first
    _call(daemon, "resume")
    rec = FakeRecorder.instances[-1]
    assert gate.status().user_paused is True
    rec.push(_i(0.4))
    assert _wait_for(lambda: not rec.open), "the stop already in force closed nothing"
    assert _moves(sink) == []


def test_a_mouth_switch_started_under_a_stop_closes_on_its_first_chunk():
    from tests.test_mouthswitch_wiring import _started, pop_at

    told: list[str] = []
    runner, _sink, _made, ran, d = _started(stop_requested=lambda: True, on_fault=told.append)
    d.advance(0.3, pop_at(0.1))
    assert runner.active is False and runner.view()["scanning"] is False
    assert ran == [] and told == []  # a pause, not a fault
