"""Streaming STT engine using LocalAgreement 2-iteration policy (ADR-002).

Wraps an :class:`yazses.stt.base.SttEngine` to decode rolling audio windows
(via its ``decode_window`` seam) and emit only stable prefix deltas — text that
has been confirmed by at least 2 consecutive decode passes.
"""
from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass

import numpy as np

log = logging.getLogger(__name__)


@dataclass
class PartialHypothesis:
    """Emitted by StreamingEngine for each stable prefix delta."""

    text: str          # the NEW characters since last emission (delta only)
    is_stable: bool    # True = LocalAgreement confirmed; False = tentative
    char_count: int    # cumulative chars emitted so far in this utterance


class StreamingEngine:
    """Streams partial transcription hypotheses from an audio queue.

    Usage:
        engine = StreamingEngine(stt_engine, config)
        engine.start()
        # push np.ndarray chunks via engine.push(chunk)
        # read partials via engine.get_partial() (non-blocking, returns None if none ready)
        # call engine.commit() to get final text and reset
        engine.stop()
    """

    def __init__(
        self,
        engine,                   # yazses.stt.base.SttEngine (needs decode_window)
        partial_interval_ms: int = 300,
        time_fn: Callable[[], float] | None = None,
    ) -> None:
        self._engine = engine
        self._interval_s = partial_interval_ms / 1000.0
        self._time = time_fn or time.monotonic
        self._lock = threading.Lock()
        self._buffer: list[np.ndarray] = []
        self._prev_hypothesis: str = ""
        self._last_emitted: str = ""
        self._cumulative_chars: int = 0
        self._pending_partial: PartialHypothesis | None = None
        # Monotonic time the LocalAgreement-confirmed prefix last changed; drives
        # prefix_stable_for_ms() for Ghost Ahead endpoint anticipation.
        self._prefix_changed_at: float = self._time()
        # One stop token per decode thread. A single shared flag cannot tell an old,
        # asked-to-stop loop from a new one: ``start()`` after ``request_stop()`` set it
        # True again before the old loop (still inside a decode) looked, reviving it, so
        # two loops then decoded one buffer. A token is only ever set, never cleared, so
        # a loop told to stop stays stopped.
        self._stop_token: threading.Event = threading.Event()
        self._stop_token.set()  # nothing is running yet
        self._thread: threading.Thread | None = None

    @property
    def _running(self) -> bool:
        return not self._stop_token.is_set()

    def start(self) -> None:
        """Start the background decode loop."""
        self._stop_token.set()  # retire any loop still running; it can never be revived
        token = threading.Event()
        self._stop_token = token
        with self._lock:
            self._buffer = []
            self._prev_hypothesis = ""
            self._last_emitted = ""
            self._cumulative_chars = 0
            self._pending_partial = None
            self._prefix_changed_at = self._time()
        self._thread = threading.Thread(target=self._decode_loop, args=(token,), daemon=True)
        self._thread.start()

    def request_stop(self) -> None:
        """Ask the decode loop to exit, without waiting for it.

        The decode loop re-decodes the whole rolling buffer every
        ``partial_interval_ms``, so a loop left running after a burst ends spins
        a Whisper decode per second forever on a buffer that never grows again.
        Callers on the hold-release hot path use this instead of :meth:`stop` so
        ending a burst never blocks on an in-flight decode; the loop observes the
        flag and exits within one cycle.
        """
        self._stop_token.set()

    def stop(self) -> None:
        """Stop the decode loop and wait for it to exit."""
        self._stop_token.set()
        if self._thread:
            self._thread.join(timeout=2.0)

    def push(self, chunk: np.ndarray) -> None:
        """Push an audio chunk into the rolling buffer."""
        with self._lock:
            self._buffer.append(chunk)

    def get_partial(self) -> PartialHypothesis | None:
        """Return the latest partial hypothesis delta, or None if not ready."""
        with self._lock:
            result = self._pending_partial
            self._pending_partial = None
            return result

    def commit(self) -> str:
        """Stop streaming, decode final audio, return full final transcript.

        A decoder error propagates: unlike a missed partial, returning "" here would
        read as silence and the caller would erase the partials already typed.
        """
        self._stop_token.set()
        if self._thread:
            self._thread.join(timeout=2.0)
        with self._lock:
            audio = _concat(self._buffer)
        if audio.size == 0:
            return ""
        return self._engine.decode_window(audio)

    def reset(self) -> None:
        """Reset state for next utterance."""
        with self._lock:
            self._buffer = []
            self._prev_hypothesis = ""
            self._last_emitted = ""
            self._cumulative_chars = 0
            self._pending_partial = None
            self._prefix_changed_at = self._time()
        self._stop_token.set()

    def _note_prefix_change(self) -> None:
        """Mark that the confirmed prefix just grew (resets the stability clock)."""
        self._prefix_changed_at = self._time()

    def prefix_stable_for_ms(self) -> float:
        """Milliseconds since the LocalAgreement-confirmed prefix last changed.

        Read-only signal for Ghost Ahead endpoint anticipation (spec-ghost-ahead):
        a large value means the utterance content has flattened. No effect on the
        decode loop.
        """
        return (self._time() - self._prefix_changed_at) * 1000.0

    def prewarm(self) -> None:
        """Eagerly decode the current buffer and discard the result (harmless).

        Ghost Ahead Phase 1 pre-warm: on a likely endpoint, run a decode now so the
        model/cache is warm for the authoritative commit on hold-release. Never
        affects output — the result is thrown away. No-op if too little audio.
        """
        with self._lock:
            audio = _concat(self._buffer)
        if audio.size >= 3200:  # >= 0.2 s
            self._decode_once(audio)

    def _decode_loop(self, token: threading.Event) -> None:
        while not token.is_set():
            # ``wait`` rather than ``sleep``: a stop ends the pause at once.
            if token.wait(self._interval_s):
                break
            with self._lock:
                audio = _concat(self._buffer)
            if audio.size < 3200:  # < 0.2 s — not enough audio yet
                continue
            hypothesis = self._decode_once(audio)
            with self._lock:
                if token.is_set():
                    # Stopped (or superseded by a new start()) while decoding: this
                    # hypothesis belongs to a buffer that no longer exists.
                    break
                stable_prefix = _common_prefix(self._prev_hypothesis, hypothesis)
                delta = stable_prefix[len(self._last_emitted):]
                if delta:
                    self._cumulative_chars += len(delta)
                    self._pending_partial = PartialHypothesis(
                        text=delta,
                        is_stable=True,
                        char_count=self._cumulative_chars,
                    )
                    self._last_emitted = stable_prefix
                    self._prefix_changed_at = self._time()
                self._prev_hypothesis = hypothesis

    def _decode_once(self, audio: np.ndarray) -> str:
        # Exceptions stay handled HERE (not in the engines) so any backend's
        # decode failure degrades to "no partial this cycle", never a dead loop.
        try:
            return self._engine.decode_window(audio)
        except Exception as exc:
            log.debug("StreamingEngine decode error: %s", exc)
            return ""


def _concat(chunks: list[np.ndarray]) -> np.ndarray:
    if not chunks:
        return np.array([], dtype=np.float32)
    return np.concatenate(chunks)


def _common_prefix(a: str, b: str) -> str:
    """Return longest common prefix of two strings."""
    i = 0
    min_len = min(len(a), len(b))
    while i < min_len and a[i] == b[i]:
        i += 1
    return a[:i]
