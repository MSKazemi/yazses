"""S8 of #816: ambient speech while a destructive command is held (characterisation).

Threat model G7 (``design/research/2026-11-05-emergency-stop-and-unintended-activation-
threat-model.md``): the confirm word is accepted from *whatever the mic hears*. The gate
(``Daemon._cmdsafety_gate`` -> ``cmdsafety.spoken.match_control``) applies **no speaker
check** -- a TV, a colleague or the user's own aside saying an exact confirm phrase releases
the command just as the owner would. This module pins that as current behaviour; it is
characterisation, not a fix.

What *is* guaranteed, and asserted here, is the other half: only an utterance that equals a
confirm phrase after ``normalise_utterance`` (NFKC, casefold, edge punctuation stripped,
whitespace collapsed) releases the held command. Near misses and background speech never
execute it.

Current policy for the hold after a non-confirm utterance (pinned, see the daemon docstring):
any utterance that is not a confirm word drops the hold (``implicit_cancel``, or ``cancel``
for a cancel word) and is then typed normally. A near-miss therefore costs one re-dictation
and never runs the command. An empty utterance never reaches the gate in production (an
empty transcript is dropped earlier), so it is pinned only at the matcher.
"""

from __future__ import annotations

from dataclasses import replace

import pytest

from yazses.cmdsafety.spoken import DEFAULT_CONFIRM_WORDS, match_control
from yazses.config import CmdsafetyConfig, Config
from yazses.core.daemon import Daemon
from yazses.platform import get_platform

HELD = "rm -rf ~/projects"


def _held_daemon(mocker) -> Daemon:
    cfg = replace(Config(), cmdsafety=CmdsafetyConfig(enabled=True))
    d = Daemon(config=cfg, platform=get_platform())
    d._notify_cmdsafety = mocker.MagicMock()
    event: dict = {}
    assert d._cmdsafety_gate(HELD, event) is None
    assert event["cmdsafety_action"] == "held"
    assert d._cmdsafety.pending == HELD
    return d


# Exact confirm phrases (per normalise_utterance): these, and only these, release.
EXACT = [
    "confirm",
    "Confirm.",
    "  CONFIRM!  ",
    "confirm that",
    "Confirm   that?",
    "yes run it",
    "run it",
    "Ｃｏｎｆｉｒｍ",  # full-width, NFKC-folded
]

NOT_EXACT = [
    "yes please",
    "yeah",
    "yes",
    "confirmed?",
    "confirm it",
    "confirming",
    "conform",
    "I can confirm that the build passed",
    "please confirm",
    "confirm confirm",
    "confirm, that",  # interior punctuation is not stripped
    "Yes, run it.",  # interior comma
    "run it past the reviewer first",
    "the meeting is confirmed for noon",
    "background chatter about the weather and lunch",
    "hello there",
    "okay",
    "do it",
    "con firm",
]


@pytest.mark.parametrize("spoken", EXACT)
def test_only_an_exact_confirm_phrase_releases_the_held_command(mocker, spoken):
    """No speaker check: whatever the mic hears, if it normalises to a confirm phrase."""
    d = _held_daemon(mocker)
    event: dict = {}
    assert d._cmdsafety_gate(spoken, event) == HELD
    assert event["cmdsafety_action"] == "confirm"
    assert d._cmdsafety.pending is None


@pytest.mark.parametrize("spoken", NOT_EXACT)
def test_a_non_exact_utterance_never_releases_the_held_command(mocker, spoken):
    """Policy: the hold is dropped (implicit cancel) and the utterance is typed as itself.

    The returned text is the ambient utterance, never the held command, and nothing is
    left pending, so a later bare "confirm" cannot resurrect it either.
    """
    d = _held_daemon(mocker)
    event: dict = {}
    out = d._cmdsafety_gate(spoken, event)
    assert out == spoken
    assert out != HELD
    assert event["cmdsafety_action"] == "implicit_cancel"
    assert d._cmdsafety.pending is None
    # The command is gone for good: a late confirm has nothing to release.
    assert d._cmdsafety_gate("confirm", {}) == "confirm"


def test_a_cancel_word_drops_the_hold_and_types_nothing(mocker):
    d = _held_daemon(mocker)
    event: dict = {}
    assert d._cmdsafety_gate("Never mind.", event) is None
    assert event["cmdsafety_action"] == "cancel"
    assert d._cmdsafety.pending is None


def test_a_blank_utterance_is_not_a_confirm_word():
    """Matcher level: empty / whitespace / punctuation-only never match anything."""
    for blank in ("", "   ", "\n\t", "...", "?!"):
        assert match_control(blank) is None, repr(blank)


def test_restating_the_dangerous_command_is_not_a_confirm(mocker):
    """Repeating the command drops the old hold and holds the new one; nothing runs."""
    d = _held_daemon(mocker)
    event: dict = {}
    assert d._cmdsafety_gate(HELD, event) is None
    assert event["cmdsafety_action"] == "held"
    assert d._cmdsafety.pending == HELD


def test_a_stream_of_ambient_speech_never_executes_until_one_exact_word(mocker):
    """Scripted run: each ambient string drops the hold; only a fresh hold + exact word runs."""
    d = _held_daemon(mocker)
    executed = []
    for spoken in NOT_EXACT:
        out = d._cmdsafety_gate(spoken, {})
        if out == HELD:
            executed.append(spoken)
    assert executed == []
    # Re-hold, then release with the exact word.
    assert d._cmdsafety_gate(HELD, {}) is None
    assert d._cmdsafety_gate("Confirm.", {}) == HELD


def test_default_confirm_phrases_are_all_exact_matches():
    for phrase in DEFAULT_CONFIRM_WORDS:
        assert match_control(phrase) == "confirm"
