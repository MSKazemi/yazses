"""`ask_human` and Punch-In share the hold-to-talk recorder; a hold must win it.

Stopping the recorder from the side take while a key was held closed the microphone
mid-sentence and handed the dictation to the agent (or typed it as a correction).
"""

from __future__ import annotations

import numpy as np

from yazses.config import Config
from yazses.core.daemon import Daemon
from yazses.platform import get_platform
from yazses.platform.base import TrayState


class _Rec:
    def __init__(self):
        self.open = False
        self.stops = 0

    def start(self):
        self.open = True

    def stop(self):
        self.open = False
        self.stops += 1
        return np.full(16000, 0.5, dtype="float32")


class _Eng:
    def __init__(self):
        self.calls = 0

    def transcribe(self, *a, **k):
        self.calls += 1
        return "private dictation"


def _daemon(mocker):
    d = Daemon(config=Config(), platform=get_platform())
    d._recorder, d._engine, d._padding_buffer = _Rec(), _Eng(), None
    d._earcon = mocker.MagicMock()
    d._state.ready = True
    return d


def _hold_during_sleep(d, mocker):
    fired = []

    def _sleep(_s):
        if not fired:
            fired.append(1)
            d._on_hold_start(0)

    mocker.patch("yazses.core.daemon.time.sleep", _sleep)


def test_a_hold_during_ask_human_keeps_its_microphone(mocker, sandbox_paths):
    d = _daemon(mocker)
    _hold_during_sleep(d, mocker)
    assert d._ask_human_listener(30.0) == ""
    assert d._recorder.open and d._recorder.stops == 0
    assert d._engine.calls == 0


def test_a_hold_during_punch_in_keeps_its_microphone(mocker, sandbox_paths):
    d = _daemon(mocker)
    d._config.punch_in.record_seconds = 1.0
    _hold_during_sleep(d, mocker)
    assert d._record_respeak() == ""
    assert d._recorder.open and d._recorder.stops == 0
    assert d._engine.calls == 0


def test_no_side_take_opens_over_a_hold(mocker, sandbox_paths):
    d = _daemon(mocker)
    d._on_hold_start(0)
    assert d._ask_human_listener(30.0) == ""
    assert d._record_respeak() == ""
    assert d._recorder.open and d._recorder.stops == 0


def test_a_stray_release_does_not_type_a_side_take(mocker, sandbox_paths):
    # A face switch delivers its release even when the safety gate refused the press.
    d = _daemon(mocker)
    d._injector = mocker.MagicMock()
    d._recorder.has_clip = True
    token = d._start_side_recording()
    d._on_switch_hold_end()
    assert d._recorder.open and d._recorder.stops == 0
    d._injector.inject.assert_not_called()
    assert d._stop_side_recording(token) is not None


def test_a_side_take_cut_off_by_a_lost_device_is_discarded(mocker, sandbox_paths):
    d = _daemon(mocker)
    d._config.punch_in.record_seconds = 0.0
    d._recorder.stream_interrupted = True
    notify = mocker.patch.object(d, "_notify_mic")
    assert d._record_respeak() == ""
    assert d._engine.calls == 0
    notify.assert_called_once()
    d._earcon.play.assert_called_with("error")


def test_no_side_take_opens_between_release_and_stop(mocker, sandbox_paths):
    d = _daemon(mocker)
    d._injector = mocker.MagicMock()
    d._on_hold_start(0)
    taken = []

    def _before_stop():
        # Runs after the release was accepted and before `recorder.stop()`.
        taken.append(d._start_side_recording())

    proofback = mocker.MagicMock()
    proofback.take_armed.side_effect = _before_stop
    d._proofback = proofback
    d._on_hold_end()
    assert taken == [None]
    assert d._hold_closing is False


def test_no_side_take_opens_while_a_capped_clip_is_being_collected(mocker, sandbox_paths):
    d = _daemon(mocker)
    d._injector = mocker.MagicMock()
    # What `_end_capped_hold` leaves for a keyboard hold: resting state, clip kept.
    d._capped_clip = True
    taken = []
    mocker.patch.object(
        d, "_join_cap_thread", side_effect=lambda: taken.append(d._start_side_recording())
    )
    d._on_hold_end()
    assert taken and set(taken) == {None}
    assert d._hold_closing is False


def test_the_device_monitor_waits_for_a_side_take(mocker, sandbox_paths):
    d = _daemon(mocker)
    d._state.state = TrayState.IDLE
    token = d._start_side_recording()
    assert not d._audio_idle()  # a PortAudio re-init would close the open stream
    assert d._recording_in_flight()
    d._stop_side_recording(token)
    assert d._audio_idle() and not d._recording_in_flight()
