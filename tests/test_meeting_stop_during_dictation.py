"""Stopping a meeting must not end a dictation that is being recorded.

The stop set the state to TRANSCRIBING over a RECORDING dictation. A toggle or
latched auto-stop watcher read that as "the recording ended another way" and dropped
the latch without closing the microphone, so the next press started a new recording
and the dictation was lost.
"""
from __future__ import annotations

import pytest

from tests.test_meeting_daemon import _daemon, _FakeRecorder, _start, _wait_for_finalize
from yazses.meeting.controller import MeetingController
from yazses.platform.base import TrayState


def _meeting(tmp_path, monkeypatch):
    from yazses.core import daemon as daemon_mod

    monkeypatch.setattr(daemon_mod, "AudioRecorder", _FakeRecorder)
    d = _daemon(tmp_path)
    assert _start(d)["ok"] is True
    return d


def test_a_dictation_in_progress_stays_recording(tmp_path, monkeypatch):
    d = _meeting(tmp_path, monkeypatch)
    d._state.state = TrayState.RECORDING  # the user is dictating
    d._handle_meeting_stop(None)
    assert d._state.state == TrayState.RECORDING
    assert _wait_for_finalize(d)
    assert d._state.state == TrayState.RECORDING


def test_a_failed_stop_leaves_the_dictation_recording_too(tmp_path, monkeypatch):
    d = _meeting(tmp_path, monkeypatch)
    d._state.state = TrayState.RECORDING

    def _boom(self):
        raise OSError("disk full")

    monkeypatch.setattr(MeetingController, "stop_capture", _boom)
    assert d._handle_meeting_stop(None)["ok"] is False
    assert d._state.state == TrayState.RECORDING


@pytest.mark.parametrize("fails", [False, True])
def test_an_idle_daemon_returns_to_idle(tmp_path, monkeypatch, fails):
    d = _meeting(tmp_path, monkeypatch)
    if fails:
        monkeypatch.setattr(
            MeetingController, "stop_capture", lambda self: (_ for _ in ()).throw(OSError("x"))
        )
    d._handle_meeting_stop(None)
    assert _wait_for_finalize(d)
    assert d._state.state == TrayState.IDLE
