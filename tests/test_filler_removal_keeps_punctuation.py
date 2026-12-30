"""Removing a filler must not change punctuation elsewhere."""
from __future__ import annotations

import pytest

from yazses.stt.filters.disfluency import filter_transcript


@pytest.mark.parametrize(
    ("spoken", "typed"),
    [
        ("um add a :hover rule", "add a :hover rule"),
        ("uh type :wq to quit", "type :wq to quit"),
        ("uh the smiley :) is fine", "the smiley :) is fine"),
        ("um .env is missing", ".env is missing"),
        ("um um .env is missing", ".env is missing"),
        ("open um .env now", "open .env now"),
        ("um , .env is missing", ".env is missing"),
        ("Uh... .env is missing", ".env is missing"),
        # The seam a removed filler leaves is still repaired.
        ("the word um , then more", "the word, then more"),
        ("Uh... so I think", "so I think"),
    ],
)
def test_filler_removal_leaves_other_punctuation_alone(spoken, typed):
    assert filter_transcript(spoken).text == typed
