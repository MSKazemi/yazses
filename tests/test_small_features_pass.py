"""Dictation-path defects in the small opt-in text transforms."""
from datetime import datetime

import pytest

from yazses.autopair.balance import balance_delimiters
from yazses.redaction.scrub import redact
from yazses.sembr.breaks import semantic_breaks
from yazses.temporal.resolve import resolve_temporal


@pytest.mark.parametrize("text", ["Point one\n\nPoint two.", "milk\neggs", "\n", "done\n\n"])
def test_sembr_keeps_spoken_line_breaks(text):
    assert semantic_breaks(text) == text


@pytest.mark.parametrize(
    "text", ["in 3000000 days", "in 1000000000 days", "in 600000 weeks"]
)
def test_temporal_out_of_calendar_offset_is_left_as_said(text):
    assert resolve_temporal(text, datetime(2026, 12, 25)) == text


@pytest.mark.parametrize(
    "text, expected",
    [
        ("4111 1111 1111 1111 please", "[CARD] please"),
        ("4111 1111 1111 1111 12 26", "[CARD] 12 26"),
        ("4111 1111 1111 1111 123", "[CARD] 123"),
        ("4111111111111111 2027", "[CARD] 2027"),
        ("order 12 4111 1111 1111 1111", "order 12 [CARD]"),
    ],
)
def test_card_is_masked_beside_other_digits(text, expected):
    assert redact(text).text == expected


@pytest.mark.parametrize("zero", ["\u06f0", "\u0660"])   # Persian, Arabic-Indic
def test_card_in_non_ascii_digits_is_masked(zero):
    card = "4111 1111 1111 1111".translate({48 + n: ord(zero) + n for n in range(10)})
    assert redact(card).text == "[CARD]"


@pytest.mark.parametrize(
    "text", ["the '90s were fun", "get 'em", "I left 'cause it rained", "'tis the season"]
)
def test_autopair_adds_no_quote_after_an_elision(text):
    assert balance_delimiters(text) == text


def test_autopair_still_closes_a_real_quote():
    assert balance_delimiters("he said 'emergency") == "he said 'emergency'"
