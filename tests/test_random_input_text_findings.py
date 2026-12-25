"""Regression inputs from a random-input hunt over the pure text path."""

from __future__ import annotations

import pytest

from yazses.brailleout.ueb import to_braille
from yazses.commands.edit_ops import delete_last_sentence, delete_last_words
from yazses.postprocess.voice_punctuation import apply_voice_punctuation
from yazses.reflow.outline import reflow
from yazses.selfrepair.repair import apply_self_repair
from yazses.voicetimer.parse import parse_duration


@pytest.mark.parametrize(
    "text,kept",
    [
        ('He said "go." Then left', 'He said "go."'),
        ("(see below.) Next one", "(see below.)"),
        ("\u4f60\u597d\u3002\u518d\u89c1\u3002", "\u4f60\u597d\u3002"),
        ("\u4eca\u5929\u5f88\u597d\uff01\u660e\u5929\u5462\uff1f", "\u4eca\u5929\u5f88\u597d\uff01"),
        ("\u092f\u0939 \u0920\u0940\u0915 \u0939\u0948\u0964 \u0935\u0939 \u0928\u0939\u0940\u0902", "\u092f\u0939 \u0920\u0940\u0915 \u0939\u0948\u0964"),
        ("\u0633\u0644\u0627\u0645\u06d4 \u062e\u0648\u0628\u06cc", "\u0633\u0644\u0627\u0645\u06d4"),
        ("First line\nSecond line", "First line"),
    ],
)
def test_delete_last_sentence_keeps_the_earlier_ones(text: str, kept: str) -> None:
    assert delete_last_sentence(text).text == kept


@pytest.mark.parametrize("text", ['He said "go."', "\u4f60\u597d\u3002", "Only one.\n"])
def test_a_single_sentence_is_still_cleared(text: str) -> None:
    assert delete_last_sentence(text).text == ""


@pytest.mark.parametrize(
    "text",
    ["No, I mean it.", "no I mean it", "No, make that two."],
)
def test_an_opening_no_is_not_retracted(text: str) -> None:
    assert apply_self_repair(text) == text


def test_a_retracted_no_mid_sentence_still_works() -> None:
    assert apply_self_repair("I said no make that yes") == "I said yes"


def test_reflow_keeps_dots_inside_numbers_and_addresses() -> None:
    assert reflow("Version 3.5 is out. See example.com today.") == (
        "- Version 3.5 is out\n- See example.com today"
    )


@pytest.mark.parametrize("text", ["x\u00b2", "\u06f5 files", "\U0001d7d8"])
def test_braille_passes_non_ascii_digits_through(text: str) -> None:
    assert to_braille(text)


@pytest.mark.parametrize(
    "text,n,kept",
    [
        ("\u4eca\u5929\u5f88\u597d", 1, "\u4eca\u5929\u5f88"),
        ("\u4eca\u5929\u5f88\u597d\u3002", 2, "\u4eca\u5929"),
        # A Latin word or number inside a Chinese run is one word.
        ("\u6211\u7528Python", 1, "\u6211\u7528"),
        ("\u4ef7\u683c3.5", 1, "\u4ef7\u683c"),
        # Decomposed kana and half-width voicing marks stay with their letter.
        ("\u3042\u304b\u3099", 1, "\u3042"),
        ("\uff71\uff76\uff9e", 1, "\uff71"),
        # Thai: a tone mark, a leading vowel and a following vowel go with the consonant.
        ("\u0e14\u0e35\u0e21\u0e32\u0e01\u0e19\u0e49", 1, "\u0e14\u0e35\u0e21\u0e32\u0e01"),
        ("\u0e21\u0e32\u0e40\u0e1b", 1, "\u0e21\u0e32"),
        ("\u0e14\u0e35\u0e21\u0e32", 1, "\u0e14\u0e35"),
        # Khmer stacked consonant.
        ("\u1781\u17d2\u1798\u17c2\u179a\u1780\u17d2\u1780", 1, "\u1781\u17d2\u1798\u17c2\u179a"),
        # Emoji sequences and flags are never cut in half.
        ("\u597d\U0001F468\u200d\U0001F469", 1, "\u597d"),
        ("\u597d\U0001F44D\U0001F3FD", 1, "\u597d"),
        ("\u597d\U0001F1EB\U0001F1F7\U0001F1EE\U0001F1F9", 1, "\u597d\U0001F1EB\U0001F1F7"),
        ("hello \u4e16\u754c", 3, ""),
        ("\u4e16\u754c", 99, ""),
    ],
)
def test_delete_last_word_in_unspaced_scripts(text: str, n: int, kept: str) -> None:
    assert delete_last_words(text, n).text == kept


def test_voice_punctuation_after_long_runs_of_spaces() -> None:
    assert apply_voice_punctuation("a" + " " * 100_000 + "b") == "a b"
    assert apply_voice_punctuation("a    comma new line new line b") == "a,\n\nb"


@pytest.mark.parametrize("unit", ["quarters of an hour", "quarter hours"])
def test_timer_refuses_and_three_quarters_instead_of_reading_part(unit: str) -> None:
    assert parse_duration(f"one and three {unit}") is None
