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


def _spoken(digits, separator=" "):
    return separator.join(digits)


@pytest.mark.parametrize(
    "card",
    [
        "4111111111111111",   # Visa
        "5555555555554444",   # Mastercard
        "2223003122003222",   # Mastercard, 2-series
        "378282246310005",    # American Express
        "6011111111111117",   # Discover
        "30569309025904",     # Diners Club
        "3530111333300000",   # JCB
    ],
)
@pytest.mark.parametrize("separator", [" ", ", "])
def test_card_dictated_digit_by_digit_is_masked(card, separator):
    # Followed by a CVV and an expiry, so the whole run does not pass Luhn.
    result = redact(f"card {_spoken(card, separator)}{separator}737 12 26")
    assert result.text == f"card [CARD]{separator}737 12 26"
    assert result.redactions == ["CARD"]


@pytest.mark.parametrize(
    "text, expected",
    [
        ("4111.1111.1111.1111", "[CARD]"),
        ("4111, 1111, 1111, 1111, 123", "[CARD], 123"),
        ("5555,5555,5555,4444.", "[CARD]."),
        ("3782.822463.10005 ok", "[CARD] ok"),
    ],
)
def test_card_separated_by_dots_or_commas_is_masked(text, expected):
    assert redact(text).text == expected


@pytest.mark.parametrize(
    "text",
    [
        "1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12",
        "2024, 2025, 2026, 2027",
        "1000.2000.3000.4000",
        # Luhn-valid, but no issuer uses the prefix.
        "1234, 5678, 9012, 3452",
        # A card's digits, but not grouped like one.
        "41, 11, 11, 11, 11, 11, 11, 11",
        # Decimal readings whose digits happen to make an issued number.
        "4.1, 1.1, 1.1, 1.1, 1.1, 1.1, 1.1, 1.1",
        "4.1 1.1 1.1 1.1 1.1 1.1 1.1 1.1",
    ],
)
def test_ordinary_number_lists_are_not_cards(text):
    assert "[CARD]" not in redact(text).text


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
