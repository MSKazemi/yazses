"""What the daemon leaves on the clipboard when typing fails part-way. Fakes only."""
from __future__ import annotations

import numpy as np
import pytest

from yazses.config import Config
from yazses.core.daemon import Daemon
from yazses.inject.clipboard import CopiedAfterPartialTyping
from yazses.platform import get_platform
from yazses.postprocess.prosody import Word

_TEXT = "The first clause is here, and the second one follows it, then a third one."


class _Cleaner:
    def rewrite(self, instruction, text):
        return "the short version"


class _Partial:
    """Types part, puts the request on the clipboard, raises, as LinuxInjector does."""

    def __init__(self, clipboard: list[str], after: int = 0):
        self.clipboard = clipboard
        self.after = after

    def inject(self, text):
        if self.after:
            self.after -= 1
            return
        self.clipboard.append(text)
        raise CopiedAfterPartialTyping("typing failed; the text is on the clipboard")


@pytest.fixture
def clipboard(monkeypatch):
    held: list[str] = []
    monkeypatch.setattr(
        "yazses.system.clipboard.set_clipboard", lambda text: held.append(text) or True
    )
    return held


def _daemon():
    cfg = Config()
    cfg.commands.rewrite = True
    cfg.srpace.enabled = True
    cfg.srpace.wpm = 100000
    return Daemon(config=cfg, platform=get_platform())


def test_a_failed_rewrite_leaves_the_original_on_the_clipboard(monkeypatch, clipboard):
    monkeypatch.setattr(
        "yazses.system.clipboard.read_selection", lambda: "the much longer original text"
    )
    # macOS and Windows refuse a spoken rewrite up front, having no selection reader;
    # this test fakes one, so it must reach the typing step on every platform.
    monkeypatch.setattr(
        "yazses.platform.factory.get_selection_unavailable_reason", lambda: None
    )
    d = _daemon()
    d._cleaner = _Cleaner()
    d._injector = _Partial(clipboard)
    notes: list[str] = []
    monkeypatch.setattr(d, "_notify_rewrite", lambda title, body: notes.append(body))
    event: dict = {}
    assert d._try_rewrite("make this shorter", event) is True
    assert event["rewrite_ok"] is False
    assert clipboard[-1] == "the much longer original text"
    assert "original text is on the clipboard" in notes[-1]


def test_a_failed_paced_clause_leaves_the_whole_text_on_the_clipboard(clipboard):
    d = _daemon()
    with pytest.raises(CopiedAfterPartialTyping):
        d._inject_paced(_TEXT, _Partial(clipboard, after=1), {})
    assert clipboard[-1] == _TEXT


class _Recorder:
    def stop(self):
        return np.full(16000, 0.5, dtype="float32")


class _Engine:
    def transcribe_words(self, *args, **kwargs):
        return "over there", [Word("over", 0, 1, 0.99), Word(" there", 1, 2, 0.1)]


class _Field:
    def __init__(self, role):
        self.role = role

    def get_field_role(self):
        return self.role


@pytest.mark.parametrize("role, held", [("password text", False), ("text", True)])
def test_re_ask_never_holds_words_from_a_refused_field(role, held, clipboard):
    cfg = Config()
    cfg.filters.disfluency.enabled = False
    cfg.streaming.enabled = False
    cfg.fieldaware.enabled = True
    cfg.reask.enabled = True
    d = Daemon(config=cfg, platform=get_platform())
    d._recorder = _Recorder()
    d._engine = _Engine()
    d._padding_buffer = None
    d._injector = _Partial(clipboard)
    d._state.target_ok = True
    d._state.field_role = role
    d._target_detector = _Field(role)
    d._on_hold_end()
    assert (d._reask is not None and d._reask.pending is not None) is held
    if held:
        d._reask.cancel()
    assert clipboard == []
