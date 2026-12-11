"""Shared daemon glue for the hands-free voice-stop tests.

Not a test module (no ``test_`` prefix, so pytest does not collect it). It builds a minimal
stand-in for the daemon with a real ``HandsFreeSafety`` gate, so the tests can drive
``Daemon._try_voice_stop`` without a microphone, camera or socket.
"""
from __future__ import annotations

import types

from yazses.config import Config
from yazses.core.daemon import Daemon
from yazses.handsfree.safety import HandsFreeSafety
from yazses.handsfree.stopword import DEFAULT_STOP_PHRASE


class FakeClock:
    now = 1000.0

    def __call__(self):
        return self.now


def make_daemon(mocker, *, phrase=DEFAULT_STOP_PHRASE, armed=True):
    clock = FakeClock()
    gate = HandsFreeSafety(("headpointer", "facegesture"), clock=clock)
    if armed:
        gate.sample("headpointer")
        gate.sample("facegesture")
        assert gate.resume().ok
    cfg = Config()
    cfg.handsfree_safety.enabled = True
    cfg.handsfree_safety.stop_phrase = phrase
    d = types.SimpleNamespace(
        _config=cfg, _handsfree_safety=gate, _headpointer=None,
        _earcon=mocker.MagicMock(), _gaze_targeter=None, _extra_activations=[],
    )
    d._handle_handsfree = lambda request: Daemon._handle_handsfree(d, request)
    notify = mocker.patch("yazses.system.notify.notify")
    return d, gate, notify


def try_stop(d, text, event=None):
    return Daemon._try_voice_stop(d, text, {} if event is None else event)
