"""Kokoro-82M TTS backend (Apache-2.0) — the default Read-Back voice.

Runs int8 ONNX inference on CPU via ``kokoro-onnx`` (optional ``tts`` extra) and
plays each sentence chunk through ``sounddevice`` (already a core dep for the
recorder). Constructing this backend imports ``kokoro_onnx`` and loads the model;
any failure raises so the factory can fall back to :class:`NullTtsBackend`.
"""
from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path

from yazses.tts.chunking import sentence_chunks

log = logging.getLogger(__name__)

# (chunk_text, n_samples, sample_rate, started_at_monotonic) -> None
PlaybackListener = Callable[[str, int, int, float], None]


class KokoroTtsBackend:
    """Sentence-chunked Kokoro TTS with barge-in cancel."""

    # Class-level default so instances built without `__init__` (the tests' fakes)
    # and every existing caller see "no listener".
    _playback_listener: PlaybackListener | None = None
    @property
    def _outcome(self) -> threading.local:
        """How the calling thread's latest `speak` went.

        Per thread, because read-back (`yazses say`) and `ask_human` speak through this
        one object: a shared flag let one caller read the other's result.
        """
        # Made on first use so instances built without `__init__` (the tests' fakes)
        # work; `setdefault` keeps two first callers on the same object.
        return self.__dict__.setdefault("_outcome_local", threading.local())

    @property
    def last_speak_error(self) -> Exception | None:
        """Why this thread's latest `speak` could not play, or None. `speak` never
        raises, so a caller that must know the text was heard (`ask_human`) reads this."""
        return getattr(self._outcome, "error", None)

    @last_speak_error.setter
    def last_speak_error(self, value: Exception | None) -> None:
        self._outcome.error = value

    @property
    def last_speak_played(self) -> bool:
        """True once this thread's latest `speak` started playing anything, so a caller
        can tell a failure nobody heard from one that cut the speech off part-way."""
        return getattr(self._outcome, "played", False)

    @last_speak_played.setter
    def last_speak_played(self, value: bool) -> None:
        self._outcome.played = value

    def __init__(self, config) -> None:
        from kokoro_onnx import Kokoro  # optional `tts` extra; raises if absent

        self._config = config
        self._voice = config.voice if config.voice != "default" else "af_heart"
        self._speed = config.speed
        self._sample_rate = config.sample_rate
        # kokoro-onnx >=0.4 needs an explicit (model, voices) pair. Honour config
        # overrides, else resolve the shared cache dir and download on first use.
        model_path, voices_path = self._resolve_models()
        self._kokoro = Kokoro(str(model_path), str(voices_path))
        # Counts barge-ins. An utterance keeps the value it started with and is over once
        # the two differ, so no later `begin` or `speak` can revive it.
        self._generation = 0
        # What `begin` claimed, per thread, for that thread's next `speak`/`synthesize`.
        self._claim = threading.local()
        # Makes "not cancelled, so start playing" one step as far as `cancel` can tell.
        self._lock = threading.Lock()

    def _resolve_models(self):
        from yazses.models.registry import ensure_model
        from yazses.tts.download import download_models, model_paths

        default_model, default_voices = model_paths()
        model = self._config.model_path or str(default_model)
        voices = getattr(self._config, "voices_path", "") or str(default_voices)

        own_model = bool(self._config.model_path)
        own_voices = bool(getattr(self._config, "voices_path", ""))

        def fetch(_name: str) -> None:
            # A download lands in the cache, never at a configured path, so it cannot
            # repair a missing one.
            absent = [
                path
                for path, own in ((model, own_model), (voices, own_voices))
                if own and not Path(path).exists()
            ]
            if absent:
                raise FileNotFoundError(
                    f"[tts] points at a voice file that does not exist: {', '.join(absent)}. "
                    "Nothing was downloaded."
                )
            log.info("Read-Back voice model missing; downloading (one-time, ~340 MB)…")
            download_models(
                echo=lambda m: log.info("%s", m),
                want_model=not own_model,
                want_voices=not own_voices,
            )

        # Only reach for the network when a file is genuinely missing. "auto" until a
        # download-policy key exists (ADR-035, proposed). A failed download raises as
        # it always did, so the factory's warning names the real cause.
        ensure_model(
            "tts", "kokoro", "auto",
            is_cached=lambda _name: Path(model).exists() and Path(voices).exists(),
            download=fetch,
        ).raise_for_failure()
        return model, voices

    @property
    def name(self) -> str:
        return "kokoro"

    def begin(self) -> None:
        """Claim this thread's next utterance, after any barge-in so far.

        Read-back is requested on one thread and spoken on another, so the backend
        cannot tell a cancel aimed at what is playing from one aimed at what has
        been requested but not started. Only the caller knows that ordering, so the
        caller claims the utterance -- inside whatever lock it uses to sequence its
        own cancels, on the thread that will call `speak`. A cancel arriving after
        the claim is therefore never lost.

        Not part of the `TtsBackend` Protocol: it is duck-typed at the call site so
        adding it cannot change what `isinstance` accepts for a backend that
        predates it.
        """
        self._claim.generation = self._generation

    def set_playback_listener(self, listener: PlaybackListener | None) -> None:
        """Report each sentence chunk to *listener* as `speak` starts playing it.

        The listener receives ``(chunk_text, n_samples, sample_rate, started_at)``,
        where ``started_at`` is ``time.monotonic()`` taken right after playback of the
        chunk was started (device output latency is not subtracted). ``None`` removes
        it. A listener that raises is logged and ignored; playback continues.

        Like `begin`, this is not part of the `TtsBackend` Protocol: a caller looks it
        up with ``getattr`` so backends that lack it are unaffected.
        """
        self._playback_listener = listener

    def _report_chunk(self, chunk: str, samples, sr: int, started_at: float) -> None:
        listener = self._playback_listener
        if listener is None:
            return
        try:
            listener(chunk, len(samples), int(sr), started_at)
        except Exception:  # noqa: BLE001 - a listener must never break playback
            log.debug("Read-back playback listener failed", exc_info=True)

    def _take_claim(self) -> int:
        """The generation this utterance belongs to: `begin`'s, else the current one.

        A caller that does not order its own cancels -- anything holding this
        backend directly rather than through the daemon's read-back path -- never
        claims, and is not silenced by a barge-in that came before its call.
        """
        claimed = getattr(self._claim, "generation", None)
        self._claim.generation = None
        return self._generation if claimed is None else claimed

    def synthesize(self, text: str) -> Iterator[bytes]:
        import numpy as np

        mine = self._take_claim()
        for chunk in sentence_chunks(text):
            if self._generation != mine:
                return
            samples, _sr = self._kokoro.create(
                chunk, voice=self._voice, speed=self._speed
            )
            if self._generation != mine:
                return
            yield np.asarray(samples, dtype="float32").tobytes()

    def speak(self, text: str) -> None:
        # Reset first: a failure below must not leave the previous call's answer behind.
        self.last_speak_played = False

        import sounddevice as sd

        from yazses.audio.devices import portaudio_in_use

        mine = self._take_claim()
        self.last_speak_error = None
        # Read-back plays while the daemon is idle: hold PortAudio so the device monitor
        # does not re-initialise it under the playback.
        with portaudio_in_use():
            for chunk in sentence_chunks(text):
                if self._generation != mine:
                    break
                try:
                    samples, sr = self._kokoro.create(
                        chunk, voice=self._voice, speed=self._speed
                    )
                    # Synthesis takes long enough for a barge-in to land during it,
                    # when there is no playback yet for `cancel` to stop.
                    with self._lock:
                        if self._generation != mine:
                            break
                        sd.play(samples, sr)
                    self.last_speak_played = True
                    self._report_chunk(chunk, samples, sr, time.monotonic())
                    sd.wait()
                except Exception as exc:  # never let a playback error break the daemon
                    self.last_speak_error = exc
                    log.warning("Kokoro could not speak: %s", exc)
                    break

    def cancel(self) -> None:
        with self._lock:
            self._generation += 1
            try:
                import sounddevice as sd

                sd.stop()
            except Exception:
                pass
