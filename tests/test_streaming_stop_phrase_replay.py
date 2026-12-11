"""#816 S7 -- replay the voice stop phrase through streaming partials (gap G9).

Characterisation of EXISTING behaviour; nothing here changes it. Streaming dictation
(``[streaming] enabled``, off by default) types each stable partial into the target at
hold start, before any gate has seen the utterance. When the final transcript turns out to
be the stop phrase, ``Daemon._on_hold_end`` hands it to ``_try_voice_stop``, which consumes
it, and the daemon then calls ``StreamingInjector.cancel()`` on the burst's injector, which
sends N backspaces. Whether the target is left clean therefore depends on the application
honouring those backspaces -- threat model G9.

The tests drive the daemon's real hold-release path, not ``cancel()`` directly: the
partials come from a real ``StreamingEngine`` over a scripted decoder (its decode loop run
on the test thread for an exact number of cycles, as in ``test_streaming_fake_screen.py``),
are typed through a real ``StreamingInjector`` into a fake text field, and the final
transcript is the engine's own ``commit()``. Deleting the daemon's ``cancel()`` after
``_try_voice_stop`` makes the honouring-target test fail.

``HonouringTarget`` applies backspaces; ``IgnoringTarget`` drops them (an app that swallows
BackSpace), so the typed partials stay. The stop phrase pauses hands-free input in both
cases; only the *screen residue* differs, and the second test pins that residue exactly so
a change is noticed. Evidence class: synthetic, fake injector only.
"""
from __future__ import annotations

import numpy as np
import pytest

from yazses.config import Config
from yazses.core.daemon import Daemon
from yazses.handsfree.stopword import DEFAULT_STOP_PHRASE
from yazses.inject.streaming import StreamingInjector
from yazses.platform import get_platform
from yazses.stt.streaming import StreamingEngine

# What the decoder hypothesises on successive rolling windows (cumulative). LocalAgreement
# confirms a prefix once two consecutive passes agree on it, so the last hypothesis repeats.
_WORDS = DEFAULT_STOP_PHRASE.split()
HYPOTHESES = [" ".join(_WORDS[: i + 1]) for i in range(len(_WORDS))] + [DEFAULT_STOP_PHRASE]


class ScriptedDecoder:
    def __init__(self, responses: list[str]) -> None:
        self._responses = responses
        self.calls = 0

    def decode_window(self, audio) -> str:
        text = self._responses[min(self.calls, len(self._responses) - 1)]
        self.calls += 1
        return text


class OneCycle:
    """A stop token that lets ``StreamingEngine._decode_loop`` run exactly one decode."""

    def __init__(self) -> None:
        self._left, self._stopped = 1, False

    def is_set(self) -> bool:
        return self._stopped

    def wait(self, timeout: float | None = None) -> bool:
        if self._left <= 0:
            self._stopped = True
        self._left -= 1
        return self._stopped


class HonouringTarget:
    """A text field where BackSpace deletes the previous character."""

    honours_backspace = True

    def __init__(self) -> None:
        self.text = ""
        self.backspaces = 0

    def inject(self, text: str) -> None:
        self.text += text

    def inject_backspaces(self, count: int) -> None:
        self.backspaces += count
        if self.honours_backspace:
            self.text = self.text[: max(0, len(self.text) - count)]

    def inject_key_sequence(self, keys: list[str]) -> None:  # pragma: no cover - unused
        raise AssertionError("a consumed stop phrase must not select text")


class IgnoringTarget(HonouringTarget):
    """An app that does not honour the backspaces YazSes sends."""

    honours_backspace = False


class _Rec:
    has_clip = True
    stream_interrupted = False
    device = None

    def stop(self):
        t = np.arange(16000) / 16000
        return (0.3 * np.sin(2 * np.pi * 220 * t)).astype("float32")


def _stream_partials(engine: StreamingEngine, si: StreamingInjector) -> list[str]:
    """Run the engine's decode loop cycle by cycle, typing each partial the way the
    daemon's poll loop (``_stream_poll``) does."""
    typed: list[str] = []
    for _ in HYPOTHESES:
        engine._decode_loop(OneCycle())  # noqa: SLF001
        partial = engine.get_partial()
        if partial and partial.text:
            si.inject_partial(partial.text)
            typed.append(partial.text)
    return typed


def _daemon_after_partials(mocker, target: HonouringTarget):
    cfg = Config()
    cfg.streaming.enabled = True
    cfg.handsfree_safety.enabled = True
    cfg.handsfree_safety.stop_phrase = DEFAULT_STOP_PHRASE
    d = Daemon(config=cfg, platform=get_platform())
    d._recorder = _Rec()
    # The final text comes from the streaming engine's commit(); the batch engine is unused.
    d._engine = mocker.MagicMock()
    d._engine.transcribe.side_effect = AssertionError("streaming commit expected")
    d._injector = target
    d._padding_buffer = None
    d._corpus = mocker.MagicMock()
    d._notify_mic = mocker.MagicMock()
    d._maybe_retune_threshold = mocker.MagicMock()
    mocker.patch("yazses.system.notify.notify")

    engine = StreamingEngine(ScriptedDecoder(HYPOTHESES), partial_interval_ms=300)
    engine.push(np.zeros(16000, dtype=np.float32))
    si = StreamingInjector(target)  # type: ignore[arg-type]
    typed = _stream_partials(engine, si)
    d._stream_engine = engine
    d._stream_injector = si
    try_stop = mocker.spy(d, "_try_voice_stop")
    return d, si, typed, try_stop


def test_the_engine_types_the_stop_phrase_before_the_daemon_sees_it(mocker):
    target = HonouringTarget()
    _d, si, typed, _ = _daemon_after_partials(mocker, target)
    assert typed == ["pause", " hands", " free"]
    assert target.text == DEFAULT_STOP_PHRASE
    assert si.chars_injected == len(DEFAULT_STOP_PHRASE)


def test_stop_phrase_partials_leave_no_residue_when_backspace_is_honoured(mocker):
    target = HonouringTarget()
    d, si, _typed, try_stop = _daemon_after_partials(mocker, target)
    d._on_hold_end()
    try_stop.assert_called_once()
    assert try_stop.spy_return is True, "the final transcript must be consumed as a stop"
    assert target.backspaces == len(DEFAULT_STOP_PHRASE)
    assert target.text == ""
    assert si.chars_injected == 0
    assert si.sealed


def test_stop_phrase_partials_leave_residue_when_backspace_is_ignored(mocker):
    """G9 as it is today: the typed partials stay behind, exactly this text."""
    target = IgnoringTarget()
    d, si, _typed, try_stop = _daemon_after_partials(mocker, target)
    d._on_hold_end()
    assert try_stop.spy_return is True
    assert target.backspaces == len(DEFAULT_STOP_PHRASE)
    assert target.text == DEFAULT_STOP_PHRASE
    # The injector believes it cleaned up, so nothing retries or warns.
    assert si.chars_injected == 0
    assert si.sealed


@pytest.mark.parametrize("target_cls", [HonouringTarget, IgnoringTarget])
def test_nothing_further_is_typed_for_a_consumed_stop(mocker, target_cls):
    target = target_cls()
    d, _si, _typed, _ = _daemon_after_partials(mocker, target)
    before = target.text
    d._on_hold_end()
    assert len(target.text) <= len(before), "the final transcript must not be typed"
