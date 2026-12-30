"""NVIDIA Parakeet TDT engine over onnx-asr (`[stt] engine = "parakeet"`).

WHY: Parakeet TDT 0.6B v2 sits above whisper-large-v3 on the Hugging Face Open
ASR leaderboard, and locally so: 2.06% WER against large-v3's 3.23% on 200
LibriSpeech test-clean utterances, at roughly twice whisper-small's CPU speed
(~20x realtime on 16 Xeon vCPUs, against the vendor's ~30x). Being a
CTC/transducer-family model it also does not hallucinate text on silence the
way Whisper's decoder can — on the same 200 utterances it inserted 11 words
where large-v3 inserted 89. See `docs/benchmarks.md`. English-only (v2), so it is opt-in
(`yazses features enable stt-parakeet`), never the default.

Dependency isolation: ``onnx_asr`` (pip ``onnx-asr``, ~a NumPy + onnxruntime
stack, no torch, no NeMo) is imported lazily in ``__init__`` only. Importing
this module is free; construction without the package raises
``ModuleNotFoundError``, which ``stt.factory.build_engine`` turns into an
honest warning + faster-whisper fallback. The model (~600 MB int8) is
downloaded from Hugging Face by onnx-asr itself on first load and cached. The v2 and
v3 downloads are pinned each to one revision (:data:`PINNED_REVISIONS`).

onnx-asr API coded against (``revision=`` needs 0.13):
``onnx_asr.load_model(name, quantization=..., revision=...)`` returns an adapter whose
``recognize(waveform_float32, sample_rate=16000)`` returns the transcript
(plain ``str`` for the default text adapter). :meth:`_extract_text` stays
defensive about richer result shapes (objects with ``.text``, batch lists).
"""
from __future__ import annotations

import inspect
import logging
from typing import TYPE_CHECKING

import numpy as np

if TYPE_CHECKING:
    from yazses.config import SttConfig
    from yazses.postprocess.prosody import Word

log = logging.getLogger(__name__)

# The flagship English checkpoint; also what the docs/leaderboard numbers refer to.
DEFAULT_MODEL = "nemo-parakeet-tdt-0.6b-v2"
# The Hub revisions downloaded for the v2 and v3 checkpoints, so that upstream pushes
# do not change the weights a new install gets. Each is the last commit of
# istupakov/parakeet-tdt-0.6b-v{2,3}-onnx before 2026-12-16, when a series that
# replaced the INT8 files began (2c73eb97 for v2, 42ca65b7 for v3). Keys are the two
# names `[stt] model` may use for a repository; any other checkpoint is loaded unpinned.
_V2_REVISION = "5ac8d5d6b28c87dea37b33896e08e89bf2d352cb"
_V3_REVISION = "676e7dfc730a954fba4463b3c03611ab513fa273"
PINNED_REVISIONS = {
    DEFAULT_MODEL: _V2_REVISION,
    "istupakov/parakeet-tdt-0.6b-v2-onnx": _V2_REVISION,
    "nemo-parakeet-tdt-0.6b-v3": _V3_REVISION,
    "istupakov/parakeet-tdt-0.6b-v3-onnx": _V3_REVISION,
}
# Parakeet consumes 16 kHz mono float32 — the daemon's native capture format.
_NATIVE_SAMPLE_RATE = 16000


class ParakeetEngine:
    """:class:`yazses.stt.base.SttEngine` backend over onnx-asr Parakeet TDT."""

    #: For `yazses status` (#644), beside :attr:`model_name`.
    engine_name = "parakeet"

    @property
    def model_name(self) -> str:
        """The checkpoint this engine loaded, which `[stt] model` may not name."""
        return self._model_name

    def __init__(self, config: "SttConfig") -> None:
        model_name = (getattr(config, "model", "") or "").strip()
        if "parakeet" not in model_name.lower():
            # `[stt] model` normally names a Whisper checkpoint (base.en, …);
            # only honour it here when it is actually a Parakeet model, so
            # switching engines never requires editing two keys in lockstep.
            model_name = DEFAULT_MODEL
        self._model_name = model_name
        # Mirror the Whisper int8 default: quantized weights when the config
        # asks for them, full precision otherwise.
        compute_type = (getattr(config, "compute_type", "") or "").lower()
        self._quantization = "int8" if "int8" in compute_type else None
        self._device = (getattr(config, "device", "") or "cpu").strip().lower()
        self._warned_translate = False
        # Parakeet TDT 0.6B v2 is English-only, so `[stt] language` has nothing to
        # act on here. Say so rather than letting a user who set language = "de"
        # assume it took effect (system/backends.py honesty rule). Asked of the
        # cited capability table (#515) so a multilingual Parakeet checkpoint is
        # not told it is English-only; `stt/factory.py` refuses the unsupported
        # pairing before this constructor runs, so this line is for direct callers.
        from yazses.language.capability import check

        language = (getattr(config, "language", "en") or "").strip()
        if check("parakeet", model_name, language).verdict == "unsupported":
            log.warning(
                "[stt] language = %r is ignored by the Parakeet engine, which is "
                "English-only. Fix: set [stt] engine = \"faster-whisper\" with a "
                "multilingual model (e.g. model = \"small\").",
                language,
            )
        log.info("Loading STT model '%s' via onnx-asr (Parakeet)...", model_name)
        self._model = self._load()
        log.info("Model loaded.")

    # ---- SttEngine protocol -------------------------------------------------

    def transcribe(
        self,
        audio: np.ndarray,
        sample_rate: int = 16000,
        initial_prompt: str | None = None,
        task: str | None = None,
    ) -> str:
        """Decode an utterance to text.

        ``initial_prompt`` is accepted and ignored: Parakeet has no decoder
        prompt to bias (decode-time hotword boosting is the successor feature,
        future work) — accepting it keeps the daemon's call sites engine-blind.
        ``task="translate"`` is Whisper-only; we log once and transcribe
        verbatim rather than fail a burst.
        """
        if audio.size == 0:
            return ""
        if task == "translate" and not self._warned_translate:
            self._warned_translate = True
            log.warning(
                "task='translate' is Whisper-only — the Parakeet engine "
                "transcribes verbatim instead (set [stt] engine = "
                "\"faster-whisper\" if you need spoken translation)"
            )
        waveform = _to_native_rate(np.asarray(audio, dtype=np.float32), sample_rate)
        return self._extract_text(self._recognize(waveform))

    def transcribe_words(
        self,
        audio: np.ndarray,
        sample_rate: int = 16000,
        initial_prompt: str | None = None,
        task: str | None = None,
    ) -> "tuple[str, list[Word]]":
        """Decode; word timestamps are not provided — returns ``(text, [])``.

        onnx-asr exposes timestamps only through a separate adapter
        (``with_timestamps()``) and only on some models, so we return an empty
        word list, the documented "no per-word data" degradation: every caller
        in ``core/daemon.py`` (prosody, confidence) guards with
        ``if prosody_words`` and simply skips those decorations.
        """
        return (
            self.transcribe(
                audio, sample_rate, initial_prompt=initial_prompt, task=task
            ),
            [],
        )

    def decode_window(self, audio: np.ndarray) -> str:
        """Plain batch decode of the rolling streaming window.

        LocalAgreement (stt/streaming.py) only needs "decode what you have so
        far, fast"; a full-window batch decode is semantically equivalent to
        what the Whisper engine does here.
        """
        return self.transcribe(audio)

    # ---- onnx-asr isolation -------------------------------------------------
    # Kept in small private methods so the third-party surface we touch is
    # explicit, monkeypatchable, and defended in one place each.

    def _load(self):
        # lazy: optional dep (`yazses features enable stt-parakeet`). It ships no type
        # stubs and is absent from a default install, so the checker cannot resolve it
        # — that is expected here rather than a missing dependency.
        import onnx_asr  # type: ignore[import-not-found]

        from yazses.system.hfcache import load_cache_first, offline_requested
        from yazses.system.model_pins import FORMER_REVISIONS

        pinned = PINNED_REVISIONS.get(self._model_name)
        if pinned and not _accepts_revision(onnx_asr.load_model):
            # An onnx-asr older than 0.13 that was installed before the floor moved.
            log.warning(
                "The installed onnx-asr cannot pin a model revision, so a new download "
                "of '%s' takes the newest upstream files. Fix: upgrade onnx-asr to "
                "0.13 or later.",
                self._model_name,
            )
            pinned = None

        # Always named: left out, onnx-asr before 0.13 takes every provider the
        # installed onnxruntime has (a GPU despite `device = "cpu"`), and 0.13 takes
        # ONNX Runtime's CPU default (the CPU despite `device = "cuda"`).
        providers = _providers_for(self._device)

        def _open():
            """The pinned revision; from the cache only, else whatever it already holds.

            "Already holds" is a former pin, newest first, then the default branch. A
            snapshot missing a file fails to load, so the next one is tried.
            """

            def _open_at(revision: dict[str, str]):
                """Preferred precision if the checkpoint publishes it, else default."""
                if self._quantization:
                    try:
                        return onnx_asr.load_model(
                            self._model_name, quantization=self._quantization,
                            providers=providers, **revision
                        )
                    except Exception as exc:
                        # Not every checkpoint publishes quantized weights; precision is
                        # a preference, not a reason to lose the engine.
                        reason = exc
                    else:
                        reason = None
                model = onnx_asr.load_model(
                    self._model_name, providers=providers, **revision
                )
                if self._quantization and reason is not None:
                    # Warned only once the default-precision load has *succeeded*. The
                    # whole of `_open` runs twice when the model is not yet cached (once
                    # against the cache, once online), and on that first pass the int8
                    # attempt fails because the hub is blocked, not because the weights
                    # are missing -- warning there would state something untrue about a
                    # checkpoint that is about to load in int8 perfectly well.
                    log.warning(
                        "Parakeet %s weights unavailable for '%s' (%s) — "
                        "loaded default precision",
                        self._quantization, self._model_name, reason,
                    )
                return model

            if not pinned:
                return _open_at({})
            if not offline_requested():
                # The one pass that may download: the pinned revision and nothing else.
                return _open_at({"revision": pinned})
            # Cache only (`load_cache_first`'s first pass, or the user's own offline
            # setting). A model downloaded before the pin is stored under the branch
            # it came from, not under this commit, and must keep loading as it is.
            for commit in (pinned, *FORMER_REVISIONS.get(_repo_of(self._model_name), ())):
                try:
                    return _open_at({"revision": commit})
                except Exception as exc:
                    log.debug("Parakeet revision %s is not usable from the cache: %s", commit, exc)
            return _open_at({})

        # Cache-first, because `onnx_asr.load_model` exposes no offline switch and the
        # checkpoint is ~600 MB: once it is on disk, loading it must not depend on the
        # hub answering. The *whole* precision decision is wrapped, not each load --
        # wrapping them separately made a missing int8 checkpoint trigger a download
        # attempt for weights that do not exist before falling back.
        # See `system/hfcache.py`.
        return load_cache_first(
            _open, what=f"the Parakeet model '{self._model_name}'"
        )

    def _recognize(self, waveform: np.ndarray):
        try:
            return self._model.recognize(waveform, sample_rate=_NATIVE_SAMPLE_RATE)
        except TypeError:
            # Older onnx-asr adapters without the sample_rate keyword.
            return self._model.recognize(waveform)

    @staticmethod
    def _extract_text(result) -> str:
        """Normalize onnx-asr's result shapes to plain text.

        The default text adapter returns ``str``; other adapters return result
        objects carrying ``.text``; batch calls return lists. Stay liberal so an
        onnx-asr upgrade can't silently break dictation.
        """
        if result is None:
            return ""
        if isinstance(result, str):
            return result.strip()
        if isinstance(result, (list, tuple)):
            return " ".join(
                t for t in (ParakeetEngine._extract_text(r) for r in result) if t
            ).strip()
        text = getattr(result, "text", None)
        if text is not None:
            return str(text).strip()
        return str(result).strip()


def _to_native_rate(audio: np.ndarray, sample_rate: int) -> np.ndarray:
    """Linear-resample to 16 kHz when the daemon captures at another rate.

    The daemon records at 16 kHz by default, so this is a pass-through in
    practice; plain ``np.interp`` is plenty for the odd non-default config and
    avoids adding a resampling dependency.
    """
    if sample_rate == _NATIVE_SAMPLE_RATE or audio.size == 0:
        return audio
    n_out = max(1, int(round(audio.size * _NATIVE_SAMPLE_RATE / float(sample_rate))))
    positions = np.linspace(0.0, audio.size - 1, num=n_out)
    return np.interp(positions, np.arange(audio.size), audio).astype(np.float32)


def _providers_for(device: str) -> list[str]:
    """The ONNX Runtime execution providers for a `[stt] device` value.

    Only "cuda" and "auto" leave the CPU. Both take whatever accelerators the installed
    onnxruntime build offers (CUDA, DirectML, ...), except the Azure provider, which
    exists to call a remote endpoint.
    """
    if device not in ("cuda", "auto"):
        return ["CPUExecutionProvider"]
    import onnxruntime  # lazy: comes with onnx-asr

    providers = [
        p for p in onnxruntime.get_available_providers()
        if p != "AzureExecutionProvider"
    ]
    if device == "cuda" and providers == ["CPUExecutionProvider"]:
        log.warning(
            "[stt] device = \"cuda\" but the installed onnxruntime has no GPU "
            "provider, so Parakeet runs on the CPU. Fix: install a GPU build of "
            "onnxruntime, or set [stt] device = \"cpu\"."
        )
    return providers


def _repo_of(model_name: str) -> str:
    """The Hub repository behind a pinned `[stt] model` name."""
    if "/" in model_name:
        return model_name
    return f"istupakov/{model_name.removeprefix('nemo-')}-onnx"


def _accepts_revision(load_model) -> bool:
    """Whether this onnx-asr's ``load_model`` names a ``revision`` parameter (0.13+)."""
    try:
        return "revision" in inspect.signature(load_model).parameters
    except (TypeError, ValueError):
        return False
