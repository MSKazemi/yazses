"""Default fillers that are load-bearing words must survive."""
from __future__ import annotations

import pytest

from yazses.stt.filters.disfluency import filter_transcript


@pytest.mark.parametrize(
    "spoken",
    [
        "Do you know him",
        "Do you know what time it is?",
        "Let me show you what i mean",
        "Is it okay so far?",
        "We went to the clinic and AH 64 flew over",
        "AH 64 helicopter",
        "ER visits rose last year.",
        "Before you know it, we're done.",
        "Unless you know the password, stop.",
        "I think you know him.",
        "I saw Bob, you know him.",
        "Is that okay so far?",
        "Sounds okay so I will go.",
        "I gave the okay so the crew could start.",
        "We need your okay so we can order parts.",
    ],
)
def test_phrase_in_use_is_kept(spoken):
    assert filter_transcript(spoken).text == spoken


@pytest.mark.parametrize(
    ("language", "spoken"),
    [
        ("de", "Er kommt um acht Uhr"),
        ("de", "Er ist hier"),
        ("pt", "um carro novo"),
        ("da", "Er det godt"),
    ],
)
def test_filler_that_is_a_word_in_the_language_is_kept(language, spoken):
    assert filter_transcript(spoken, language=language).text == spoken


@pytest.mark.parametrize(
    ("spoken", "typed"),
    [
        ("the meeting, you know, is at noon", "the meeting is at noon"),
        ("Do, you know, the dishes", "Do the dishes"),
        ("Um, ER visits rose", "ER visits rose"),
        ("It was, you know, the best", "It was the best"),
        ("so, you know, we left", "so we left"),
    ],
)
def test_real_fillers_are_still_removed(spoken, typed):
    assert filter_transcript(spoken).text == typed
