"""Hands-free listeners stand down while the microphone is on a side exchange.

`ask_human` and the Punch-In re-speak leave the tray state IDLE, so "busy" cannot be read
from the state alone. Fakes only: no microphone, no pointer, no injector.
"""
from __future__ import annotations

import threading

import numpy as np
import pytest

from yazses.config import Config
from yazses.core.daemon import Daemon
from yazses.morsevox.mode import resolve
from yazses.morsevox.runtime import MorseRunner
from yazses.mouthswitch.runtime import MouthSwitchRunner
from yazses.platform.base import TrayState


class _State:
    state = TrayState.IDLE


@pytest.mark.parametrize("builder", ["vocaljoystick", "mouthswitch", "morsevox"])
def test_a_side_exchange_is_busy_for_every_hands_free_listener(builder, monkeypatch):
    seen = {}

    def capture(*_args, **kwargs):
        seen["busy"] = kwargs["busy"]
        return (None, []) if builder == "morsevox" else None

    module = {
        "vocaljoystick": "yazses.vocaljoystick.runtime.build_vocaljoystick",
        "mouthswitch": "yazses.mouthswitch.runtime.build_mouthswitch",
        "morsevox": "yazses.morsevox.runtime.build_morse_runner",
    }[builder]
    monkeypatch.setattr(module, capture)

    cfg = Config()
    getattr(cfg, builder).enabled = True
    daemon = Daemon.__new__(Daemon)
    daemon._config = cfg
    daemon._state = _State()
    daemon._side_mic_turn = threading.Lock()
    daemon._handsfree_safety = None
    daemon._tts = None
    daemon._earcon = type("E", (), {"enabled": False})()
    daemon._platform = type("P", (), {"pointer_factory": None})()
    getattr(daemon, f"_build_{builder}")(cfg)

    assert seen["busy"]() is False
    with daemon._side_mic_turn:
        assert seen["busy"]() is True
    assert seen["busy"]() is False


def test_a_hushed_switch_cancels_its_name_once_not_again_on_the_busy_chunk():
    stops = []
    runner = MouthSwitchRunner.__new__(MouthSwitchRunner)
    runner._scan_lock = threading.Lock()
    runner._scanner = type("S", (), {"stop": lambda self, now: None})()
    runner._clock = lambda: 0.0
    runner._announcer = type("A", (), {"stop": lambda self: stops.append(1)})()
    runner._announced = (1, 0)

    runner.hush()  # before the question claims the voice
    runner._stop_scan(0.0)  # what the next busy chunk does

    assert stops == [1]


def test_a_resume_during_a_pause_keeps_its_own_morse_worker():
    resumed = threading.Event()

    class Recorder:
        def __init__(self, on_chunk):
            self.on_chunk = on_chunk

        def start(self):
            pass

        def stop(self):
            # A resume from another thread lands while the old stream is closing.
            if not resumed.is_set():
                resumed.set()
                runner.toggle("resume", [], [])
            return np.zeros(0, dtype=np.float32)

    mode, _notes = resolve(1.0, 3.0, 0.02, dot_max_ms=200.0, letter_gap_ms=600.0,
                           word_gap_ms=1400.0)
    runner = MorseRunner(mode, recorder_factory=Recorder, inject=lambda text: None)
    runner.start()
    old_worker = runner._worker
    runner.toggle("pause", [], [])
    new_worker = runner._worker
    try:
        assert old_worker is not None and not old_worker.is_alive()
        assert new_worker is not None
        new_worker.join(timeout=0.2)
        assert new_worker.is_alive()
    finally:
        runner.stop()
