"""The default repeated-phrase filter must not cut dictated number words."""
from __future__ import annotations

import pytest

from yazses.config import DisfluencyConfig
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


def test_an_ordinary_stuttered_pair_collapses_only_when_opted_in() -> None:
    opted_in = DisfluencyConfig(collapse_repetitions=True)
    for spoken, typed in (
        ("I want I want tea", "I want tea"),
        ("well-known fact well-known fact", "well-known fact"),
        ("thank you " * 6, "thank you"),
    ):
        assert filter_transcript(spoken, opted_in).text == typed
        assert filter_transcript(spoken).text == spoken.strip()
