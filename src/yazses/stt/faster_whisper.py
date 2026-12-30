import logging

import numpy as np
from faster_whisper import WhisperModel

from yazses.language.capability import normalise_language
from yazses.postprocess.cjk import glue_word_tokens, join_pieces
from yazses.stt.download import whisper_revision
from yazses.stt.vocabulary import PROMPT_TOKEN_BUDGET

log = logging.getLogger(__name__)


def _load_model(model_name: str, device: str, compute_type: str,
                cpu_threads: int = 0) -> WhisperModel:
    """Load the model from the local cache first, and only then from the network.

    `WhisperModel(name)` defaults to `local_files_only=False`, so faster-whisper asks
    huggingface_hub for the snapshot — and the hub is contacted **even when every file
    is already cached**, to revalidate the revision. On a good connection that is a
    fast round-trip nobody notices. It is the other cases that matter here:

    * It is a network call on the startup path of a program whose headline claim is
      that it does not need the network. The daemon made it on every single start.
    * When that call neither succeeds nor fails — a captive portal, a blackholed
      firewall rule, hub rate-limiting — there is no timeout and no error, so the
      process simply stops at "Loading STT model" forever. Measured on a machine with
      `base.en` fully cached: **>15 minutes and still hanging, ~0% CPU**, against
      **2.3 s** for the identical command with `HF_HUB_OFFLINE=1`.

    A hard failure would have been better than that, and an air-gapped machine — which
    the README names as a target — gets the hard failure and is fine. The pathological
    case is a network that answers slowly or not at all.

    So: try the cache, fall back to downloading. A cached model now loads with no
    network at all, and a missing one is fetched exactly as before. The fallback keeps
    the previous behaviour intact rather than trading one failure mode for another.
    """
    # 0 means "leave it to ctranslate2", which is how it behaved before this
    # existed; only a positive value is passed through.
    extra: dict = {"cpu_threads": int(cpu_threads)} if int(cpu_threads or 0) > 0 else {}
    revision = whisper_revision(model_name)
    if revision:
        extra["revision"] = revision
    try:
        return WhisperModel(
            model_name, device=device, compute_type=compute_type,
            local_files_only=True, **extra,
        )
    except Exception as exc:
        # Distinguish "the file is not here" from "this CPU will not run it". Both
        # arrive as an exception out of the same constructor, and only the first is
        # worth a download: an unsupported `compute_type` fails identically after
        # the fetch, so treating it as a cache miss spent the user's bandwidth to
        # reach the same error by a longer route — and on a firewalled machine the
        # download failed first and buried the real cause under a network one.
        from yazses.stt.errors import (
            ComputeTypeUnsupportedError,
            looks_like_an_unsupported_compute_type,
        )

        if looks_like_an_unsupported_compute_type(exc):
            raise ComputeTypeUnsupportedError(
                model_name, compute_type, device, exc
            ) from exc
        # Not in the cache (or the cache is unusable) — this is the first run, or a
        # newly configured model. Fetch it, which is what the user is waiting for.
        log.info("Model '%s' is not in the local cache; downloading it once.", model_name)

    try:
        return WhisperModel(model_name, device=device, compute_type=compute_type, **extra)
    except Exception as exc:
        # The download is the one step that depends on something outside this
        # machine, so it is the one that fails on a firewalled, proxied or
        # air-gapped box (#310). Raising the raw huggingface_hub error here
        # killed the daemon with a traceback the user could do nothing with;
        # ModelUnavailableError carries the three ways to get the model instead.
        from yazses.stt.errors import (
            ComputeTypeUnsupportedError,
            DeviceUnavailableError,
            ModelUnavailableError,
            looks_like_a_device_failure,
            looks_like_an_unsupported_compute_type,
        )

        if looks_like_an_unsupported_compute_type(exc):
            raise ComputeTypeUnsupportedError(
                model_name, compute_type, device, exc
            ) from exc
        # A non-CPU device that would not start is not a missing model; say which
        # device and why. Same exception family, so the daemon holds in ERROR as before.
        if looks_like_a_device_failure(exc, device):
            raise DeviceUnavailableError(model_name, device, exc) from exc
        raise ModelUnavailableError(model_name, exc) from exc


class FasterWhisperEngine:
    # Class-level default so a partially constructed engine (tests build one via
    # __new__ to exercise the streaming seam without loading a model) still has a
    # well-defined language instead of raising AttributeError mid-decode.
    _language: str = "en"
    #: Same reason as `_language`: a partially constructed engine still decodes.
    _beam_size: int = 0
    #: Same reason again. `True` is faster-whisper's own default, so a partially
    #: constructed engine decodes exactly as one built through `__init__` would.
    _condition_on_previous_text: bool = True
    #: The last prompt we warned about, so an over-long vocabulary is reported once
    #: rather than on every burst. Class-level for the same reason as the above.
    _prompt_warned: str = ""
    #: What this engine is and which checkpoint it loaded, for `yazses status` (#644):
    #: a status that echoes `[stt] model` names a Parakeet checkpoint while this
    #: engine decodes as the fallback. Class-level so a partial engine still answers.
    engine_name: str = "faster-whisper"
    model_name: str = ""
    #: The language of the newest decode: detected when `[stt] language` is empty. The
    #: disfluency filter reads it, so German "er" survives under auto-detection.
    last_language: str = ""

    def __init__(
        self,
        model_name: str = "tiny.en",
        device: str = "cpu",
        compute_type: str = "int8",
        language: str = "en",
        cpu_threads: int = 0,
        beam_size: int = 0,
        condition_on_previous_text: bool = True,
    ) -> None:
        log.info("Loading STT model '%s' on %s (%s)...", model_name, device, compute_type)
        self._model = _load_model(model_name, device, compute_type, cpu_threads)
        self.model_name = model_name
        # `[stt] language`; "" means auto-detect, expressed to faster-whisper by
        # omitting the kwarg entirely (passing language=None means the same thing
        # but relies on an undocumented default — omission is the explicit form).
        # Folded the way `language/capability.py` folds it before judging the pairing:
        # "fa-IR" passed that check as "fa" and then reached faster-whisper's tokenizer
        # raw, which raises ValueError at the first decode.
        self._language = normalise_language(language)
        # 0 means "say nothing and let faster-whisper choose", which is not the
        # same as passing its current default explicitly — the default is theirs
        # to change, and pinning it here would silently freeze it at 5.
        self._beam_size = int(beam_size or 0)
        # `[stt] condition_on_previous_text`. Unlike `beam_size`, the falsy value is
        # meaningful here — `False` *is* the request — so it cannot be expressed by
        # omission, and the kwarg is always passed. Passing True explicitly matches
        # faster-whisper's current default, so the shipped path is unchanged.
        self._condition_on_previous_text = bool(condition_on_previous_text)
        log.info("Model loaded.")

    def _decode_kwargs(self, task: str | None) -> dict:
        """Language/task kwargs shared by every decode path.

        ``task="translate"`` (ADR-v2-014, X→English) must auto-detect the source,
        so it never carries a language. Otherwise pin `[stt] language`, or omit it
        when the user asked for auto-detection.

        Every decode path goes through here — `transcribe`, `transcribe_words` and
        the streaming `decode_window`. That is not tidiness: `[stt] language` was a
        documented key that did nothing for a year because three call sites each
        hardcoded ``language="en"``, and `condition_on_previous_text` would fail the
        same way. A setting that reaches one of three decode paths is worse than one
        that reaches none, because it appears to work.

        `condition_on_previous_text` is sent only when the user turned it off. The
        default is faster-whisper's own, and pinning a library default explicitly
        freezes it at whatever it happens to be today — the reason `beam_size = 0`
        means "say nothing" rather than "say 5".
        """
        kwargs: dict = {"task": "translate"} if task == "translate" else (
            {"language": self._language} if self._language else {}
        )
        if self._beam_size > 0:
            kwargs["beam_size"] = self._beam_size
        if not self._condition_on_previous_text:
            kwargs["condition_on_previous_text"] = False
        return kwargs


    def _prompt_kwargs(self, initial_prompt: str | None) -> dict:
        """The ``initial_prompt`` kwarg, and a warning when it will not fit.

        faster-whisper does not reject a long prompt and does not say anything about
        it: `get_prompt` keeps ``previous_tokens[-(max_length // 2 - 1):]``, so the
        **front** is dropped, mid-word, in silence. `stt/vocabulary.py` puts the
        built-in phrase last so that it survives; nothing can make the user's own
        vocabulary survive except being told it is too long, because only they can
        decide which terms matter.

        Never raises, and never blocks a decode: a prompt that cannot be counted is
        passed through exactly as before.
        """
        if not initial_prompt:
            return {}
        if initial_prompt != self._prompt_warned:
            try:
                tokenizer = getattr(self._model, "hf_tokenizer", None)
                count = (
                    len(tokenizer.encode(" " + initial_prompt.strip(),
                                         add_special_tokens=False).ids)
                    if tokenizer is not None
                    else 0
                )
                if count > PROMPT_TOKEN_BUDGET:
                    log.warning(
                        "The STT prompt is %d tokens; Whisper keeps only the last %d, "
                        "so the first %d are dropped before decoding and prime nothing. "
                        "Shorten [stt] initial_prompt or remove entries with "
                        "`yazses vocab remove`.",
                        count, PROMPT_TOKEN_BUDGET, count - PROMPT_TOKEN_BUDGET,
                    )
            except Exception:  # noqa: BLE001 - a warning must never break a decode
                log.debug("Could not measure the STT prompt length.", exc_info=True)
            self._prompt_warned = initial_prompt
        return {"initial_prompt": initial_prompt}

    def _note_language(self, info) -> None:
        language = getattr(info, "language", None)
        self.last_language = language if isinstance(language, str) else ""

    def transcribe(
        self,
        audio: np.ndarray,
        sample_rate: int = 16000,
        initial_prompt: str | None = None,
        task: str | None = None,
    ) -> str:
        if audio.size == 0:
            return ""
        kwargs: dict = self._decode_kwargs(task)
        kwargs.update(self._prompt_kwargs(initial_prompt))
        segments, info = self._model.transcribe(audio, **kwargs)
        self._note_language(info)
        # Script-aware: a Mandarin decode split into two segments must not come back
        # with a space at the seam (#501 F5). Byte-identical to `" ".join` for any
        # text without CJK.
        return join_pieces([seg.text.strip() for seg in segments]).strip()

    def transcribe_words(
        self,
        audio: np.ndarray,
        sample_rate: int = 16000,
        initial_prompt: str | None = None,
        task: str | None = None,
    ) -> "tuple[str, list]":
        """Transcribe with per-word timestamps for Prosody Ink (spec-prosody-ink).

        Returns ``(text, words)`` where ``words`` is a list of
        :class:`yazses.postprocess.prosody.Word`. Used only on the batch path when
        ``[prosody] enabled`` — the small ``word_timestamps=True`` decode cost is
        not paid by non-prosody users (who keep the :meth:`transcribe` fast path).
        Degrades to an empty word list if the model yields no per-word data.
        """
        from yazses.postprocess.prosody import Word

        if audio.size == 0:
            return "", []
        kwargs: dict = {"word_timestamps": True}
        kwargs.update(self._decode_kwargs(task))
        kwargs.update(self._prompt_kwargs(initial_prompt))
        segments, info = self._model.transcribe(audio, **kwargs)
        self._note_language(info)
        unspaced = _decoded_unspaced(info, getattr(self, "_language", ""))
        texts: list[str] = []
        words: list[Word] = []
        for seg in segments:
            texts.append(seg.text.strip())
            seg_words = list(getattr(seg, "words", None) or [])
            if unspaced:
                words.extend(_glued_words(seg_words, Word))
                continue
            for w in seg_words:
                words.append(Word(
                    text=w.word.strip(),
                    start=float(w.start),
                    end=float(w.end),
                    probability=float(getattr(w, "probability", 0.0) or 0.0),
                ))
        return join_pieces(texts).strip(), words

    def decode_window(self, audio: np.ndarray) -> str:
        """Plain fast decode of a rolling streaming window (LocalAgreement, ADR-002).

        The single seam ``stt.streaming.StreamingEngine`` drives, so streaming
        never reaches into the private ``_model`` (which other engines don't
        have). No prompt, no word timestamps — exactly the decode the streaming
        loop has always done — but honouring `[stt] language` so a non-English
        user's rolling window isn't forced through English.
        """
        segments, info = self._model.transcribe(audio, **self._decode_kwargs(None))
        self._note_language(info)
        return join_pieces([s.text.strip() for s in segments]).strip()


#: Languages faster-whisper splits into word tokens on code-point boundaries rather than
#: on spaces (``Tokenizer.split_to_word_tokens``, faster-whisper 1.2.1). Mirrored here
#: so the glue below runs for exactly the decodes whose word tokens need it.
_UNSPACED_DECODE_LANGUAGES = frozenset({"zh", "ja", "th", "lo", "my", "yue"})


def _decoded_unspaced(info, configured: str) -> bool:
    """True when this decode's word tokens were split without regard to spaces.

    The language faster-whisper actually decoded in is ``info.language`` -- the
    detected one when ``[stt] language`` is unset -- and that is the one its tokenizer
    used. A fake model in tests may return no ``info``; the configured language is then
    the best answer available.
    """
    lang = getattr(info, "language", None)
    if not isinstance(lang, str) or not lang:
        lang = configured or ""
    return lang.strip().lower() in _UNSPACED_DECODE_LANGUAGES


def _glued_words(seg_words, word_cls):
    """Regroup one segment's raw word tokens (see ``cjk.glue_word_tokens``).

    A Latin word or number decoded in BPE pieces inside Mandarin comes back whole,
    spanning its first piece's start to its last piece's end, with the lowest piece
    probability (the group is only as certain as its least certain piece).
    """
    raws = [str(getattr(w, "word", "") or "") for w in seg_words]
    out = []
    for group in glue_word_tokens(raws):
        first, last = seg_words[group[0]], seg_words[group[-1]]
        out.append(word_cls(
            text="".join(raws[i].strip() for i in group),
            start=float(first.start),
            end=float(last.end),
            probability=min(
                float(getattr(seg_words[i], "probability", 0.0) or 0.0) for i in group
            ),
        ))
    return out
