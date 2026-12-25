"""No live streaming partial reaches a password field (Field-Aware Dictation).

Fakes only: stream engine, injector, role detector. Says nothing about AT-SPI.
"""
from __future__ import annotations

import threading

import pytest

from yazses.config import Config
from yazses.core.daemon import Daemon
from yazses.inject.streaming import StreamingInjector
from yazses.platform import get_platform
from yazses.stt.streaming import PartialHypothesis

_PASSWORD = "password text"


class _Injector:
    def __init__(self):
        self.typed: list[str] = []

    def inject(self, text):
        self.typed.append(text)


class _Detector:
    role = ""

    def get_field_role(self):
        return self.role


class _Partials:
    """Moves focus to each role, offers one partial there, then ends the loop."""

    def __init__(self, roles, detector, stop):
        self._roles = list(roles)
        self._detector = detector
        self._stop = stop
        self._n = 0

    def get_partial(self):
        if not self._roles:
            self._stop.set()
            return None
        self._detector.role = self._roles.pop(0)
        self._n += 1
        word = f"w{self._n} "
        return PartialHypothesis(word, True, len(word))


def _typed(roles, *, burst_role="", enabled=True):
    cfg = Config()
    cfg.fieldaware.enabled = enabled
    d = Daemon(config=cfg, platform=get_platform())
    injector = _Injector()
    detector = _Detector()
    stop = threading.Event()
    d._state.field_role = burst_role
    d._target_detector = detector
    d._stream_engine = _Partials(roles, detector, stop)
    d._stream_injector = StreamingInjector(injector)
    d._partial_poll_loop(stop)
    return injector.typed


@pytest.mark.parametrize(
    "roles,burst_role,typed",
    [
        ([_PASSWORD, _PASSWORD], _PASSWORD, []),
        # The burst was refused at hold start: nothing, wherever focus goes next.
        (["text"], _PASSWORD, []),
        # Focus moved into a password field mid-hold, and back out again.
        (["text", _PASSWORD, "text"], "text", ["w1 "]),
        (["", ""], "", ["w1 ", "w2 "]),
        (["text"], "text", ["w1 "]),
    ],
    ids=["password", "refused-at-start", "moved-mid-hold", "unknown", "ordinary"],
)
def test_partials_stop_at_a_password_field(roles, burst_role, typed):
    assert _typed(roles, burst_role=burst_role) == typed


def test_partials_are_typed_when_fieldaware_is_off():
    assert _typed([_PASSWORD], burst_role=_PASSWORD, enabled=False) == ["w1 "]
