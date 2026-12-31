"""Read-Back Loop TTS module (spec-read-back-loop, P1).

Covers the dependency-free pieces and the dormancy/degradation contract:
sentence chunking (drives time-to-first-audio), the null backend, and the factory
that returns None when dormant / NullTtsBackend when the engine is unavailable —
so the daemon never crashes and never downloads a model unless [tts] enabled.
"""
from __future__ import annotations

from yazses.config import TtsConfig
from yazses.tts.chunking import sentence_chunks
from yazses.tts.factory import build_tts
from yazses.tts.null import NullTtsBackend

# ---- sentence_chunks (pure, no dep) ----------------------------------------

def test_chunks_split_on_sentence_punctuation():
    assert list(sentence_chunks("A. B! C?")) == ["A.", "B!", "C?"]


def test_chunks_keep_a_single_unpunctuated_sentence_whole():
    assert list(sentence_chunks("hello world")) == ["hello world"]


def test_chunks_ignore_empty_and_whitespace():
    assert list(sentence_chunks("")) == []
    assert list(sentence_chunks("   ")) == []


def test_chunks_do_not_split_decimal_or_abbreviation_runs_into_blanks():
    # Whatever the split, no empty chunks are yielded and text is preserved.
    chunks = list(sentence_chunks("Pi is 3.14 today. Done!"))
    assert all(c.strip() for c in chunks)
    assert "".join(chunks).replace(" ", "") == "Piis3.14today.Done!".replace(" ", "")


# ---- NullTtsBackend (no-op) ------------------------------------------------

def test_null_backend_is_silent_and_safe():
    nb = NullTtsBackend()
    assert nb.name == "null"
    # speak/cancel must never raise and produce no audio
    nb.speak("anything")
    nb.cancel()
    assert list(nb.synthesize("anything")) == []


# ---- build_tts factory: dormancy + degradation -----------------------------

def test_factory_returns_none_when_dormant():
    # [tts] enabled = false => fully dormant, no import attempted.
    assert build_tts(TtsConfig(enabled=False)) is None


def test_factory_returns_null_when_engine_unavailable():
    # enabled but the engine import / model is missing => NullTtsBackend
    # (degrade, don't crash). kokoro-onnx is not installed in this env.
    backend = build_tts(TtsConfig(enabled=True, engine="kokoro"))
    assert backend is not None
    assert backend.name in ("null", "kokoro")  # null when kokoro-onnx absent


def test_factory_unknown_engine_degrades_to_null():
    backend = build_tts(TtsConfig(enabled=True, engine="does-not-exist"))
    assert backend is not None
    assert backend.name == "null"


# --- barge-in ordering -------------------------------------------------------
#
# `cancel` is called from the hotkey thread while `speak` runs on a read-back
# worker, so the backend alone cannot tell a cancel aimed at what is playing from
# one aimed at an utterance that has been requested but not started. `begin` is how
# a caller that knows that ordering says so. The two assertions below are the whole
# contract, and the third is the reason `speak` still self-heals for callers that
# do not use it.

class _FakeKokoro:
    """Stands in for the loaded model; `create` returns one silent frame."""

    def __init__(self):
        self.calls = []

    def create(self, chunk, voice=None, speed=None):
        self.calls.append(chunk)
        return [0.0], 24000


def _backend():
    """A `KokoroTtsBackend` without the 340 MB model load its `__init__` performs."""
    import threading

    from yazses.tts.kokoro import KokoroTtsBackend

    b = object.__new__(KokoroTtsBackend)
    b._kokoro = _FakeKokoro()
    b._voice = "af_heart"
    b._speed = 1.0
    b._generation = 0
    b._claim = threading.local()
    b._lock = threading.Lock()
    return b


def test_a_cancel_after_the_claim_is_not_wiped_by_speak():
    """The barge-in case: the caller claimed the utterance, then a hold cancelled it."""
    b = _backend()
    b.begin()
    b.cancel()
    assert list(b.synthesize("hello there.")) == []
    assert b._kokoro.calls == []


def test_a_cancel_before_the_claim_belongs_to_the_previous_utterance():
    """Without this, a single barge-in would silence read-back for the rest of the run."""
    b = _backend()
    b.cancel()
    b.begin()
    assert list(b.synthesize("hello there.")) != []


def test_an_unclaimed_caller_is_not_silenced_forever_by_one_cancel():
    """`synthesize` never cleared the flag at all, so after any barge-in it yielded
    nothing on every later call — silently, and for the lifetime of the process,
    since only `speak` ever cleared it."""
    b = _backend()
    b.cancel()
    assert list(b.synthesize("hello there.")) != []


# ---- optional per-chunk playback listener (ADR-v2-108 proofback) -------------
#
# Interruptible proofreading needs to know when each sentence started playing and
# how long it is. `set_playback_listener` is duck-typed like `begin`, so the
# Protocol, and `isinstance` for backends that predate it, are unchanged.

class _FakeSounddevice:
    def __init__(self):
        self.played = []

    def play(self, samples, sr):
        self.played.append((list(samples), sr))

    def wait(self):
        return None

    def stop(self):
        return None


class _FakeKokoroWithLengths(_FakeKokoro):
    def create(self, chunk, voice=None, speed=None):
        self.calls.append(chunk)
        return [0.0] * (len(chunk) * 10), 24000


def _fake_sd(monkeypatch):
    import sys

    sd = _FakeSounddevice()
    monkeypatch.setitem(sys.modules, "sounddevice", sd)
    return sd


def test_playback_listener_receives_each_chunk_with_its_sample_count(monkeypatch):
    sd = _fake_sd(monkeypatch)
    b = _backend()
    b._kokoro = _FakeKokoroWithLengths()
    events = []
    b.set_playback_listener(lambda *a: events.append(a))
    b.speak("Hello there. Bye!")
    assert [(e[0], e[1], e[2]) for e in events] == [
        ("Hello there.", 120, 24000),
        ("Bye!", 40, 24000),
    ]
    assert events[0][3] <= events[1][3]  # monotonic stamps, in playback order
    assert len(sd.played) == 2


def test_playback_listener_feeds_a_proofback_timeline(monkeypatch):
    from yazses.proofback.timeline import PlaybackTimeline

    _fake_sd(monkeypatch)
    b = _backend()
    b._kokoro = _FakeKokoroWithLengths()
    tl = PlaybackTimeline()
    b.set_playback_listener(tl.add_chunk)
    b.speak("Hello there. Bye!")
    assert [w.text for w in tl.words] == ["Hello", "there.", "Bye!"]


def test_no_listener_is_the_default_and_speak_is_unchanged(monkeypatch):
    sd = _fake_sd(monkeypatch)
    b = _backend()  # built without __init__, like every existing caller's view
    assert b._playback_listener is None
    b.speak("One. Two.")
    assert len(sd.played) == 2


def test_a_raising_listener_never_stops_playback(monkeypatch):
    sd = _fake_sd(monkeypatch)
    b = _backend()

    def boom(*_a):
        raise RuntimeError("listener bug")

    b.set_playback_listener(boom)
    b.speak("One. Two.")
    assert len(sd.played) == 2
    b.set_playback_listener(None)
    assert b._playback_listener is None


def test_the_listener_is_not_part_of_the_protocol():
    from yazses.tts.base import TtsBackend

    assert "set_playback_listener" not in TtsBackend.__dict__
    assert isinstance(NullTtsBackend(), TtsBackend)


def test_a_playback_failure_is_recorded_for_callers_that_must_be_heard(monkeypatch):
    import sys

    class _NoDevice(_FakeSounddevice):
        def play(self, samples, sr):
            raise OSError("no output device")

    monkeypatch.setitem(sys.modules, "sounddevice", _NoDevice())
    b = _backend()
    b.speak("hello there.")
    assert isinstance(b.last_speak_error, OSError)
    assert b.last_speak_played is False


def test_a_cut_off_playback_is_recorded_as_partly_played(monkeypatch):
    import sys

    class _Lost(_FakeSounddevice):
        def wait(self):
            raise OSError("output lost")

    monkeypatch.setitem(sys.modules, "sounddevice", _Lost())
    b = _backend()
    b.speak("hello there.")
    assert isinstance(b.last_speak_error, OSError)
    assert b.last_speak_played is True


# ---- cancel() while a chunk is being synthesized ------------------------------
#
# There is no playback to stop at that moment, so the chunk must be dropped when
# synthesis returns.

class _KokoroInterrupted(_FakeKokoro):
    """Runs `during` inside the first `create`, as another thread would."""

    def __init__(self, during):
        super().__init__()
        self._during = during

    def create(self, chunk, voice=None, speed=None):
        during, self._during = self._during, None
        if during is not None:
            during()
        return super().create(chunk, voice=voice, speed=speed)


def test_a_cancel_during_synthesis_drops_that_chunk(monkeypatch):
    sd = _fake_sd(monkeypatch)
    b = _backend()
    b._kokoro = _KokoroInterrupted(b.cancel)
    b.speak("One. Two.")
    assert sd.played == []
    assert b.last_speak_played is False
    assert b._kokoro.calls == ["One."]


def test_a_cancel_during_synthesis_stops_synthesize_too():
    b = _backend()
    b._kokoro = _KokoroInterrupted(b.cancel)
    assert list(b.synthesize("One. Two.")) == []


def test_a_new_claim_does_not_revive_a_cancelled_utterance(monkeypatch):
    sd = _fake_sd(monkeypatch)
    b = _backend()

    def barge_in_then_claim_the_next():
        b.cancel()
        b.begin()

    b._kokoro = _KokoroInterrupted(barge_in_then_claim_the_next)
    b.speak("One. Two.")
    assert sd.played == []


def test_a_claim_on_another_thread_does_not_replace_this_one():
    import threading

    b = _backend()
    b.begin()
    b.cancel()
    other = threading.Thread(target=b.begin)
    other.start()
    other.join(timeout=5)
    assert not other.is_alive()
    assert list(b.synthesize("hello there.")) == []

