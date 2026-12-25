"""The daemon records every burst for days, so the undo timeline must be bounded."""
from __future__ import annotations

from yazses.timeline.history import MAX_EVENTS, InjectionTimeline


def test_timeline_keeps_only_the_newest_bursts():
    t = InjectionTimeline()
    for i in range(MAX_EVENTS * 4):
        t.record(f"burst {i}. ")

    undone = 0
    while t.undo("burst") is not None:
        undone += 1

    assert undone == MAX_EVENTS


def test_full_timeline_drops_the_oldest_burst_first():
    t = InjectionTimeline(max_events=2)
    for text in ("one ", "two ", "three "):
        t.record(text)

    assert t.text() == "two three "
