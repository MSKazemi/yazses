"""A refused question takes nothing over; an admitted one claims the speaker first."""
from __future__ import annotations

import pytest

from yazses.mcp.ask import AskHumanService, Refusal


class _Speaker:
    name = "fake"

    def __init__(self, events):
        self._events = events

    def speak(self, text):
        self._events.append("speak")


def _service(events, max_per_hour=5):
    return AskHumanService(
        speaker=_Speaker(events),
        listener=lambda _t: "yes",
        max_per_hour=max_per_hour,
        enabled=True,
        is_holding=lambda: False,
        clock=lambda: 0.0,
        before_speaking=lambda: events.append("claim"),
    )


@pytest.mark.parametrize(("question", "limit"), [("", 5), ("x" * 5000, 5), ("ok?", 0)])
def test_a_refused_question_does_not_claim_the_speaker(question, limit):
    events: list[str] = []
    with pytest.raises(Refusal):
        _service(events, limit).ask(question, caller="agent", timeout_s=5)
    assert events == []


def test_an_admitted_question_claims_the_speaker_before_speaking():
    events: list[str] = []
    assert _service(events).ask("ok?", caller="agent", timeout_s=5) == "yes"
    assert events == ["claim", "speak"]
