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
    #: Why the latest `speak` could not play, or None. `speak` never raises, so a
    #: caller that must know the text was heard (`ask_human`) reads this.
    last_speak_error: Exception | None = None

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
        self._cancel = threading.Event()
        # Set by `begin`, consumed by the next `speak`/`synthesize`. See `begin`.
        self._claimed = False
        self._claim_lock = threading.Lock()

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
        """Claim the next utterance, clearing a barge-in meant for the previous one.

        Read-back is requested on one thread and spoken on another, so the backend
        cannot tell a cancel aimed at what is playing from one aimed at what has
        been requested but not started. Only the caller knows that ordering, so the
        caller claims the utterance -- inside whatever lock it uses to sequence its
        own cancels -- and `speak` then stops clearing the flag itself. A cancel
        arriving after the claim is therefore never lost.

        Not part of the `TtsBackend` Protocol: it is duck-typed at the call site so
        adding it cannot change what `isinstance` accepts for a backend that
        predates it.
        """
        with self._claim_lock:
            self._claimed = True
            self._cancel.clear()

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

    def _take_claim(self) -> None:
        """Consume a `begin`, or self-heal for a caller that never issues one.

        A caller that does not order its own cancels -- anything holding this
        backend directly rather than through the daemon's read-back path -- would
        otherwise be silenced permanently by a single barge-in, because nothing
        would ever clear the flag again.
        """
        with self._claim_lock:
            if not self._claimed:
                self._cancel.clear()
            self._claimed = False

    def synthesize(self, text: str) -> Iterator[bytes]:
        import numpy as np

        self._take_claim()
        for chunk in sentence_chunks(text):
            if self._cancel.is_set():
                return
            samples, _sr = self._kokoro.create(
                chunk, voice=self._voice, speed=self._speed
            )
            yield np.asarray(samples, dtype="float32").tobytes()

    def speak(self, text: str) -> None:
        # Whether any of this utterance reached the speaker; read by `ask_human`.
        self.last_speak_played = False

        import sounddevice as sd

        from yazses.audio.devices import portaudio_in_use

        self._take_claim()
        self.last_speak_error = None
        # Read-back plays while the daemon is idle: hold PortAudio so the device monitor
        # does not re-initialise it under the playback.
        with portaudio_in_use():
            for chunk in sentence_chunks(text):
                if self._cancel.is_set():
                    break
                try:
                    samples, sr = self._kokoro.create(
                        chunk, voice=self._voice, speed=self._speed
                    )
                    # Synthesis takes long enough for a barge-in to land during it,
                    # when there is no playback yet for `cancel` to stop.
                    with self._claim_lock:
                        if self._cancel.is_set():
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
        with self._claim_lock:
            self._cancel.set()
            try:
                import sounddevice as sd

                sd.stop()
            except Exception:
                pass  # no audio backend, or nothing playing: cancelling never raises
