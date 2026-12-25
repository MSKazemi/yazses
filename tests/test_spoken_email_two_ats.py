"""An address dictated after "at" must still be written, so redaction can mask it."""

from __future__ import annotations

import pytest

from yazses.itn.normalize import normalize_entities
from yazses.redaction.scrub import redact

ADDRESSES = [
    ("Email me at john dot doe at example dot com", "Email me at john.doe@example.com"),
    ("email me at john dot doe at example dot com.", "email me at john.doe@example.com."),
    ("reach us at jane dot roe at example dot org today", "reach us at jane.roe@example.org today"),
    ("send it to me at jane dot doe at example dot com", "send it to me at jane.doe@example.com"),
    ("contact at john dot doe at example dot com", "contact at john.doe@example.com"),
    ("mail me at john dot me at example dot com", "mail me at john.me@example.com"),
    ("john underscore doe at example dot com", "john_doe@example.com"),
    ("jane dash roe at example dot com", "jane-roe@example.com"),
    ("jane hyphen roe at example dot com", "jane-roe@example.com"),
    (
        "email me at j dot roe at example dot com or jane at example dot org",
        "email me at j.roe@example.com or jane@example.org",
    ),
]

PROSE = [
    "meet me at noon",
    "email me at noon",
    "email me at the office at noon",
    "reach me at the desk at the dot com office",
    "look at the dot com boom",
    "email me at the dot matrix printer at the back",
    "contact us at the front desk at once",
    "send me at least two at most three",
    "I was at home at the time",
    "she is good at tennis dot and at chess",
    "look at chapter two dot five at your leisure",
    "email at your earliest convenience dot com is not needed at all",
    "the mail at gate dot nine at the airport",
    "point at the dot at the end",
    "he threw a dash at the finish line",
    "underscore the point at the meeting",
    "the email at the dot matrix at example dot net was old",
]


@pytest.mark.parametrize("spoken,written", ADDRESSES)
def test_address_is_written(spoken: str, written: str) -> None:
    assert normalize_entities(spoken) == written


@pytest.mark.parametrize("spoken,written", ADDRESSES)
def test_no_part_of_the_address_survives_redaction(spoken: str, written: str) -> None:
    masked = redact(normalize_entities(spoken)).text
    assert "@" not in masked and "example" not in masked and "[EMAIL]" in masked


@pytest.mark.parametrize("text", PROSE[:-1])
def test_prose_is_untouched(text: str) -> None:
    assert normalize_entities(text) == text


def test_second_reading_does_not_start_at_an_article() -> None:
    assert normalize_entities(PROSE[-1]) == PROSE[-1]


@pytest.mark.parametrize(
    "number",
    ["(555) 123-4567", "(555)123-4567", "555.123.4567", "+1 (555) 123-4567", "1.555.123.4567"],
)
def test_bracketed_and_dotted_phone_numbers_are_masked(number: str) -> None:
    assert redact(f"call me at {number}.").text == "call me at [PHONE]."


@pytest.mark.parametrize(
    "text",
    [
        "build 100.200.30000 shipped",
        "see section (3) 123-4567 of the list",
        "the total is 555.123 dollars",
        "ratio 1.555.123 to 4",
        "chapter (100) covers 200 pages",
        "build 2026.123.4567.1",
    ],
)
def test_other_numbers_are_not_phones(text: str) -> None:
    assert redact(text).text == text


@pytest.mark.timeout(20)
def test_a_long_transcript_with_many_addresses_stays_fast() -> None:
    text = "a at b dot com " * 5000
    assert normalize_entities(text) == "a@b.com " * 5000
