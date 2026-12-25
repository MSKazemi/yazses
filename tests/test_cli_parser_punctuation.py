"""CLI-only spoken parsers accept punctuation as Whisper writes it."""
from __future__ import annotations

import pytest

from yazses.casetransform.transform import split_style_command, transform_case
from yazses.chords.parse import parse_chord, render_chord
from yazses.findreplace.parse import parse_replace_command
from yazses.shellpipe.build import parse_stages, render_pipeline
from yazses.srscap.cards import detect_fact
from yazses.tablecsv.entry import rows_to_delimited


@pytest.mark.parametrize(
    "said",
    [
        "Remember that, Paris is the capital.",
        "Remember, that Paris is the capital.",
        "Remember, Paris is the capital!",
        "Note that: Paris is the capital.",
    ],
)
def test_fact_cue(said):
    fact = detect_fact(said)
    assert (fact.subject, fact.value) == ("Paris", "the capital")


def test_recollection_is_not_a_fact_cue():
    assert detect_fact("As far as I remember, Paris is nice.") is None


@pytest.mark.parametrize(
    "said, combo",
    [
        ("Press control C.", "ctrl+c"),
        ("Press control, shift, P.", "ctrl+shift+p"),
        ("Control-C.", "ctrl+c"),
        ("Press Ctrl+C.", "ctrl+c"),
        ("Press page-up.", "Page_Up"),
    ],
)
def test_chord(said, combo):
    assert [render_chord(c) for c in parse_chord(said)] == [combo]


def test_chord_repeat_and_prose():
    assert len(parse_chord("Press escape, twice.")) == 2
    assert parse_chord("Hit the road.") is None
    assert parse_chord("Press control.") is None


def test_pipeline():
    assert render_pipeline(parse_stages("List files, then sort.")) == "ls | sort"
    assert render_pipeline(parse_stages("Grep for error.")) == "grep error"
    assert render_pipeline(parse_stages("grep .")) == "grep ."


def test_replace():
    op = parse_replace_command("Replace, cat, with dog.")
    assert (op.find, op.replace) == ("cat", "dog")
    assert parse_replace_command("Replace cat with dog, case sensitive.").case_sensitive
    assert parse_replace_command("replace x with 'end.'").replace == "end."


def test_rows():
    assert rows_to_delimited("Row. Ada, London. Next row. Bob, Paris.") == [
        "Ada,London",
        "Bob,Paris",
    ]
    assert rows_to_delimited("Rows of seats") == ["Rows of seats"]


def test_case_directive():
    style, payload = split_style_command("Hello world in snake case.")
    assert transform_case(payload, style) == "hello_world"
    assert split_style_command("Make this all caps. Hello.") == ("upper", "Hello.")
    assert split_style_command("make this snake case .env file")[1] == ".env file"
