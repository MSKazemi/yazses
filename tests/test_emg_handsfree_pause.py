"""`handsfree pause` stops `[emg]` input, and an EMG hold is keyless (ADR-v2-148, #1020).

A paused user could still start a recording by squeezing, and a capped EMG take waited for a
key-up that no key would send.
"""
from __future__ import annotations

import threading
import types

import pytest

from yazses.core.daemon import Daemon
from yazses.handsfree.safety import HandsFreeSafety
from yazses.handsfree.switchhold import SwitchHold
from yazses.ipc.protocol import Request


def _daemon(gate=None):
    calls: list[tuple[str, bool]] = []
    d = types.SimpleNamespace(
        _handsfree_safety=gate, _headpointer=None, _vocaljoystick=None, _mouthswitch=None,
        _morsevox=None, _mousegrid=None, _biosignal=None, _camera_switch=None,
        _handsfree_switches_paused=False, _keyless_local=threading.local(),
    )
    for name in (
        "_keyless_hold", "_is_keyless_hold", "_switches_paused", "_handsfree_paused",
        "_emg_start", "_on_emg_hold_start", "_on_emg_hold_end", "_on_emg_command_hold_start",
        "_on_emg_command_hold_end", "_on_switch_hold_start", "_on_switch_hold_end",
        "_on_switch_command_hold_start", "_on_switch_command_hold_end",
    ):
        setattr(d, name, types.MethodType(getattr(Daemon, name), d))
    d._on_hold_start = lambda _n: calls.append(("start", d._is_keyless_hold()))
    d._on_hold_end = lambda: calls.append(("end", d._is_keyless_hold()))
    d._on_command_hold_start = lambda _n: calls.append(("command", d._is_keyless_hold()))
    d._on_command_hold_end = lambda: calls.append(("command_end", d._is_keyless_hold()))
    d._emg_hold = SwitchHold(paused=d._switches_paused)
    return d, calls


def _handsfree(d, action):
    return Daemon._handle_handsfree(d, Request("handsfree", {"action": action}))


def test_an_emg_hold_is_marked_keyless():
    d, calls = _daemon()
    d._on_emg_hold_start(0)
    d._on_emg_hold_end()
    d._on_emg_command_hold_start(0)
    d._on_emg_command_hold_end()
    assert calls == [("start", True), ("end", True), ("command", True), ("command_end", True)]


@pytest.mark.parametrize("gated", [False, True])
def test_pause_ends_a_held_squeeze_once_and_refuses_the_next(gated):
    d, calls = _daemon(HandsFreeSafety() if gated else None)
    d._on_emg_hold_start(0)
    reply = _handsfree(d, "pause")
    assert reply["ok"] is True
    assert [c for c, _ in calls] == ["start", "end"]
    d._on_emg_hold_end()  # the muscle relaxes
    d._on_emg_hold_start(0)
    d._on_emg_hold_end()
    assert [c for c, _ in calls] == ["start", "end"]

    assert _handsfree(d, "resume")["ok"] is True
    d._on_emg_hold_start(0)
    assert [c for c, _ in calls] == ["start", "end", "start"]


def test_resume_names_the_emg_switch():
    for gate in (None, HandsFreeSafety()):
        d, _ = _daemon(gate)
        _handsfree(d, "pause")
        assert "EMG switch" in _handsfree(d, "resume")["scope"]


def test_a_release_with_nothing_held_ends_nothing():
    d, calls = _daemon()
    d._on_emg_hold_end()
    assert calls == []


def test_a_release_during_a_slow_start_ends_after_it():
    order: list[str] = []
    hold = SwitchHold(paused=lambda: False)

    def begin():
        assert hold.release() is True
        order.append("started")

    hold.start(begin, lambda: order.append("ended"))
    assert order == ["started", "ended"]


def test_a_pause_nobody_announced_releases_the_hold():
    """A chord or face switch pauses the gate directly, without the IPC handler."""
    paused = threading.Event()
    ended = threading.Event()
    hold = SwitchHold(paused=paused.is_set, watch=lambda: True, poll_s=0.01)
    hold.start(lambda: None, ended.set)
    paused.set()
    assert ended.wait(5.0)
    hold.close()


def test_close_forgets_the_hold_without_ending_it():
    ended: list[bool] = []
    hold = SwitchHold(paused=lambda: False)
    hold.start(lambda: None, lambda: ended.append(True))
    hold.close()
    assert hold.release() is False and ended == []


def test_a_release_that_failed_on_pause_is_retried_by_the_device_release():
    attempts: list[int] = []

    def end():
        attempts.append(1)
        if len(attempts) == 1:
            raise RuntimeError("recorder busy")

    hold = SwitchHold(paused=lambda: False)
    hold.start(lambda: None, end)
    with pytest.raises(RuntimeError):
        hold.release()  # the pause
    assert hold.release() is True  # the muscle relaxes
    assert hold.release() is False and len(attempts) == 2
