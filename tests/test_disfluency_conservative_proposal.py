"""The default filter acts only on punctuation-marked evidence. Synthetic text."""
import pytest

from yazses.config import DisfluencyConfig
from yazses.stt.filters.disfluency import filter_transcript


@pytest.mark.parametrize(
    "text",
    [
        "Can you help me delete that old account?",
        "Do you know him",
        "I mean it",
        "New York New York was great",
    ],
)
def test_unmarked_words_are_typed_as_spoken(text):
    assert filter_transcript(text).text == text


@pytest.mark.parametrize(
    "text, wanted",
    [
        ("The tests, you know, are slow", "The tests are slow"),
        ("Meet at three, no wait meet at four", "meet at four"),
        ("The plan is um a bit late", "The plan is a bit late"),
    ],
)
def test_marked_fillers_and_corrections_still_work(text, wanted):
    assert filter_transcript(text).text == wanted


def test_repetition_collapse_opt_in_still_removes_pairs():
    config = DisfluencyConfig(collapse_repetitions=True)
    assert filter_transcript("we need we need time", config).text == "we need time"


@pytest.mark.parametrize(
    "text, wanted",
    [
        # The comma leaves with the filler; the correction must still be seen.
        ("Meet at three, um, no wait meet at four", "meet at four"),
        ("Meet at three, you know, scratch that, meet at four", "meet at four"),
        ("Meet at three, um, uh, no wait meet at four", "meet at four"),
        # No pause was written at all, so nothing is rolled back.
        ("Meet at three um no wait at four", "Meet at three no wait at four"),
        # A governed trigger keeps the user's comma.
        ("The sign says, um, no wait here", "The sign says, no wait here"),
        # Arabic-script punctuation is a pause mark too.
        ("سلام، never mind خداحافظ", "خداحافظ"),
    ],
)
def test_pause_evidence_survives_filler_removal(text, wanted):
    assert filter_transcript(text).text == wanted
