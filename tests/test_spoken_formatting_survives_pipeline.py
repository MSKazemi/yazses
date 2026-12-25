"""A spoken "new line" / "tab key" must survive the stages around [commands] voice_punctuation."""
import pytest

from yazses.config import DisfluencyConfig
from yazses.postprocess.voice_punctuation import apply_voice_punctuation
from yazses.sembr.breaks import semantic_breaks
from yazses.stt.filters.disfluency import filter_transcript


def _filtered(text: str) -> str:
    return filter_transcript(text, DisfluencyConfig(enabled=True)).text


@pytest.mark.parametrize(
    "spoken, typed",
    [
        ("first new line new line second", "first\nsecond".replace("\n", "\n\n")),
        ("new line new line hello", "\n\nhello"),
        ("a tab key tab key b", "a\t\tb"),
        ("x new paragraph new paragraph y", "x\n\n\n\ny"),
        ("one new line new line new line two", "one\n\n\ntwo"),
    ],
)
def test_disfluency_filter_keeps_repeated_formatting_commands(spoken, typed):
    assert apply_voice_punctuation(_filtered(spoken)) == typed


def test_ordinary_repeated_pairs_are_still_removed():
    assert _filtered("open the open the file") == "open the file"


@pytest.mark.parametrize(
    "spoken, typed",
    [
        ("name tab key value", "name\tvalue"),
        ("tab key indented", "\tindented"),
        ("done. tab key next", "done.\tnext"),
        ("first tab key tab key second", "first\t\tsecond"),
    ],
)
def test_semantic_breaks_keep_a_spoken_tab(spoken, typed):
    assert semantic_breaks(apply_voice_punctuation(spoken)) == typed
