"""The default repeated-phrase filter must not cut dictated number words."""
from __future__ import annotations

import pytest

from yazses.stt.filters.disfluency import filter_transcript


@pytest.mark.parametrize(
    "text",
    [
        "twenty five twenty five",
        "call nineteen eighty nineteen eighty",
        "fifteen thirty fifteen thirty",
        "one hundred one hundred",
        "five thousand five thousand",
        "twenty-five thirty twenty-five thirty",
        "Forty two, forty two,",
    ],
)
def test_repeated_number_words_above_ten_survive(text: str) -> None:
    assert filter_transcript(text).text == text


def test_an_ordinary_stuttered_pair_still_collapses() -> None:
    assert filter_transcript("I want I want tea").text == "I want tea"
    assert filter_transcript("well-known fact well-known fact").text == "well-known fact"
    assert filter_transcript("thank you " * 6).text == "thank you"
