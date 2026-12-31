"""`handsfree pause` reaches gaze routing and deixis, and a gaze target is never replayed.

Two defects, both ADR-v2-148. With `[handsfree_safety]` on, a pause did not gate gaze: a hold
could still move focus and "close this" could still act. And a `retarget()` that raised kept
the previous hold's decision, so a deixis command could act on an earlier window. All fakes:
no camera, no X11, no microphone.
"""
from __future__ import annotations

from dataclasses import replace

import numpy as np
import pytest

from yazses.config import Config, GazeConfig
from yazses.core.daemon import Daemon
from yazses.gaze.calibrate import CalibrationMap
from yazses.gaze.confidence import GazeSample
from yazses.gaze.targeter import GazeTargeter
from yazses.handsfree.safety import HandsFreeSafety
from yazses.platform import get_platform


class _Backend:
    def __init__(self) -> None:
        self.samples = 0

    def estimate_sample(self):
        self.samples += 1
        return GazeSample(700, 500, confidence=0.9)  # the right-hand pane

    def close(self) -> None:
        pass


class _Desktop:
    def __init__(self) -> None:
        self.failing: str | None = None
        self.activated: list = []
        self.closed: list = []
        self.minimized: list = []

    def focused_window(self):
        if self.failing == "focused_window":
            raise TimeoutError("xdotool")
        return "editor"

    def list_windows(self):
        if self.failing == "list_windows":
            raise TimeoutError("xdotool")
        return [("editor", 0, 0, 500, 1000), ("browser", 500, 0, 500, 1000)]

    def activate(self, wid) -> None:
        self.activated.append(wid)

    def close(self, wid) -> None:
        self.closed.append(wid)

    def minimize(self, wid) -> None:
        self.minimized.append(wid)

    def touched(self) -> list:
        return self.activated + self.closed + self.minimized


def _targeter():
    backend, desktop = _Backend(), _Desktop()
    cal = CalibrationMap(A=np.array([[1.0, 0.0, 0.0], [0.0, 1.0, 0.0]]))
    return GazeTargeter(backend, cal, desktop, confidence_min=0.5), backend, desktop


def _daemon(**gaze) -> Daemon:
    cfg = replace(Config(), gaze=replace(GazeConfig(), enabled=True, deixis=True, **gaze))
    daemon = Daemon(config=cfg, platform=get_platform())
    daemon._recorder = None
    return daemon


@pytest.fixture
def notify(mocker):
    return mocker.patch("yazses.system.notify.notify")


# -- a failed retarget drops the previous target ---------------------------------


@pytest.mark.parametrize("failing", ["focused_window", "list_windows"])
def test_a_retarget_that_raises_keeps_no_earlier_decision(failing) -> None:
    targeter, _, desktop = _targeter()
    targeter.retarget()
    assert targeter.last_decision is not None and targeter.last_activated

    desktop.failing = failing
    with pytest.raises(TimeoutError):
        targeter.retarget()

    assert targeter.last_decision is None
    assert targeter.last_grounding is None
    assert targeter.last_activated is False


@pytest.mark.parametrize("phrase", ["close this", "focus that", "minimize that"])
def test_deixis_after_a_failed_retarget_touches_no_window(phrase, notify) -> None:
    targeter, _, desktop = _targeter()
    daemon = _daemon(route_dictation=False, confirm_destructive=False)
    daemon._gaze_targeter = targeter
    daemon._on_hold_start(0)
    desktop.failing = "list_windows"
    daemon._on_hold_start(0)

    event: dict = {}
    assert daemon._try_deixis(phrase, event)

    assert event["discard_reason"] == "deixis_no_target"
    assert desktop.touched() == []


# -- the pause, with the global stop on ------------------------------------------


def test_a_paused_hold_takes_no_sample_and_moves_no_focus() -> None:
    targeter, backend, desktop = _targeter()
    daemon = _daemon(route_dictation=True)
    daemon._gaze_targeter = targeter
    daemon._handsfree_safety = gate = HandsFreeSafety()
    gate.pause("paused by the user")

    daemon._on_hold_start(0)

    assert backend.samples == 0
    assert desktop.activated == []
    assert targeter.last_decision is None


@pytest.mark.parametrize("phrase", ["close this", "focus that", "minimize that"])
def test_a_pause_refuses_deixis_on_the_target_of_an_earlier_hold(phrase, notify) -> None:
    targeter, _, desktop = _targeter()
    daemon = _daemon(route_dictation=False, confirm_destructive=False)
    daemon._gaze_targeter = targeter
    daemon._handsfree_safety = gate = HandsFreeSafety()
    daemon._on_hold_start(0)
    gate.pause("paused by the user")  # after the hold's own sample

    event: dict = {}
    assert daemon._try_deixis(phrase, event)  # consumed, never typed

    assert event["discard_reason"] == "deixis_paused"
    assert desktop.touched() == []
    assert notify.called


def test_a_confirm_button_shown_before_the_pause_does_not_act(notify) -> None:
    targeter, _, desktop = _targeter()
    daemon = _daemon(route_dictation=False, confirm_destructive=True)
    daemon._gaze_targeter = targeter
    daemon._handsfree_safety = gate = HandsFreeSafety()
    daemon._on_hold_start(0)
    assert daemon._try_deixis("close this", {})
    on_action = notify.call_args.kwargs["on_action"]

    gate.pause("paused by the user")
    on_action("do")

    assert desktop.closed == []


def test_resume_restores_gaze_routing_and_deixis() -> None:
    targeter, _, desktop = _targeter()
    daemon = _daemon(route_dictation=True)
    daemon._gaze_targeter = targeter
    daemon._handsfree_safety = gate = HandsFreeSafety()
    gate.pause("paused by the user")
    assert gate.resume().ok

    daemon._on_hold_start(0)
    assert daemon._try_deixis("focus that", {})

    assert desktop.activated == ["browser", "browser"]


def test_a_gate_that_cannot_answer_counts_as_paused() -> None:
    class _Broken:
        def status(self):
            raise RuntimeError("broken")

    daemon = _daemon()
    daemon._handsfree_safety = _Broken()

    assert daemon._handsfree_paused() is True
