"""Voice punctuation leaves hyphenated compounds alone."""
from __future__ import annotations

import pytest

from yazses.postprocess.voice_punctuation import apply_voice_punctuation


@pytest.mark.parametrize(
    "text",
    [
        "we need a comma-separated list",
        "a newline-delimited file",
        "period-correct furniture",
        "a semi-colon-free style",
    ],
)
def test_voice_punctuation_leaves_hyphenated_compounds_alone(text):
    assert apply_voice_punctuation(text) == text
