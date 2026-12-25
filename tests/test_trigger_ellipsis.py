"""Whisper ends a trailing-off utterance with "..." or "…"; the safety words still work."""
from __future__ import annotations

import pytest

from yazses.commands.revise import parse_revise
from yazses.staged.buffer import StagedAction, classify
from yazses.timeline.history import parse_timeline_command


@pytest.mark.parametrize("end", [".", "...", "\u2026"])
def test_scratch_and_undo_survive_an_ellipsis(end):
    assert parse_revise("Scratch that" + end) == "scratch_last"
    assert parse_timeline_command("Undo that" + end) == ("undo", 1, "last")
    assert classify("Scratch that" + end, spoken_commands=False) is StagedAction.UNDO
    assert classify("Discard that" + end, spoken_commands=True) is StagedAction.DISCARD


def test_a_sentence_that_trails_off_is_still_dictation():
    text = "I would scratch that\u2026"
    assert parse_revise(text) is None
    assert parse_timeline_command("I should undo that...") is None
    assert classify(text, spoken_commands=True) is StagedAction.STAGE
    assert classify("Discard that draft...", spoken_commands=True) is StagedAction.STAGE
