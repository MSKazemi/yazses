""""Scratch that" through the real `_on_hold_end`, on the default filters.

Two defects, both invisible to the pure tests of `parse_revise` and the ledger:

* Whisper writes the phrase as "Scratch that." The disfluency filter, on by default and
  running first, read that as a self-correction, returned nothing, and the burst was
  discarded before the revise layer saw it.
* A voice command ("delete the last word", "new line") edits the window or moves the
  caret, but left the ledger as it was. The next "scratch that" then pressed as many
  backspaces as the old burst had, deleting text the user had typed themselves.
"""
from __future__ import annotations

import numpy as np
import pytest

from yazses.audio import speech_presence
from yazses.config import Config
from yazses.core.daemon import Daemon
from yazses.platform import get_platform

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
    """A text field with the caret at the end, so the damage is visible."""

    def __init__(self, text: str) -> None:
        self.text = text

    def inject(self, text):
        self.text += text

    def inject_backspaces(self, count):
        self.text = self.text[: len(self.text) - count]

    def inject_key_sequence(self, keys):
        for key in keys:
            if key == "BackSpace":
                self.text = self.text[:-1]
            elif key in ("ctrl+BackSpace", "alt+BackSpace"):  # delete a word; Mac
                head = self.text.rstrip()
                self.text = head[: head.rfind(" ") + 1]
            elif key == "Return":
                self.text += "\n"


@pytest.fixture(autouse=True)
def _no_speech_model(monkeypatch):
    monkeypatch.setattr(speech_presence, "_default_detector", lambda audio, rate: False)


def _daemon(configure=None):
    cfg = Config()
    cfg.streaming.enabled = False
    cfg.injection.continuation_window_ms = 0
    if configure:
        configure(cfg)
    d = Daemon(config=cfg, platform=get_platform())
    d._recorder = _Recorder()
    d._engine = _Engine()
    d._padding_buffer = None
    d._injector = _Editor(OWN)
    return d


def _say(d, text):
    d._engine.text = text
    d._on_hold_end()


@pytest.mark.parametrize("phrase", ["Scratch that.", "Delete that.", "Scratch that!", "scratch that"])
def test_the_phrase_as_whisper_writes_it_scratches_the_burst(phrase):
    d = _daemon()
    _say(d, BURST)
    assert d._injector.text == OWN + BURST
    _say(d, phrase)
    assert d._injector.text == OWN


@pytest.mark.parametrize("phrase", ["Scratch that.", "scratch that", "Delete that."])
def test_scratch_that_drops_the_staged_burst_and_leaves_committed_text(phrase):
    def staged(cfg):
        cfg.staged.enabled = True

    d = _daemon(staged)
    d._notify_staged = lambda *_a, **_k: None
    d._ledger.record("THIS. ")  # an earlier committed burst, already on screen
    _say(d, BURST)
    assert not d._staged.is_empty
    _say(d, phrase)
    assert d._staged.is_empty
    assert d._injector.text == OWN
    assert d._ledger.last_text() == "THIS. "


@pytest.mark.parametrize("modifier", ["ctrl", "cmd"])
@pytest.mark.parametrize("command", ["Delete the last word.", "New line."])
def test_after_an_editing_command_scratch_that_deletes_nothing(command, modifier):
    d = _daemon()
    d._primary_modifier = lambda: modifier  # macOS sends different keys
    _say(d, BURST)
    _say(d, command)
    after_command = d._injector.text
    assert after_command != OWN + BURST, "the command must have run for this to prove anything"
    _say(d, "Cancel that.")
    assert d._injector.text == after_command


@pytest.mark.parametrize("command", ["Copy.", "Save."])
def test_a_command_that_edits_nothing_keeps_scratch_that_working(command):
    d = _daemon()
    _say(d, BURST)
    _say(d, command)
    _say(d, "scratch that")
    assert d._injector.text == OWN


def test_an_editing_command_also_clears_the_undo_timeline():
    def timeline(cfg):
        cfg.timeline.enabled = True

    d = _daemon(timeline)
    _say(d, BURST)
    _say(d, "New line.")
    after_command = d._injector.text
    _say(d, "undo two words")
    assert d._injector.text == after_command


def test_voice_focus_forgets_what_was_typed_in_the_other_window(monkeypatch):
    from yazses.windowctl import focus

    d = _daemon()
    _say(d, BURST)
    d._window_backend = object()
    monkeypatch.setattr(
        focus, "focus_by_name",
        lambda name, backend: type("W", (), {"id": 1, "title": "browser"})(),
    )
    assert d._try_window_focus("focus the browser", {})
    assert d._ledger.last_text() == ""


def test_a_window_layout_command_forgets_what_was_typed():
    d = _daemon()
    _say(d, BURST)
    d._window_backend = type("B", (), {"perform": lambda self, action: True})()
    assert d._try_window_action("workspace 3", {})
    assert d._ledger.last_text() == ""


def test_text_typed_without_being_recorded_forgets_the_earlier_burst():
    """Otherwise the next scratch counts the old burst back from the new text."""
    from yazses.ipc.protocol import Request

    d = _daemon()
    _say(d, BURST)
    d._state.ready = True
    assert d._handle_inject(Request(method="inject", params={"text": "ab"}, id=1))["ok"]
    _say(d, "scratch that")
    assert d._injector.text == OWN + BURST + "ab"


@pytest.mark.parametrize("switched", [True, False])
def test_gaze_routing_forgets_only_when_it_switched_window(switched):
    class _Targeter:
        last_activated = False

        def retarget(self, activate=True):
            self.last_activated = switched

    d = _daemon()
    _say(d, BURST)
    d._gaze_targeter = _Targeter()
    d._recorder = None
    d._on_hold_start(0)
    assert d._ledger.last_text() == ("" if switched else BURST)
