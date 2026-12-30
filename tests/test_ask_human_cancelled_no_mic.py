"""A question cancelled before any sound plays never opens the microphone."""

from __future__ import annotations

import sys
import threading
import types

import pytest

from yazses.mcp.ask import AskHumanService, Refusal
from yazses.tts.kokoro import KokoroTtsBackend


def test_a_cancel_during_synthesis_plays_nothing_and_does_not_listen(monkeypatch):
    played: list[object] = []
    fake_sd = types.ModuleType("sounddevice")
    fake_sd.play = lambda *a: played.append(a)
    fake_sd.wait = lambda: None
    fake_sd.stop = lambda: None
    monkeypatch.setitem(sys.modules, "sounddevice", fake_sd)

    tts = KokoroTtsBackend.__new__(KokoroTtsBackend)
    tts._cancel = threading.Event()
    tts._claim_lock = threading.Lock()
    tts._claimed = False
    tts._playback_listener = None
    tts._voice, tts._speed = "v", 1.0

    class _Model:
        def create(self, _chunk, **_kw):
            tts.cancel()  # the hotkey goes down while the sentence is synthesised
            return [0.0], 24000

    tts._kokoro = _Model()
    listened: list[float] = []
    service = AskHumanService(
        speaker=tts,
        listener=lambda t: listened.append(t) or "x",
        max_per_hour=1,
        enabled=True,
        is_holding=lambda: False,
        clock=lambda: 0.0,
    )
    for _ in range(2):  # twice: the cancelled question is not charged
        with pytest.raises(Refusal, match="before any of it") as info:
            service.ask("anyone?", caller="a", timeout_s=1)
        assert info.value.deferred is True
    assert played == [] and listened == []


def test_a_hold_still_down_after_the_question_does_not_restart_the_recorder():
    holding: list[bool] = []

    class _Speaker:
        def speak(self, _text):
            holding.append(True)  # the user presses the hotkey part way through

    listened: list[float] = []
    service = AskHumanService(
        speaker=_Speaker(),
        listener=lambda t: listened.append(t) or "x",
        max_per_hour=1,
        enabled=True,
        is_holding=lambda: bool(holding),
        clock=lambda: 0.0,
    )
    with pytest.raises(Refusal, match="started talking") as info:
        service.ask("anyone?", caller="a", timeout_s=1)
    assert info.value.deferred is True
    assert listened == []
