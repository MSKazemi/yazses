"""Regression inputs from a random-input hunt over the pure text path."""

from __future__ import annotations

import pytest

from yazses.brailleout.ueb import to_braille
from yazses.commands.edit_ops import delete_last_sentence
from yazses.reflow.outline import reflow
from yazses.selfrepair.repair import apply_self_repair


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
