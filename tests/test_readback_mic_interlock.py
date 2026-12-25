"""`yazses say` and read-back stay quiet while the microphone is open, and never overlap."""
from __future__ import annotations

import pytest

from yazses.config import Config
from yazses.core.daemon import Daemon
from yazses.ipc.protocol import Request
from yazses.platform import get_platform
from yazses.platform.base import TrayState


class _Tts:
    name = "fake"

    def __init__(self) -> None:
        self.spoken: list[str] = []
        self.cancels = 0

    def speak(self, text: str) -> None:
        self.spoken.append(text)

    def cancel(self) -> None:
        self.cancels += 1


class _Deferred:
    pending: list = []

    def __init__(self, target=None, **_kwargs) -> None:
        self._target = target

    def start(self) -> None:
        _Deferred.pending.append(self._target)


@pytest.fixture
def daemon(monkeypatch):
    cfg = Config()
    cfg.tts.enabled = True
    d = Daemon(config=cfg, platform=get_platform())
    d._tts = _Tts()
    _Deferred.pending = []
    monkeypatch.setattr("yazses.core.daemon.threading.Thread", _Deferred)
    return d


def _say(d):
    return d._handle_readback_speak(Request("readback_speak", {"text": "hello"}))


@pytest.mark.parametrize("state", [TrayState.RECORDING, TrayState.ENROLLING])
def test_say_is_refused_while_the_microphone_is_open(daemon, state) -> None:
    daemon._state.state = state

    assert _say(daemon)["ok"] is False
    assert daemon._state.state == state
    assert _Deferred.pending == []


def test_say_is_refused_during_a_side_take(daemon) -> None:
    daemon._side_take = object()

    assert _say(daemon)["ok"] is False


def test_a_recording_that_starts_before_the_worker_silences_it(daemon) -> None:
    assert _say(daemon)["ok"] is True
    daemon._state.state = TrayState.RECORDING
    _Deferred.pending[0]()

    assert daemon._tts.spoken == []
    assert daemon._state.state == TrayState.RECORDING


def test_a_new_utterance_replaces_the_one_playing(daemon) -> None:
    daemon._state.state = TrayState.READBACK

    daemon._speak_readback("second")

    assert daemon._tts.cancels == 1


def test_silencing_stops_a_queued_read_back(daemon) -> None:
    daemon._speak_readback("queued")
    daemon._silence_readback()
    _Deferred.pending[0]()

    assert daemon._tts.spoken == []
