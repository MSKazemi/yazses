"""Spoken "change X to Y" treats both sides literally."""
from __future__ import annotations

import pytest

from yazses.commands.edit_ops import replace_words


@pytest.mark.parametrize(
    ("text", "old", "new", "expected"),
    [
        ("the path is here", "path", r"C:\Users", r"the C:\Users is here"),
        ("split on x", "x", r"\n", r"split on \n"),
        ("I like C++ a lot", "C++", "Rust", "I like Rust a lot"),
        ("edit main.py now", ".py", ".rs", "edit main.rs now"),
    ],
)
def test_spoken_replace_is_literal(text, old, new, expected):
    result = replace_words(text, old, new)
    assert result.changed
    assert result.text == expected
