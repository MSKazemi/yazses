"""Resuming one source does not lift the global hands-free pause (#816).

`yazses gesture resume` and `yazses headpointer resume` call ``gate.resume([source])``. Before
this fix that cleared the gate's ``user_paused`` flag, while every other source stayed
disarmed. The gate sources were safe -- each still needed its own re-arm -- but the consumers
that are *not* gate sources (Voice Mouse Grid, Vocal Joystick, Mouth-Sound Switch, Vocal Morse)
read only ``user_paused``, so a pause followed by `gesture resume` quietly let the mouse grid
open and click again, which nobody had asked for. ADR-v2-148: after a user pause, recovery is
an explicit resume.

Pure: the real gate, the real mouse-grid runtime, a fake pointer sink.
"""
from __future__ import annotations

from tests.pointer_fake import FakePointerSink
from yazses.config import MousegridConfig
from yazses.handsfree.safety import HandsFreeSafety, SafetyState
from yazses.mousegrid.runtime import build_mousegrid

POINTER, CHORDS, FACE = "headpointer", "gesture", "facegesture"
SOURCES = (POINTER, CHORDS, FACE)
SCREEN = (0.0, 0.0, 900.0, 900.0)


class _Clock:
    def __init__(self) -> None:
        self.ms = 10_000.0

    def __call__(self) -> float:
        return self.ms


def _paused_gate(clock: _Clock) -> HandsFreeSafety:
    gate = HandsFreeSafety(SOURCES, clock=clock)
    for source in SOURCES:
        gate.sample(source)
    assert gate.resume().ok
    gate.pause("paused by the user")
    return gate


def test_a_one_source_resume_arms_that_source_and_keeps_the_pause():
    gate = _paused_gate(_Clock())
    result = gate.resume([CHORDS])
    assert result.ok and result.armed == (CHORDS,)
    assert gate.gate(CHORDS).allowed
    assert not gate.gate(POINTER).allowed
    assert not gate.gate(FACE).allowed
    status = gate.status()
    assert status.user_paused is True
    assert status.state is SafetyState.PAUSED
    # The summary says the stop still holds, and which source is the exception.
    assert status.reason == f"paused by the user — re-armed: {CHORDS}"
    assert "(" not in status.reason


def test_the_mouse_grid_stays_paused_after_a_gesture_resume():
    """The user-visible bug: the grid opened again after `handsfree pause` + `gesture resume`."""
    gate = _paused_gate(_Clock())
    grid = build_mousegrid(MousegridConfig(enabled=True), pointer_factory=FakePointerSink,
                           safety=gate)
    grid._region_provider = lambda: SCREEN
    assert grid.handle_transcript("mouse grid") == "refused"

    assert gate.resume([CHORDS]).ok
    assert grid.handle_transcript("mouse grid") == "refused", "a chord resume re-enabled the grid"

    assert gate.resume().ok  # `yazses handsfree resume`: the explicit global re-arm
    assert grid.handle_transcript("mouse grid") == "opened"


def test_a_stop_after_a_one_source_resume_stops_that_source_again():
    """The pause is already in force; a second stop must still disarm the re-armed source."""
    gate = _paused_gate(_Clock())
    assert gate.resume([POINTER]).ok
    assert gate.gate(POINTER).allowed
    gate.pause("voice stop")
    assert not gate.gate(POINTER).allowed
    assert gate.gate(POINTER).clear_pending is False, "the epoch was bumped once, not twice"
    assert gate.status().reason == "paused by the user", "the first stop's reason is kept"


def test_a_second_stop_with_nothing_armed_changes_nothing():
    gate = _paused_gate(_Clock())
    before = gate.status()
    gate.pause("again")
    after = gate.status()
    assert after.epoch == before.epoch and after.reason == before.reason


def test_resuming_every_source_by_name_still_keeps_the_pause():
    """Only `handsfree resume` lifts the pause, however many sources are resumed by name."""
    gate = _paused_gate(_Clock())
    assert gate.resume([POINTER]).ok
    assert gate.resume([CHORDS, FACE]).ok
    for source in SOURCES:
        assert gate.gate(source).allowed
    status = gate.status()
    assert status.user_paused is True
    assert status.state is SafetyState.PAUSED

    assert gate.resume().ok
    status = gate.status()
    assert status.user_paused is False
    assert status.state is SafetyState.ACTIVE


def test_the_only_registered_source_resumed_by_name_keeps_the_pause():
    """The daemon pre-registers only Head-Pointer and/or chords; with chords alone the gate
    knows one source. Resuming it by name used to count as "every source resumed" and lift
    the pause, re-enabling the mouse grid and the voice inputs that read only ``user_paused``."""
    gate = HandsFreeSafety((CHORDS,), clock=_Clock())
    gate.sample(CHORDS)
    assert gate.resume().ok
    gate.pause("paused by the user")
    grid = build_mousegrid(MousegridConfig(enabled=True), pointer_factory=FakePointerSink,
                           safety=gate)
    grid._region_provider = lambda: SCREEN

    result = gate.resume([CHORDS])
    assert result.ok and result.armed == (CHORDS,)
    assert gate.gate(CHORDS).allowed
    status = gate.status()
    assert status.user_paused is True
    assert status.state is SafetyState.PAUSED
    assert grid.handle_transcript("mouse grid") == "refused"

    assert gate.resume().ok  # `yazses handsfree resume`
    assert gate.status().user_paused is False
    assert grid.handle_transcript("mouse grid") == "opened"


def test_both_registered_sources_resumed_by_name_keep_the_pause():
    gate = HandsFreeSafety((POINTER, CHORDS), clock=_Clock())
    for source in (POINTER, CHORDS):
        gate.sample(source)
    assert gate.resume().ok
    gate.pause("paused by the user")
    assert gate.resume([POINTER]).ok
    assert gate.resume([CHORDS]).ok
    status = gate.status()
    assert status.user_paused is True
    assert status.state is SafetyState.PAUSED
    assert status.reason == f"paused by the user — re-armed: {CHORDS}, {POINTER}"


def test_a_refused_one_source_resume_keeps_the_pause():
    clock = _Clock()
    gate = _paused_gate(clock)
    clock.ms += 5_000  # every camera went quiet
    result = gate.resume([CHORDS])
    assert not result.ok and result.refused == (CHORDS,)
    assert gate.status().user_paused is True


def test_a_re_armed_hold_only_switch_keeps_its_auto_rearm_while_the_pause_holds():
    """ADR-v2-148 amendment: the opt-in survives for a source the user re-armed by name."""
    clock = _Clock()
    gate = HandsFreeSafety(SOURCES, clock=clock)
    gate.allow_auto_rearm(FACE, 1_000.0)
    for source in SOURCES:
        gate.sample(source)
    assert gate.resume().ok
    gate.pause("paused by the user")
    assert gate.resume([FACE]).ok
    clock.ms += 2_000
    gate.poll()  # a glance away: staleness disarm
    assert not gate.gate(FACE).allowed
    for _ in range(15):
        clock.ms += 100
        gate.sample(FACE)
    assert gate.gate(FACE).allowed
    assert not gate.gate(POINTER).allowed and gate.status().user_paused is True


def test_the_pause_still_blocks_auto_rearm_for_a_source_it_disarmed():
    clock = _Clock()
    gate = HandsFreeSafety(SOURCES, clock=clock)
    gate.allow_auto_rearm(FACE, 1_000.0)
    for source in SOURCES:
        gate.sample(source)
    assert gate.resume().ok
    gate.pause("paused by the user")
    assert gate.resume([CHORDS]).ok
    for _ in range(30):
        clock.ms += 100
        for source in SOURCES:
            gate.sample(source)
    assert not gate.gate(FACE).allowed
