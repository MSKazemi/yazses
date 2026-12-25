"""`handsfree pause` reaches every input that can act without the keyboard.

Inputs were added one at a time and the pause missed some (Gesture Chords, then biosignal
switches). The table below classifies every `_build_*` method of the daemon: a new one fails
the first test until it says whether `handsfree pause` has to stop it, and an input named in
the table is then checked against the real handler with the global stop off and on. No
hardware: every device is a fake.
"""
from __future__ import annotations

import ast
import inspect
import threading
import types

import pytest

from yazses.config import Config
from yazses.core import daemon as daemon_module
from yazses.core.daemon import Daemon, _handsfree_paused_switches
from yazses.handsfree.safety import HandsFreeSafety
from yazses.ipc.protocol import Request

#: Builders of an input that can type, click, move the pointer or run a command without the
#: keyboard, with the names `handsfree pause` reports for it.
INPUTS: dict[str, tuple[str, ...]] = {
    "_build_activation_sources": ("EMG switch",),
    "_build_biosignal_source": ("Biosignal switch",),
    "_build_face_gesture_source": ("Face switch",),
    "_build_gaze_targeter": ("Gaze",),
    "_build_headpointer": ("Head-Pointer",),
    "_build_vocaljoystick": ("Vocal Joystick",),
    "_build_mouthswitch": ("Mouth-Sound Switch",),
    "_build_morsevox": ("Vocal Morse",),
    "_build_gesture": ("Gesture Chords",),
}

#: Builders that are no input of their own, and why.
NOT_INPUTS: dict[str, str] = {
    "_build_engine_unless_stopped": "speech decoder",
    "_build_pipeline": "start-up wiring; also binds the keyboard hotkeys",
    "_build_slm_router": "interprets text another input produced",
    "_build_command_profiles": "command vocabulary per application",
    "_build_role_detector": "reads the focused field",
    "_build_focused_app_source": "reads the focused application",
    "_build_gaze_refinement": "learns from the user's own clicks; never acts",
    "_build_perception_source": "camera frames for the inputs above",
    "_build_handsfree_safety": "the global stop itself",
    "_build_mousegrid": "opened only by a spoken command from another input",
    "_build_autostop": "ends a turn the keyboard started",
    "_build_toggle": "latches the keyboard hotkey",
    "_build_governor": "resource limits",
    "_build_window_backend": "used by spoken commands",
    "_build_macro_context": "used by spoken macros",
}


def test_every_builder_is_classified():
    tree = ast.parse(inspect.getsource(daemon_module))
    builders = {
        node.name for node in ast.walk(tree)
        if isinstance(node, ast.FunctionDef) and node.name.startswith("_build_")
    }
    assert not set(INPUTS) & set(NOT_INPUTS)
    assert builders == set(INPUTS) | set(NOT_INPUTS), (
        "classify the new builder: does `handsfree pause` have to stop what it builds?"
    )


class _Toggled:
    def __init__(self, name: str) -> None:
        self.name = name

    def toggle(self, _action, scope, _reasons) -> bool:
        scope.append(self.name)
        return True


class _Camera:
    withheld: tuple[str, ...] = ()
    parked: tuple[str, ...] = ()
    is_on = True

    def withhold(self, names):
        self.withheld = tuple(names)
        return self.withheld

    def restore(self, _names):
        held, self.withheld = self.withheld, ()
        return held


def _everything(gate):
    daemon = Daemon.__new__(Daemon)
    daemon._config = Config()
    daemon._handsfree_safety = gate
    daemon._biosignal = object()
    daemon._biosignal_lock = threading.Lock()
    daemon._biosignal_runner = types.SimpleNamespace(status=lambda: {"last_block_age_s": 0.0})
    daemon._emg_hold = types.SimpleNamespace(release=lambda: None)
    daemon._headpointer = types.SimpleNamespace(active=True, command=lambda _a: {"ok": True})
    daemon._vocaljoystick = _Toggled("Vocal Joystick")
    daemon._mouthswitch = _Toggled("Mouth-Sound Switch")
    daemon._morsevox = _Toggled("Vocal Morse")
    daemon._mousegrid = None
    daemon._camera_switch = _Camera()
    engine = types.SimpleNamespace(paused=False)

    def chords(action):
        engine.paused = action == "pause"
        return {"ok": True}

    daemon._gesture = types.SimpleNamespace(
        runner=types.SimpleNamespace(engine=engine), command=chords
    )
    return daemon


def _handsfree(daemon, action):
    return daemon._handle_handsfree(Request("handsfree", {"action": action}))


def test_pause_with_the_global_stop_off_names_every_input():
    daemon = _everything(None)
    reply = _handsfree(daemon, "pause")
    assert reply["ok"] is True
    assert set(reply["scope"]) == {name for names in INPUTS.values() for name in names}
    assert _handsfree(daemon, "resume")["ok"] is True
    assert _handsfree_paused_switches(daemon) == ()


@pytest.mark.parametrize("gated", [False, True])
def test_a_biosignal_switch_is_refused_until_resume(gated):
    gate = HandsFreeSafety() if gated else None
    daemon = _everything(gate)
    if gate is not None:
        daemon._biosignal_check_gate()  # registers the source; a Resume then arms it
        assert gate.resume().ok
    assert daemon._biosignal_check_gate() is True
    _handsfree(daemon, "pause")
    assert daemon._biosignal_check_gate() is False
    _handsfree(daemon, "resume")
    assert daemon._biosignal_check_gate() is True


def test_pause_releases_a_held_squeeze_with_the_global_stop_off():
    daemon = _everything(None)
    ended: list[bool] = []
    daemon._keyless_local = threading.local()
    daemon._on_hold_end = lambda: ended.append(True)
    daemon._biosignal_mode = "full_text"
    daemon._biosignal_turn = 1
    daemon._biosignal_callbacks = 0
    daemon._biosignal_starting = False
    reply = _handsfree(daemon, "pause")
    assert "Biosignal switch" in reply["scope"]
    assert "Biosignal switch" in _handsfree_paused_switches(daemon)
    assert ended == [True]
    assert daemon._biosignal_latched is True
