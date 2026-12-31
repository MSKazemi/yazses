"""Regressions from the audit of packages a to h."""
import pytest

from yazses.checkdigit.guard import check
from yazses.echo.span import build_span_index, resolve_playback_target
from yazses.fieldaware.profile import apply_profile, profile_for_role


@pytest.mark.parametrize(
    ("said", "typed"),
    [
        ("3.5", "3.5"),
        ("-5", "-5"),
        ("3,5.", "3,5"),
        ("1,000", "1000"),
        ("1.000.000", "1000000"),
        ("42.", "42"),
        ("COVID-19", "19"),
        (".5", ".5"),
        ("-.5", "-.5"),
        ("1,00,000", "100000"),
        ("1,234.56", "1234.56"),
        ("1.234,56", "1234,56"),
        ("0,125", "0,125"),
    ],
)
def test_number_field_keeps_sign_and_decimal_mark(said, typed):
    assert apply_profile(said, profile_for_role("spin button")) == typed


@pytest.mark.parametrize(
    ("phrase", "window"),
    [
        ("play 'elastic'", (0.0, 0.5)),
        ("play the word thatched", (0.5, 1.0)),
        ("play the word 'thatched'", (0.5, 1.0)),
        ("play that word", (1.0, 1.5)),
        ("play the last word", (1.0, 1.5)),
        ("what's the last word, isn't it", (1.0, 1.5)),
    ],
)
def test_echo_matches_position_words_whole(phrase, window):
    spans = build_span_index([("elastic", 0.0, 0.5), ("thatched", 0.5, 1.0), ("roof", 1.0, 1.5)])
    assert resolve_playback_target(phrase, spans) == window


def test_checkdigit_ignores_ipv4_addresses():
    assert not check("192.168.100.200.").failed
    assert check("4539 1488 0343 6468").failed
