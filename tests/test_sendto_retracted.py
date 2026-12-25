"""Text the user took back is not what "send to" hands over."""
from __future__ import annotations

from tests.test_sendto_daemon import _daemon, _Opener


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
