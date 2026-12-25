"""One BackSpace can remove several code points; erasing must not count them one by one."""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from yazses.commands.revise import DictationLedger
from yazses.contour.wiring import scratch_last_burst
from yazses.inject.erase import backspace_count
from yazses.inject.replace import Span, run_replacement
from yazses.inject.streaming import StreamingInjector
from yazses.timeline.history import InjectionTimeline

FAMILY = "\U0001f468\u200d\U0001f469\u200d\U0001f467"


@pytest.mark.parametrize(
    ("text", "presses"),
    [
        ("", 0),
        ("hello, world.\n", 14),
        ("\U0001f600", 1),
        (FAMILY, 1),
        ("\U0001f44d\U0001f3fd", 1),
        ("\U0001f469\U0001f3fd\u200d\U0001f692", 1),
        ("\u2764\ufe0f\u200d\U0001f525", 1),
        ("\U0001f1eb\U0001f1f7\U0001f1ee\U0001f1f9", 2),
        ("1\ufe0f\u20e3", 1),
        ("\U0001f3f4\U000e0067\U000e0062\U000e007f", 1),
        ("cafe\u0301", 4),
        ("\u30ab\u3099", 1),
        ("\u1112\u1161\u11ab", 1),
        ("a\r\nb", 3),
        # Marks that GTK, Qt and Chromium delete one at a time.
        ("\u0915\u093f", 2),
        ("\u0e01\u0e34", 2),
        ("\u0628\u064e", 2),
        # A joiner that joins no emoji is a press of its own.
        ("a\u200db", 3),
        ("\U0001f600\u200d", 2),
    ],
)
def test_backspace_count(text: str, presses: int) -> None:
    assert backspace_count(text) == presses


def test_scratch_that_does_not_reach_past_the_burst() -> None:
    ledger, injector = DictationLedger(), MagicMock()
    ledger.record("ok " + FAMILY)
    scratch_last_burst(ledger, injector, target_ok=True)
    injector.inject_key_sequence.assert_called_once_with(["BackSpace"] * 4)


def test_timeline_undo_counts_presses() -> None:
    timeline = InjectionTimeline()
    timeline.record("ok " + FAMILY)
    assert timeline.peek_undo("word").backspaces == 2  # " " and the family
    assert timeline.undo("burst").backspaces == 4


def test_replacement_erase_and_restore_count_presses() -> None:
    injector = MagicMock()
    injector.inject.side_effect = [None, RuntimeError("boom"), None]

    def type_text(_new, tally):
        tally.inject(FAMILY)
        tally.inject("rest")

    run_replacement(Span("hi " + FAMILY), "unused", injector, type_text=type_text)
    assert [c.args[0] for c in injector.inject_backspaces.call_args_list] == [4, 1]


def test_streaming_cancel_counts_over_the_joined_partials() -> None:
    injector = MagicMock()
    stream = StreamingInjector(injector)
    stream.inject_partial("a \U0001f44d")
    stream.inject_partial("\U0001f3fd")
    stream.cancel()
    injector.inject_backspaces.assert_called_once_with(3)
