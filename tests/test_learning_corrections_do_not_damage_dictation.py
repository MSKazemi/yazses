"""Learned corrections must not rewrite words the user never corrected."""

from __future__ import annotations

from yazses.coach.analytics import analyze as coach_analyze
from yazses.config import Config
from yazses.corrdict.mine import apply_corrections, pairs_from_texts
from yazses.learning.analysis import (
    Proposal,
    _augment_with_inferred_corrections,
    _could_be_a_filler,
    _tokens,
    apply_proposal,
)
from yazses.learning.capture import open_store
from yazses.learning.edit_watch import EditWatcher


def test_opposite_entries_do_not_chain():
    table = {"affect": "effect", "effect": "affect"}
    assert apply_corrections("affect and effect", table) == "effect and affect"


def test_contraction_and_existing_replacement_are_left_alone():
    assert apply_corrections("I can't, you can", {"can": "Ken"}) == "I can't, you Ken"
    assert apply_corrections("open VS Code and code", {"Code": "VS Code"}) == "open VS Code and code"


def test_punctuation_and_tiny_words_are_not_mined():
    assert pairs_from_texts("hello there", "hello, there") == []
    assert pairs_from_texts("go to see", "go too see") == []
    assert pairs_from_texts("run yaz says, now", "run YazSes, now") == [("yaz says", "YazSes")]
    assert pairs_from_texts("call get user.", "call getUser().") == [("get user", "getUser()")]


def test_accented_words_stay_whole():
    assert _tokens("Müller don\u2019t") == ["müller", "don't"]
    assert coach_analyze("سلام دنیا für").words == 3
    assert not _could_be_a_filler("که")


def test_scratch_that_follow_up_is_not_a_correction():
    events = [
        _event(1, 100.0, "book the meeting room"),
        _event(2, 103.0, "scratch that call Sara tomorrow morning please"),
    ]
    out = _augment_with_inferred_corrections(events, Config())
    assert out[0].correction_text == ""


def _event(eid, ts, text):
    from yazses.learning.store import EventRecord

    return EventRecord(
        id=eid, ts=ts, audio_secs=1.0, decode_ms=1.0, model="base.en", level=0.02,
        sample_rate=16000, intent_type="dictate", intent_action="inject", injected=True,
        discard_reason=None, wrong_flag=False, edit_signal=None, retx_distance=None,
        has_audio=False, raw_text=text, cleaned_text=text, filtered_text=text,
        final_text=text, correction_text="", retx_text="",
    )


def test_mark_wrong_skips_a_silent_tap(tmp_path):
    store = open_store(tmp_path)
    store.add_event({"ts": 1.0, "raw_text": "spoken", "final_text": "spoken"})
    store.add_event({"ts": 2.0, "discard_reason": "silent"})
    assert store.mark_wrong(correction="spoke")
    assert [e.wrong_flag for e in store.events()] == [True, False]
    store.close()


def test_editing_around_the_dictation_is_not_a_correction():
    captured = []

    class _Now:
        def __init__(self, _delay, fn, args):
            self._fn, self._args = fn, args

        def start(self):
            self._fn(*self._args)

        def is_alive(self):
            return False

    watcher = EditWatcher(
        lambda: "Note: buy milk today", lambda i, c: captured.append(c), timer_factory=_Now
    )
    watcher.watch("buy milk today")
    assert captured == []


def test_few_shots_are_not_appended_twice(tmp_path):
    proposal = Proposal(
        kind="few_shots", title="t", detail="d", evidence=1, target="few_shots",
        examples=['"save\nthe world" -> {}'],
    )
    path = tmp_path / "few_shots.toml"
    for _ in range(2):
        apply_proposal(proposal, tmp_path / "config.toml", path)
    assert path.read_text(encoding="utf-8").count('"save the world"') == 1
