"""An erase that stopped part-way must not be sent again.

A timeout can leave some BackSpaces sent. Keeping the undo record then makes the next
"scratch that" or "undo" send the full count, deleting the user's own text.
"""
from __future__ import annotations

import subprocess

import numpy as np
import pytest

from yazses.audio import speech_presence
from yazses.config import Config
from yazses.contour.wiring import scratch_last_burst
from yazses.core.daemon import Daemon
from yazses.inject.erase import PartialEraseError, send_backspaces
from yazses.platform import get_platform

pytestmark = pytest.mark.usefixtures("sandbox_paths")

OWN = "Dear Anna, KEEP THIS. "
BURST = "please send the report"


class _Recorder:
    def stop(self):
        return np.full(16000, 0.5, dtype="float32")


class _Engine:
    text = ""

    def transcribe(self, *args, **kwargs):
        return self.text


class _Editor:
    """A text field; ``stall`` sends five presses and then times out, once."""

    def __init__(self) -> None:
        self.text = OWN
        self.stall = False

    def inject(self, text):
        self.text += text

    def inject_backspaces(self, count):
        self.text = self.text[: len(self.text) - count]

    def inject_key_sequence(self, keys):
        if self.stall:
            self.stall = False
            self.inject_backspaces(5)
            raise subprocess.TimeoutExpired("xdotool", 10)
        self.inject_backspaces(len(keys))


@pytest.fixture(autouse=True)
def _no_speech_model(monkeypatch):
    monkeypatch.setattr(speech_presence, "_default_detector", lambda audio, rate: False)


def _daemon():
    cfg = Config()
    cfg.streaming.enabled = False
    cfg.commands.enabled = False
    cfg.filters.disfluency.enabled = False
    cfg.injection.continuation_window_ms = 0
    cfg.revise.enabled = True
    cfg.timeline.enabled = True
    d = Daemon(config=cfg, platform=get_platform())
    d._recorder = _Recorder()
    d._engine = _Engine()
    d._padding_buffer = None
    d._injector = _Editor()
    d.notices = []
    d._notify_mic = lambda title, body, **kw: d.notices.append(title)
    d._report_failure = lambda *a, **kw: None
    return d


def _say(d, text):
    d._engine.text = text
    d._on_hold_end()


@pytest.mark.parametrize("first", ["scratch that", "undo"])
@pytest.mark.parametrize("again", ["scratch that", "undo"])
def test_a_repeat_after_a_partial_erase_deletes_nothing_more(first, again):
    d = _daemon()
    _say(d, BURST)
    d._injector.stall = True

    _say(d, first)
    left = d._injector.text
    assert left == OWN + BURST[:-5]
    _say(d, again)

    assert d._injector.text == left
    assert any("part-way" in title for title in d.notices)


@pytest.mark.parametrize("first", ["scratch that", "undo"])
@pytest.mark.parametrize("again", ["scratch that", "undo"])
def test_the_two_undos_never_erase_the_same_burst_twice(first, again):
    d = _daemon()
    _say(d, BURST)

    _say(d, first)
    _say(d, again)

    assert d._injector.text == OWN


def test_scratch_that_after_a_word_undo_takes_only_the_rest():
    d = _daemon()
    _say(d, BURST)

    _say(d, "undo the last word")
    _say(d, "scratch that")

    assert d._injector.text == OWN


def test_scratch_that_after_redo_takes_the_redone_word():
    d = _daemon()
    _say(d, BURST)
    _say(d, "undo the last word")
    _say(d, "redo")

    _say(d, "scratch that")

    assert d._injector.text == OWN + BURST.rsplit(" ", 1)[0]


def test_redo_leaves_no_ledger_record_while_revise_is_off():
    d = _daemon()
    d._config.revise.enabled = False
    _say(d, BURST)
    _say(d, "undo the last word")
    _say(d, "redo")

    assert d._ledger.last_text() == ""


def test_the_hummed_undo_reports_a_partial_erase():
    d = _daemon()
    _say(d, BURST)
    d._injector.stall = True

    with pytest.raises(PartialEraseError):
        scratch_last_burst(d._ledger, d._injector, target_ok=True)


@pytest.mark.parametrize("error", [FileNotFoundError, PermissionError])
def test_a_tool_that_never_started_is_not_a_partial_erase(error):
    class Missing:
        def inject_key_sequence(self, keys):
            raise error("xdotool")

    with pytest.raises(error):
        send_backspaces(Missing(), 3)
