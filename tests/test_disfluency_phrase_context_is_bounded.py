"""The filler pass looks at one word on each side of a match, not at the whole text.

``_remove_fillers`` once handed ``text[:start]`` and ``text[end:]`` to the phrase guard for
every match, so a long dictation cost time proportional to its length *per filler* and the
whole pass grew quadratically (31x for 16x the input, 150x at 512 copies). The helpers now
read only the neighbouring word. These tests pin them to the old slicing formulation, so the
speed-up cannot change which fillers are kept.
"""
from __future__ import annotations

import random
import re

import pytest

from yazses.stt.filters import disfluency as d


def _word_before_by_slicing(text: str, pos: int) -> str:
    words = text[:pos].split()
    return words[-1] if words else ""


def _word_after_by_slicing(text: str, pos: int) -> str:
    m = re.match(r"\s+(\w+)", text[pos:])
    return m.group(1) if m else ""


_FRAGMENTS = ["you know", "okay so", "um", "uh", "do", "it", "is", "far", "him", "the", ",",
              "...", "ER", "I'm", "it\u2019s", "x-y", "  ", "\t", "\n", "a", "so"]


def _texts(seed: int, count: int) -> list[str]:
    rng = random.Random(seed)
    out = []
    for _ in range(count):
        parts = [rng.choice(_FRAGMENTS) for _ in range(rng.randint(0, 9))]
        sep = rng.choice([" ", "  ", " \n", ""])
        out.append(sep.join(parts))
    return out


@pytest.mark.parametrize("text", ["", " ", "word", " word ", "a b c", "a\tb\nc", "x,  y ... z"])
def test_neighbour_words_match_the_slicing_formulation_on_fixed_cases(text):
    for pos in range(len(text) + 1):
        assert d._word_before(text, pos) == _word_before_by_slicing(text, pos)
        assert d._word_after(text, pos) == _word_after_by_slicing(text, pos)


def test_neighbour_words_match_the_slicing_formulation_on_random_text():
    checked = 0
    for text in _texts(seed=20261230, count=400):
        for pos in range(len(text) + 1):
            assert d._word_before(text, pos) == _word_before_by_slicing(text, pos), (text, pos)
            assert d._word_after(text, pos) == _word_after_by_slicing(text, pos), (text, pos)
            checked += 1
    assert checked > 5000  # the loop ran over real positions, not an empty corpus


@pytest.mark.parametrize(
    ("phrase", "previous", "following", "expected"),
    [
        ("you know", "do", "him", True),        # "do you know him": the word before governs it
        ("you know", "do", "", True),
        ("you know", "um,", "him", True),       # a word after it that takes an object binds it
        ("you know", "", "him", False),         # nothing before: a bare opener is a filler
        ("you know", "tests,", "are", False),   # a comma before ends the governing
        ("okay so", "is", "far", True),
        ("okay so", "", "", False),
        ("i mean", "what", "", True),
        ("you know", "\u2019", "", False),      # a bare typographic apostrophe is not a word
        ("you know", "don\u2019t", "", True),   # a typographic apostrophe reads as a plain one
    ],
)
def test_the_phrase_guard_decides_from_the_neighbouring_words_only(
    phrase, previous, following, expected
):
    assert d._phrase_is_in_use(phrase, previous, following) is expected


def test_a_filler_in_the_middle_of_a_long_text_is_decided_like_one_at_the_start():
    """The same sentence gives the same verdict however much text sits in front of it."""
    head = "um so I uh need to basically uh you know delete last line uh right okay so "
    sentence = "Do you know him"
    alone = d.filter_transcript(sentence).text
    buried = d.filter_transcript(head * 40 + sentence).text
    assert alone.endswith("know him")
    assert buried.endswith("know him")
