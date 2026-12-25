""""look at example dot com" is a sentence; "info at example dot com" is an address."""

from __future__ import annotations

import pytest

from yazses.itn.normalize import normalize_entities
from yazses.redaction.scrub import redact

PROSE = [
    "look at example dot com",
    "Look at example dot com for details",
    "please take a look at example dot com",
    "she looks at example dot com every day",
    "I looked at example dot org yesterday",
    "we are looking at example dot com",
    "stop staring at example dot com",
    "he glanced at example dot net",
    "the link points at example dot com",
    "the record is pointing at example dot com",
    "the campaign is aimed at example dot com",
    "you will arrive at example dot com",
    "the docs are at example dot com",
    "the download is at example dot com",
    "the old page was at example dot org",
    "it's at example dot com",
    "they\u2019re at example dot com",
    "it is available at example dot com",
    "the project is hosted at example dot com",
    "the form is located at example dot com",
    "the price is listed at example dot com",
    "look at example dot com and point at example dot org",
]

ADDRESSES = [
    ("john at example dot com", "john@example.com"),
    ("email info at example dot com", "email info@example.com"),
    ("write to sales at example dot com today", "write to sales@example.com today"),
    ("email me at example dot com", "email me@example.com"),
    ("go at example dot com", "go@example.com"),
    ("email look at example dot com", "email look@example.com"),
    ("e-mail hosted at example dot com", "e-mail hosted@example.com"),
    ("my address is look at example dot com", "my address is look@example.com"),
    ("john dot look at example dot com", "john.look@example.com"),
    ("john.look at example dot com", "john.look@example.com"),
    ("j-is at example dot com", "j-is@example.com"),
    ("jane underscore is at example dot com", "jane_is@example.com"),
    ("chris at example dot com", "chris@example.com"),
    (
        "look at example dot com or write to jane at example dot org",
        "look at example dot com or write to jane@example.org",
    ),
    (
        "email me at john dot doe at example dot com",
        "email me at john.doe@example.com",
    ),
]


@pytest.mark.parametrize("said", PROSE)
def test_prose_is_left_as_spoken(said):
    assert normalize_entities(said) == said


@pytest.mark.parametrize(("said", "written"), ADDRESSES)
def test_address_is_written_and_masked(said, written):
    assert normalize_entities(said) == written
    assert "@example" not in redact(written).text
