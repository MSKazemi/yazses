"""A failed meeting start leaves no folder; a late auto-stop leaves the next meeting alone.

Synthetic evidence only: no microphone, model or notification.
"""
from __future__ import annotations

import threading

import pytest

from yazses.core.daemon import Daemon
from yazses.meeting import store


@pytest.mark.parametrize("audio", [None, b"", b"\0" * 44])
def test_a_folder_with_nothing_recorded_is_removed(tmp_path, audio):
    d = tmp_path / "m1"
    d.mkdir()
    (d / ".lock").write_text("1", encoding="utf-8")
    if audio is not None:
        (d / "audio.wav").write_bytes(audio)

    assert store.discard_empty_meeting(d) is True
    assert not d.exists()


@pytest.mark.parametrize(
    "name, data",
    [("audio.wav", b"\0" * 46), ("live.jsonl", b""), ("notes.md", b"x")],
)
def test_a_folder_holding_anything_is_kept_whole(tmp_path, name, data):
    d = tmp_path / "m1"
    d.mkdir()
    (d / ".lock").write_text("1", encoding="utf-8")
    (d / name).write_bytes(data)

    assert store.discard_empty_meeting(d) is False
    assert sorted(p.name for p in d.iterdir()) == sorted([".lock", name])


class _Running:
    meeting_id = "newer"


def test_a_late_auto_stop_does_not_stop_a_newer_meeting():
    daemon = Daemon.__new__(Daemon)
    daemon._lock = threading.Lock()
    daemon._meeting_controller = _Running()
    daemon._meeting_recorder = None

    reply = daemon._handle_meeting_stop(None, only_id="older")

    assert reply["ok"] is False
    assert daemon._meeting_controller.meeting_id == "newer"
