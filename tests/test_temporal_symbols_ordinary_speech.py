"""Temporal and symbol transforms leave possessives, titles and key names as spoken."""
from __future__ import annotations

from datetime import datetime

import pytest

from yazses.symbols.lookup import apply_symbols
from yazses.temporal.resolve import resolve_temporal

NOW = datetime(2026, 7, 1, 9, 0, 0)


@pytest.mark.parametrize(
    "said",
    [
        "read today's agenda",
        "read today\u2019s agenda",
        "Tomorrow's forecast",
        "yesterday's build",
        "next Friday's demo",
        "this Monday's standup",
        "back in 3 days' time",
        "it was in USA Today",
        "we watched the Today show",
    ],
)
def test_temporal_leaves_possessives_and_titles(said):
    assert resolve_temporal(said, NOW) == said


@pytest.mark.parametrize(
    "said, typed",
    [
        ("Today we ship", "Wed Jul 1 2026 we ship"),
        ("Done. Tomorrow we ship", "Done. Thu Jul 2 2026 we ship"),
        ("due 'tomorrow'", "due 'Thu Jul 2 2026'"),
        ("DUE TODAY", "DUE Wed Jul 1 2026"),
    ],
)
def test_temporal_still_resolves(said, typed):
    assert resolve_temporal(said, NOW) == typed


@pytest.mark.parametrize(
    "said",
    [
        "press the right arrow key",
        "use the up arrow and down arrow keys",
        "the left arrow, right arrow keys",
        "click the thumbs up button",
        "the bullet's path",
    ],
)
def test_symbols_leave_names_used_as_nouns(said):
    assert apply_symbols(said) == said


def test_symbols_still_insert():
    assert apply_symbols("a right arrow b") == "a \u2192 b"
    assert apply_symbols("right arrow keep going") == "\u2192 keep going"
