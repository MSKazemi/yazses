"""Stopping a meeting whose live transcript is behind, or whose recording will not read."""
from __future__ import annotations

import dataclasses
import threading

import numpy as np

from yazses.config import MeetingConfig
from yazses.core.daemon import Daemon
from yazses.meeting import controller as controller_mod
from yazses.meeting import store
from yazses.meeting.controller import MeetingController

SR = 1000


class _SlowLiveEngine:
    """Holds the first (live) decode until released; records what ran beside it."""

    def __init__(self):
        self.release = threading.Event()
        self.finished = []

    def transcribe(self, audio, sample_rate=16000):
        assert self.release.wait(10.0)
        self.finished.append(True)
        return "a late line"


def test_finalize_waits_for_the_live_backlog(tmp_path, monkeypatch):
    monkeypatch.setattr(controller_mod, "_STOP_DRAIN_S", 0.05)
    cfg = dataclasses.replace(MeetingConfig(output_dir=str(tmp_path)), diarize=False)
    d = store.new_meeting(cfg, "m1")
    engine = _SlowLiveEngine()
    ctl = MeetingController(
        cfg, d, "m1", engine=engine,
        is_silent=lambda chunk: not np.asarray(chunk).any(), sample_rate=SR,
    )
    seen = {}

    def _batch(audio, config, **kw):
        seen["live_words"] = kw["live_words"]
        raise RuntimeError("stop here")

    monkeypatch.setattr(controller_mod, "finalize_meeting", _batch)
    ctl.start()
    for _ in range(5):
        ctl.feed(np.ones(100, dtype="float32"))
    ctl.stop_capture()
    assert not engine.finished

    threading.Timer(0.2, engine.release.set).start()
    try:
        ctl.finalize(np.zeros(SR, dtype="float32"))
    except RuntimeError:
        pass  # the engine is released late on purpose; the count below is the point
    assert seen["live_words"] == 3


class _UnreadableMeeting:
    meeting_id = "m1"

    def __init__(self, path):
        self.dir = path

    def stop_capture(self):
        raise OSError("cannot read the recording")


def test_a_failed_stop_is_announced(tmp_path, monkeypatch):
    sent = []
    monkeypatch.setattr(
        "yazses.system.notify.notify", lambda title, body, *a, **k: sent.append(body)
    )
    daemon = Daemon.__new__(Daemon)
    daemon._lock = threading.Lock()
    daemon._meeting_controller = _UnreadableMeeting(tmp_path)
    daemon._meeting_recorder = None
    daemon._meeting_lock = None
    daemon._state = type("S", (), {"state": None})()

    reply = daemon._handle_meeting_stop(None)

    assert reply["ok"] is False
    assert len(sent) == 1
    assert "yazses meeting recover m1" in sent[0]
