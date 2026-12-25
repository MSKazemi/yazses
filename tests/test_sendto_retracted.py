"""Text the user took back is not what "send to" hands over."""
from __future__ import annotations

import pytest

from tests.test_scratch_that_daemon import _daemon as _spoken_daemon
from tests.test_scratch_that_daemon import _say
from tests.test_sendto_daemon import _daemon, _Opener
from yazses.audio import speech_presence
from yazses.config import SendtoConfig


def test_a_rewritten_burst_is_the_one_handed_off(mocker):
    opener = _Opener()
    d = _daemon(mocker, opener=opener)
    d._record_typed("meet on friday")

    d._rewrite_undo_records("meet on friday", "meet on monday")
    d._send_to("claude")

    assert opener.calls == ["claude://claude.ai/new?q=meet%20on%20monday"]


def test_a_dropped_burst_is_not_handed_off(mocker):
    opener = _Opener()
    d = _daemon(mocker, opener=opener)
    d._record_typed("never mind this")

    d._rewrite_undo_records("never mind this", "")
    out = d._send_to("claude")

    assert out["ok"] is False and out["reason"] == "empty"
    assert opener.calls == []


def _spoken(mocker, monkeypatch, **sections):
    """A daemon with "send to" on, driven through the real `_on_hold_end`."""
    monkeypatch.setattr(speech_presence, "_default_detector", lambda audio, rate: False)

    def configure(cfg):
        cfg.sendto = SendtoConfig(enabled=True)
        for name, enabled in sections.items():
            getattr(cfg, name).enabled = enabled

    d = _spoken_daemon(configure)
    d._notify_sendto = mocker.MagicMock()
    d._sendto_opener = _Opener()
    return d


@pytest.mark.parametrize(
    ("sections", "phrase"),
    [
        ({}, "scratch that"),
        ({"timeline": True}, "undo that"),
        ({}, "undo"),  # the Ctrl+Z voice command
        ({}, "delete the last word"),
    ],
)
def test_a_burst_taken_back_by_voice_is_not_handed_off(mocker, monkeypatch, sections, phrase):
    d = _spoken(mocker, monkeypatch, **sections)
    _say(d, "first thought")
    _say(d, "please send the report")
    assert d._sendto_last_burst

    _say(d, phrase)
    out = d._send_to("claude")

    assert out["ok"] is False and out["reason"] == "empty"
    assert d._sendto_opener.calls == []


def test_a_command_that_retracts_nothing_keeps_the_burst(mocker, monkeypatch):
    d = _spoken(mocker, monkeypatch)
    _say(d, "please send the report")

    _say(d, "new line")

    assert d._send_to("claude")["ok"] is True


def test_a_burst_dictated_after_a_scratch_is_handed_off(mocker, monkeypatch):
    d = _spoken(mocker, monkeypatch)
    _say(d, "wrong words")
    _say(d, "scratch that")
    _say(d, "right words")

    d._send_to("claude")

    assert "right%20words" in d._sendto_opener.calls[0]
    assert "wrong" not in d._sendto_opener.calls[0]
