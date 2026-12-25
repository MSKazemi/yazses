"""A label or possessive after a long phrase must not fall back to a shorter one inside it."""
from __future__ import annotations

import pytest

from yazses.symbols.lookup import apply_symbols


@pytest.mark.parametrize(
    "text",
    ["press the thumbs up emoji button", "the bullet point's indent", "a bullet point button"],
)
def test_noun_use_leaves_the_whole_phrase(text):
    assert apply_symbols(text) == text


def test_shorter_phrase_still_matches_when_the_longer_one_does_not_end_on_a_word():
    assert apply_symbols("two bullet points") == "two • points"
    assert apply_symbols("thumbs up emoji") == "\U0001f44d"
