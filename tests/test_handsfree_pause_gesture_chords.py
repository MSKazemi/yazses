"""`handsfree pause` reaches Gesture Chords with the global stop off.

With `[handsfree_safety]` off the pause stops each running input on its own (#1017). Chords
were missed: a bound nod still ran its command, or clicked, while the user had paused every
hands-free input. The real handler, runtime and chord engine are used; no camera.
"""
from __future__ import annotations

import types

from yazses.config import Config
from yazses.core.daemon import Daemon
from yazses.gesture.engine import ChordEngine
from yazses.gesture.runtime import GestureRuntime
from yazses.ipc.protocol import Request


def _rig():
    ran: list[str] = []
    engine = ChordEngine({"nod": "go"}, {"go": lambda: ran.append("go")},
                         window_s=0.1, refractory_s=0.1)
    runner = types.SimpleNamespace(engine=engine, running=True,
                                   sensors=types.SimpleNamespace(watching=()))
    daemon = Daemon.__new__(Daemon)
    daemon._config = Config()
    daemon._gesture = GestureRuntime(runner=runner)

    def nod(at: float) -> None:
        engine.frame(True, at)
        engine.pulse("nod", at)
        engine.tick(at + 0.5)
        engine.tick(at + 1.0)

    def handsfree(action: str) -> dict:
        return daemon._handle_handsfree(Request("handsfree", {"action": action}))

    return daemon, engine, ran, nod, handsfree


def test_pause_stops_chords_and_resume_restores_them():
    daemon, engine, ran, nod, handsfree = _rig()
    nod(1.0)
    assert ran == ["go"]

    reply = handsfree("pause")
    assert reply["ok"] and "Gesture Chords" in reply["scope"]
    nod(10.0)
    assert ran == ["go"]

    from yazses.core.daemon import _handsfree_paused_switches

    assert _handsfree_paused_switches(daemon) == ("Gesture Chords",)
    # A second pause must not forget that this pause is the one holding the chords.
    handsfree("pause")
    reply = handsfree("resume")
    assert reply["ok"] and "Gesture Chords" in reply["scope"]
    nod(20.0)
    assert ran == ["go", "go"]


def test_resume_leaves_chords_the_user_paused_separately():
    daemon, engine, ran, nod, handsfree = _rig()
    daemon._handle_gesture(Request("gesture", {"action": "pause"}))
    handsfree("pause")
    handsfree("resume")
    assert engine.paused
    nod(1.0)
    assert ran == []


def test_resume_leaves_a_pause_the_user_asked_for_during_the_handsfree_pause():
    daemon, engine, _ran, _nod, handsfree = _rig()
    handsfree("pause")
    daemon._handle_gesture(Request("gesture", {"action": "pause"}))
    handsfree("resume")
    assert engine.paused
