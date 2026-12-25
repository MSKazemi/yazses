"""A governed trigger stays prose even when a comma gives it pause evidence.

A rollback needs a punctuation mark before the trigger, so unpunctuated prose never
reaches the governing-word guard. These cases do. Synthetic text.
"""
import pytest

from yazses.stt.filters.disfluency import filter_transcript


@pytest.mark.parametrize(
    "text",
    [
        "Whatever you do, do not, delete that branch",  # negation
        "You should, never mind the warning",  # governing verb
        "Please read the, no wait policy at the door",  # article
        "The sign by the door says, no wait here",  # reporting verb
        "The truth is, no wait time was promised",  # copula
        "As for the noise, they, never mind it",  # subject pronoun
    ],
)
def test_governed_trigger_after_a_comma_is_typed_as_spoken(text):
    assert filter_transcript(text).text == text
