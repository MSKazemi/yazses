"""#816 S7 -- replay the voice stop phrase through streaming partials (gap G9).

Characterisation of EXISTING behaviour; nothing here changes it. Streaming dictation
(``[streaming] enabled``, off by default) types each stable partial into the target at
hold start, before any gate has seen the utterance. When the final transcript turns out to
be the stop phrase, ``Daemon._try_voice_stop`` consumes it and the daemon calls
``StreamingInjector.cancel()`` (daemon.py, right after ``_try_voice_stop``), which sends N
backspaces. Whether the target is left clean therefore depends on the application
honouring those backspaces -- threat model G9.

The fakes below model a text field. ``HonouringTarget`` applies backspaces;
``IgnoringTarget`` drops them (an app that swallows BackSpace), so the typed partials stay.
The stop phrase stays pausing hands-free input in both cases; only the *screen residue*
differs, and the second test pins that residue exactly so a change is noticed.
"""
from __future__ import annotations

from yazses.handsfree.stopword import matches
from yazses.inject.streaming import StreamingInjector

STOP_PHRASE = "pause hands free"
# What the decoder hypothesises over time (cumulative) ...
HYPOTHESES = ["pause", "pause hands", "pause hands free"]


def _deltas(hypotheses: list[str]) -> list[str]:
    """``StreamingEngine`` emits only the NEW characters of each stable prefix."""
    out, prev = [], ""
    for h in hypotheses:
        out.append(h[len(prev):])
        prev = h
    return out


class HonouringTarget:
    """A text field where BackSpace deletes the previous character."""

    honours_backspace = True

    def __init__(self) -> None:
        self.text = ""

    def inject(self, text: str) -> None:
        self.text += text

    def inject_backspaces(self, count: int) -> None:
        if self.honours_backspace:
            self.text = self.text[: max(0, len(self.text) - count)]

    def inject_key_sequence(self, keys: list[str]) -> None:  # pragma: no cover - unused
        raise AssertionError("cancel() must not select text")


class IgnoringTarget(HonouringTarget):
    """An app that does not honour the backspaces YazSes sends."""

    honours_backspace = False


def _replay(target: HonouringTarget) -> StreamingInjector:
    si = StreamingInjector(target)  # type: ignore[arg-type]
    for delta in _deltas(HYPOTHESES):
        si.inject_partial(delta)
    # The final transcript equals the stop phrase -> the daemon consumes it and cancels.
    assert matches(HYPOTHESES[-1], STOP_PHRASE)
    si.cancel()
    return si


def test_deltas_are_what_the_engine_emits():
    assert _deltas(HYPOTHESES) == ["pause", " hands", " free"]


def test_stop_phrase_partials_leave_no_residue_when_backspace_is_honoured():
    target = HonouringTarget()
    si = _replay(target)
    assert target.text == ""
    assert si.chars_injected == 0
    assert si.sealed


def test_stop_phrase_partials_leave_residue_when_backspace_is_ignored():
    """G9 as it is today: the typed partials stay behind, exactly this text."""
    target = IgnoringTarget()
    si = _replay(target)
    assert target.text == "pause hands free"
    # The injector believes it cleaned up, so nothing retries or warns.
    assert si.chars_injected == 0
    assert si.sealed


def test_late_partial_after_cancel_is_dropped():
    target = HonouringTarget()
    si = _replay(target)
    si.inject_partial(" late")
    assert target.text == ""
