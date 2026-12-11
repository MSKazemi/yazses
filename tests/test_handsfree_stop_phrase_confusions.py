"""S3 of issue #816: the voice stop's miss mode, pinned without audio.

This characterises gap G1 of the emergency-stop threat model
(``design/research/2026-11-05-emergency-stop-and-unintended-activation-threat-model.md``,
section 9, check S3): the voice stop fires only when Whisper decodes the utterance as the
configured phrase, and a mis-transcription ("paws hands free") is not a stop. A miss means the
user's stop is **typed as text** instead of pausing anything. It is a characterisation of the
current behaviour, not a fix: no recogniser accuracy is measured here, and the miss rate in
the real world stays unknown.

Two lists are kept apart on purpose.

* ``NORMALISED_AS_MATCH`` -- spellings the module deliberately folds into the phrase (case,
  edge and interior punctuation, hyphen, compound spacing). These are *not* confusions; they
  are only here to show where the boundary sits, so a confusion is never mistaken for one.
* ``MISTRANSCRIPTIONS`` -- plausible recogniser errors (homophones, near-sounds, dropped or
  extra words). Each must NOT match, at the pure matcher and at the daemon glue.

The synthetic text transcripts are hand-written; no audio, camera or socket. Cases already in
``test_handsfree_stopword.py`` (dictated sentences that merely contain the words) are not
repeated: these are failures of *recognition*, not of dictation.
"""
from __future__ import annotations

import pytest

from tests.handsfree_helpers import make_daemon, try_stop
from yazses.handsfree.safety import SafetyState
from yazses.handsfree.stopword import DEFAULT_STOP_PHRASE, matches

PHRASE = DEFAULT_STOP_PHRASE

#: Folded into the phrase by ``normalise``/``_key``: the stop works. Not confusions.
NORMALISED_AS_MATCH = [
    "Pause hands free",
    "PAUSE HANDS FREE.",
    "pause hands-free",
    "pause handsfree",
    "Pause, hands, free!",
    "pause  hands   free",
    "\"Pause hands free\"",
    "pause hands_free",
]

#: Plausible mis-transcriptions. None is the phrase; each is therefore typed.
MISTRANSCRIPTIONS = [
    # first word: homophones and near-sounds of "pause"
    "paws hands free",
    "pours hands free",
    "cause hands free",
    "pause's hands free",
    "paused hands free",
    "pauses hands free",
    "pos hands free",
    "applause hands free",
    # middle word: singular, near-sounds, split
    "pause hand free",
    "pause hans free",
    "pause hands-fee",
    "pause ands free",
    "pause man's free",
    "pause hens free",
    # last word: near-sounds
    "pause hands three",
    "pause hands tree",
    "pause hands fee",
    "pause hands freed",
    "pause hands freer",
    # a conjunction heard for a word, or a word merged away
    "pause and free",
    "pause hands and free",
    "pause hands a free",
    # dropped or extra words
    "pause free",
    "pause pause hands free",
    "pause hands free free",
    "uh pause hands free",
    "the pause hands free",
    "pause hands free uh",
    # numerals and spelling variants
    "pause hands 3",
    "pause hands for free",
    "pause hands-free-ish",
    # whole-phrase sound-alikes
    "paws and free",
    "pause handsome free",
    "pause handsets free",
    "pause hands freeze",
]


#: OPEN DECISION (#816 S3): these re-splits of the phrase's letters match today. ``_key`` drops
#: every interior non-alphanumeric and every space, so the comparison is on the letters only;
#: the tolerance is wider than the module docstring's "spacing or hyphenating a compound".
#: A match here PAUSES hands-free input, which is the safe direction for a stop phrase.
#: Tightening the matcher would remove these matches but raises the G1 miss rate (more
#: genuine stops fall through to be typed). Whether to tighten is a maintainer decision,
#: pending. They are pinned as strict xfails (src/ is deliberately untouched here); if the
#: matcher is tightened the xfail turns into an error and the case moves to
#: ``MISTRANSCRIPTIONS``.
#: Letter-comparison matches, pinned as intended. The matcher compares only the letters and
#: digits of the utterance and the phrase (``stopword._key``), so any re-spacing of the phrase's
#: letters is the phrase. That includes splits a careful listener would not call the phrase:
LETTER_RESPLITS = ("pause hand's free", "pause hand sfree", "pa use hands free")
#: ...and it is what lets a phrase the user wrote as a compound match when the recogniser
#: splits it, the case the how-to promises ("the way the recogniser spaces or hyphenates a word
#: do not matter"). A stricter whole-word rule was tried for #816 and rejected because it made
#: these miss: for a stop phrase, a miss is the costly direction, and a wrong match only pauses.
COMPOUND_PHRASE_SPLITS = [
    ("pause handsfree", "pause hands free"),
    ("pause handsfree", "Pause hands-free."),
    ("stop headpointer", "stop head pointer"),
    ("stop headpointer", "Stop head-pointer."),
]


def test_the_two_lists_do_not_overlap_and_the_boundary_is_where_normalise_puts_it():
    assert not set(NORMALISED_AS_MATCH) & set(MISTRANSCRIPTIONS)
    assert not set(LETTER_RESPLITS) & set(MISTRANSCRIPTIONS)
    for heard in NORMALISED_AS_MATCH:
        assert matches(heard, PHRASE), f"documented normalisation no longer matches: {heard!r}"


@pytest.mark.parametrize("heard", MISTRANSCRIPTIONS)
def test_a_mistranscribed_stop_phrase_is_not_a_stop_at_the_matcher(heard):
    assert not matches(heard, PHRASE), heard


@pytest.mark.parametrize("heard", MISTRANSCRIPTIONS)
def test_a_mistranscribed_stop_phrase_is_typed_not_consumed_and_pauses_nothing(mocker, heard):
    # This is also the characterisation of G1 itself: a miss is silent (no notification, no
    # earcon), so the user gets no signal the stop failed. The only evidence is that the words
    # appear in their text field and the pointer keeps moving.
    d, gate, notify = make_daemon(mocker)
    event: dict = {}
    assert try_stop(d, heard, event) is False, f"{heard!r} must fall through to be typed"
    assert gate.status().state is SafetyState.ACTIVE
    assert gate.gate("headpointer").allowed is True
    assert gate.gate("facegesture").allowed is True
    assert event == {}, "a miss must not annotate the burst as a stop"
    notify.assert_not_called()
    d._earcon.play.assert_not_called()


@pytest.mark.parametrize("heard", LETTER_RESPLITS)
def test_a_resplit_of_the_phrases_letters_is_the_phrase(heard):
    """Pinned as intended: it pauses input, the safe direction for a stop phrase."""
    assert matches(heard, PHRASE), heard


@pytest.mark.parametrize(("phrase", "heard"), COMPOUND_PHRASE_SPLITS)
def test_a_compound_phrase_still_matches_when_the_recogniser_splits_it(phrase, heard):
    assert matches(heard, phrase), (phrase, heard)
