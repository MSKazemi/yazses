"""Turn the captured corpus into concrete, reviewable tuning proposals.

Nothing here changes config on its own. :func:`analyze` reads events and emits a
list of :class:`Proposal`s; the CLI prints them and only applies the ones the
user approves (``yazses tune --apply``). Every proposal is backed by counted
evidence from real events, never a guess.
"""
from __future__ import annotations

import logging
import re
from collections import Counter
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Callable

from yazses.config import Config
from yazses.learning.store import CorpusStore, EventRecord
from yazses.system.private_files import private_dir, replace_private_text

log = logging.getLogger(__name__)

# Thresholds governing when a signal is strong enough to surface a proposal.
_MODEL_DISTANCE_TRIGGER = 0.15   # mean word-error vs bigger model to suggest upgrade
_VOCAB_MIN_OCCURRENCES = 2       # term must be missed in >= this many events
_FILLER_MIN_OCCURRENCES = 2
_SMALL_MODELS = ("tiny.en", "tiny", "base.en", "base")
# Letters of any script. The ASCII-only class this replaces cut "Müller" into "m" and
# "ller", which `tune` then offered as vocabulary. The extra ranges are vowel signs and
# other combining marks, plus ZWNJ: `\w` excludes them, so they would split a word.
_LETTER = r"[^\W\d_]"
_MARKS = "\u0300-\u036f\u0591-\u05c7\u064b-\u065f\u0670\u0900-\u0963\u0981-\u09fe\u200c"
_WORD_RE = re.compile(rf"{_LETTER}(?:{_LETTER}|[{_MARKS}'-])*")


@dataclass
class Proposal:
    kind: str                     # vad_threshold | model | vocabulary | disfluency | few_shots
    title: str
    detail: str
    evidence: int                 # number of supporting events
    target: str = "config"        # "config" or "few_shots"
    section: str | None = None    # config.toml section
    key: str | None = None
    value: object = None          # proposed value (number/string/list)
    examples: list[str] = field(default_factory=list)  # for few_shots target
    # Held-out validation (ADR-014): corroborating events from a recent slice the
    # proposal was NOT derived from. ``None`` = not evaluated (corpus too small).
    holdout_support: int | None = None
    holdout_size: int = 0

    @property
    def status(self) -> str:
        """How well held-out data corroborates this proposal, for `yazses tune`.

        This used to answer with a verdict -- "validated" whenever support was **> 0**.
        On a real corpus the model-upgrade proposal came back as

            validated (9/238 held-out)

        while a vocabulary proposal built from 44 events read "unverified". Nine out of
        238 is under four percent, and one out of 238 would have earned the same word.
        The label was doing work the number should do, and it does it in the direction
        that matters least: "validated" invites applying a config change.

        So the verdict is gone and the rate is stated instead. A reader can tell 4% from
        80% without being told which one counts, and no threshold had to be invented to
        separate them -- picking one would have been a guess dressed as a standard.

        The zero case keeps its plain words: no corroboration at all is a real
        distinction, not a small number.
        """
        if self.holdout_support is None:
            return "unvalidated (corpus too small to hold out)"
        if self.holdout_size == 0:
            return "unvalidated (no distinct held-out data)"
        if self.holdout_support > 0:
            share = 100.0 * self.holdout_support / self.holdout_size
            # "1 of 238 (0%)" reads as a contradiction, and a reader is entitled to
            # assume a displayed zero means zero. Support is non-zero here by the
            # branch, so the rate is floored rather than rounded through it.
            pct = f"{round(share)}%" if round(share) >= 1 else "<1%"
            return (
                f"corroborated by {self.holdout_support} of {self.holdout_size} "
                f"held-out events ({pct})"
            )
        return "unverified — no held-out corroboration"


# --------------------------------------------------------------------------
# Text distance
# --------------------------------------------------------------------------

def _tokens(text: str) -> list[str]:
    return _WORD_RE.findall(text.lower().replace("\u2019", "'"))


def word_distance(a: str, b: str) -> float:
    """Word-level Levenshtein distance normalized to [0, 1].

    0.0 = identical word sequences; 1.0 = completely different.
    """
    wa, wb = _tokens(a), _tokens(b)
    if not wa and not wb:
        return 0.0
    if not wa or not wb:
        return 1.0
    prev = list(range(len(wb) + 1))
    for i, ta in enumerate(wa, 1):
        cur = [i]
        for j, tb in enumerate(wb, 1):
            cost = 0 if ta == tb else 1
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + cost))
        prev = cur
    return prev[-1] / max(len(wa), len(wb))


# --------------------------------------------------------------------------
# Re-transcription (offline pseudo-ground-truth)
# --------------------------------------------------------------------------

TranscribeFn = Callable[["object", int], str]


def retranscribe(
    store: CorpusStore,
    transcribe_fn: TranscribeFn,
    limit: int | None = None,
    progress: "Callable[[int, int], None] | None" = None,
) -> int:
    """Re-run captured audio through a (larger) model, storing distance vs raw.

    ``transcribe_fn(audio, sample_rate) -> str`` is injected so tests need no
    real model. Only events that have audio and no prior re-transcription are
    processed. Returns the number of events updated.

    ``progress(done, total)`` is called once with ``(0, total)`` before any audio
    is touched and again after each clip. This is the slow step of `yazses tune`
    by a wide margin -- thousands of clips through a larger model on CPU -- and it
    used to report nothing until it finished, so a real corpus looked like a hang.
    The candidates are known from metadata alone, so the total costs nothing.

    ``limit`` bounds the run to the **most recent** N clips, and the direction is the
    whole point. `store.events()` is `ORDER BY id`, i.e. oldest first, so taking the
    first N would hand back the least relevant half of the corpus: tuning exists to
    improve what dictation does *now*, and the recent clips are the ones recorded with
    the model, microphone, threshold and vocabulary currently in use. A month-old clip
    from a since-replaced setup proposes fixes for a problem the user no longer has.

    That direction is probably why this parameter sat unused. It was written and never
    called by anything, so a caller wiring it as-is would have shipped a switch that
    quietly returns the wrong half.
    """
    candidates = [r for r in store.events() if r.has_audio and not r.retx_text]
    if limit is not None and limit >= 0:
        candidates = candidates[-limit:] if limit else []
    total = len(candidates)
    if progress is not None:
        progress(0, total)
    updated = 0
    for rec in candidates:
        if limit is not None and updated >= limit:
            break
        try:
            loaded = store.load_audio(rec.id)
        except Exception:
            # A clip cut short by a crash or power loss fails to decrypt.
            log.warning("Unreadable audio clip for event %d", rec.id, exc_info=True)
            continue
        if loaded is None:
            continue
        audio, sr = loaded
        try:
            text = transcribe_fn(audio, sr)
        except Exception:
            log.warning("Re-transcription failed for event %d", rec.id, exc_info=True)
            continue
        store.set_retx(rec.id, text, word_distance(rec.raw_text, text))
        updated += 1
        if progress is not None:
            progress(updated, total)
    return updated


# --------------------------------------------------------------------------
# Analysis
# --------------------------------------------------------------------------

# Two consecutive utterances this far apart (seconds) are unrelated, not a redo.
_EDIT_WINDOW_S = 45.0
# Character-level normalized distance at/below which the follow-up looks like a
# re-dictation/correction of the previous utterance (small edit = homophone or
# typo fix like "cubernetes" → "kubernetes"; a different command edits far more).
_REDICTATION_MAX_CHAR_DISTANCE = 0.35


def _event_text(e: EventRecord) -> str:
    """The most representative text for an event (post-filter, else earlier stages)."""
    return e.filtered_text or e.final_text or e.cleaned_text or e.raw_text


def _char_distance(a: str, b: str) -> float:
    """Character-level Levenshtein distance, normalized to [0, 1] (case-insensitive)."""
    a, b = a.lower().strip(), b.lower().strip()
    if not a and not b:
        return 0.0
    if not a or not b:
        return 1.0
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cost = 0 if ca == cb else 1
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + cost))
        prev = cur
    return prev[-1] / max(len(a), len(b))


def compute_edit_signals(events: list[EventRecord], config: Config) -> dict[int, float]:
    """Infer that event N was a misrecognition from event N+1 (passive heuristic).

    Two cues, no keystroke capture: (1) the next utterance opens with a
    self-correction trigger ("scratch that", "no wait", …); (2) the next
    utterance closely repeats this one within a short window (a re-dictation).
    Returns ``{event_id: signal_strength in (0, 1]}``.
    """
    triggers = [t.lower() for t in config.filters.disfluency.self_correction_triggers]
    signals: dict[int, float] = {}
    for a, b in zip(events, events[1:]):
        a_text, b_text = _event_text(a), _event_text(b)
        if not a_text.strip() or (b.ts - a.ts) > _EDIT_WINDOW_S:
            continue
        b_lower = b_text.lower().strip()
        if any(b_lower.startswith(t) for t in triggers):
            signals[a.id] = 1.0
            continue
        dist = _char_distance(a_text, b_text)
        if 0.0 < dist <= _REDICTATION_MAX_CHAR_DISTANCE:
            signals[a.id] = round(1.0 - dist, 3)
    return signals


def _augment_with_inferred_corrections(
    events: list[EventRecord], config: Config
) -> list[EventRecord]:
    """Attach inferred correction text + edit_signal so a re-dictation feeds the
    same proposals an explicit `mark-wrong` correction would."""
    signals = compute_edit_signals(events, config)
    if not signals:
        return events
    out: list[EventRecord] = []
    for i, e in enumerate(events):
        sig = signals.get(e.id)
        if not sig:
            out.append(e)
            continue
        correction = e.correction_text
        # Only a near-repeat is a corrected version of this utterance. A follow-up that
        # merely opens with "scratch that" can say something else entirely, and every
        # word missing from it would read as one the user deleted: a filler candidate.
        if (
            not correction
            and i + 1 < len(events)
            and _char_distance(_event_text(e), _event_text(events[i + 1]))
            <= _REDICTATION_MAX_CHAR_DISTANCE
        ):
            correction = _event_text(events[i + 1])
        out.append(replace(e, edit_signal=sig, correction_text=correction))
    return out


def analyze(events: list[EventRecord], config: Config) -> list[Proposal]:
    """Produce ranked tuning proposals from captured events."""
    events = _augment_with_inferred_corrections(events, config)
    proposals: list[Proposal] = []
    p = _propose_vad(events, config)
    if p:
        proposals.append(p)
    p = _propose_model(events, config)
    if p:
        proposals.append(p)
    p = _propose_vocabulary(events, config)
    if p:
        proposals.append(p)
    p = _propose_disfluency(events, config)
    if p:
        proposals.append(p)
    p = _propose_few_shots(events, config)
    if p:
        proposals.append(p)
    # Strongest evidence first.
    proposals.sort(key=lambda x: x.evidence, reverse=True)
    return proposals


# --------------------------------------------------------------------------
# Held-out validation (ADR-014)
# --------------------------------------------------------------------------

# Defaults: hold out the most recent fifth of the corpus, but only once there
# are enough events that removing a slice still leaves a usable fit set.
_DEFAULT_HOLDOUT_FRACTION = 0.2
_DEFAULT_MIN_CORPUS = 20


def _norm(text: str) -> str:
    return " ".join(_tokens(text))


def _holdout_support(proposal: Proposal, holdout: list[EventRecord], config: Config) -> int:
    """Count held-out events that independently corroborate *proposal*.

    Re-applies the same signal that produced the proposal to events it was never
    derived from. A high count means the change reflects a stable pattern, not an
    artefact of the data it was fit to.
    """
    if proposal.kind == "vocabulary":
        new_terms = set(_tokens(str(proposal.value))) - _primed_terms(config)
        n = 0
        for e in holdout:
            better = _corrected_text(e)
            if not better:
                continue
            raw = set(_tokens(e.raw_text))
            bt = set(_tokens(better))
            if any(t in bt and t not in raw for t in new_terms):
                n += 1
        return n
    if proposal.kind == "model":
        return sum(
            1 for e in holdout
            if e.retx_distance is not None and e.retx_distance >= _MODEL_DISTANCE_TRIGGER
        )
    if proposal.kind == "vad_threshold":
        return sum(1 for e in holdout if e.discard_reason == "silent" and e.level)
    if proposal.kind == "disfluency":
        existing = {w.lower() for w in config.filters.disfluency.filler_words}
        proposed = proposal.value if isinstance(proposal.value, (list, tuple)) else []
        new_fillers = {str(w).lower() for w in proposed} - existing
        n = 0
        for e in holdout:
            flagged = e.wrong_flag or (e.edit_signal or 0) > 0
            if not (flagged and e.correction_text):
                continue
            corrected = set(_tokens(e.correction_text))
            if any(tok in new_fillers and tok not in corrected for tok in _tokens(e.raw_text)):
                n += 1
        return n
    if proposal.kind == "few_shots":
        return sum(
            1 for e in holdout
            if e.wrong_flag and e.intent_type and e.intent_type != "dictate" and e.raw_text
        )
    return 0


def analyze_validated(
    events: list[EventRecord],
    config: Config,
    *,
    holdout_fraction: float = _DEFAULT_HOLDOUT_FRACTION,
    min_corpus: int = _DEFAULT_MIN_CORPUS,
) -> list[Proposal]:
    """Like :func:`analyze`, but each proposal is checked on held-out events.

    The corpus is ordered by time; the most recent ``holdout_fraction`` becomes a
    held-out set, proposals are generated from the older remainder, and each is
    re-scored on the held-out events it never saw (``Proposal.holdout_support`` /
    ``holdout_size``). Below ``min_corpus`` events there is too little data to
    split, so proposals are produced from the full set and left ``holdout_support
    = None`` (status: "unvalidated"). See ADR-014.
    """
    events = list(events)
    if len(events) < min_corpus:
        # Too small to hold out; surface proposals but mark them unvalidated.
        return analyze(events, config)

    ordered = sorted(events, key=lambda e: e.ts)
    k = max(1, int(len(ordered) * holdout_fraction))
    fit, holdout = ordered[:-k], ordered[-k:]

    # Leakage guard: a held-out event whose text duplicates a fit event would
    # corroborate trivially — drop it so the split stays honest.
    fit_texts = {_norm(_event_text(e)) for e in fit}
    holdout = [e for e in holdout if _norm(_event_text(e)) not in fit_texts]

    proposals = analyze(fit, config)
    for p in proposals:
        p.holdout_size = len(holdout)
        p.holdout_support = _holdout_support(p, holdout, config)

    # Corroborated proposals first, then by raw evidence.
    proposals.sort(key=lambda p: (p.holdout_support or 0, p.evidence), reverse=True)
    return proposals


def _propose_vad(events: list[EventRecord], config: Config) -> Proposal | None:
    silent_levels = [e.level for e in events if e.discard_reason == "silent" and e.level]
    if not silent_levels:
        return None
    current = config.accessibility.vad_threshold
    # Drop just below the loudest clip we wrongly discarded, with a little
    # headroom, but never below the noise floor. Only worth proposing if it
    # would actually let those clips through.
    recommended = round(max(0.002, max(silent_levels) * 0.9), 4)
    if recommended >= current:
        return None
    accepted = [e.level for e in events if e.injected and e.level]
    accepted_note = (
        f" Quietest accepted speech was {min(accepted):.4f}."
        if accepted else ""
    )
    return Proposal(
        kind="vad_threshold",
        title="Lower the VAD threshold",
        detail=(
            f"{len(silent_levels)} clip(s) were discarded as silent (up to level "
            f"{max(silent_levels):.4f}).{accepted_note} If those were real speech, "
            f"lowering vad_threshold {current} → {recommended} would capture them. "
            "Review — too low and room noise triggers spurious transcripts."
        ),
        evidence=len(silent_levels),
        section="accessibility",
        key="vad_threshold",
        value=recommended,
    )


def _propose_model(events: list[EventRecord], config: Config) -> Proposal | None:
    # A clip discarded with no transcript (silence, a tap) has nothing to compare: any
    # words the larger model hears in it score 1.0 and argue for an upgrade on noise.
    scored = [
        e.retx_distance for e in events
        if e.retx_distance is not None and not (e.discard_reason and not e.raw_text)
    ]
    if len(scored) < 3:
        return None
    mean_dist = sum(scored) / len(scored)
    if mean_dist < _MODEL_DISTANCE_TRIGGER or config.stt.model not in _SMALL_MODELS:
        return None
    target_model = config.learning.tune_model or "small.en"
    return Proposal(
        kind="model",
        title="Upgrade the STT model",
        detail=(
            f"A larger model disagreed with '{config.stt.model}' on "
            f"{mean_dist:.0%} of words across {len(scored)} clip(s). Switching to "
            f"'{target_model}' should improve accuracy (at higher CPU cost)."
        ),
        evidence=len(scored),
        section="stt",
        key="model",
        value=target_model,
    )


def _better_text(e: EventRecord) -> str:
    """The most trustworthy 'correct' text for an event, if any."""
    if e.correction_text:
        return e.correction_text
    if e.retx_text and e.retx_distance and e.retx_distance > 0:
        return e.retx_text
    return ""


def _corrected_text(e: EventRecord) -> str:
    """The *human* correction for an event, or "" -- never a model's re-transcription.

    Distinct from :func:`_better_text` on purpose, and the distinction is the whole
    point for spelling. A re-transcription is a bigger Whisper's guess, and
    ``initial_prompt`` priming exists precisely for words Whisper *cannot spell* --
    so sourcing the spelling from Whisper is circular, and it fails in the one place
    it is most needed: on coined words.

    Measured on a real 1646-event corpus (2026-08-23): every one of the 21 terms the
    vocabulary proposal offered came from ``retx_text`` and none from a correction,
    including ``yasas`` -- a fifth variant of the exact mis-hearing that
    ``stt/vocabulary.py`` documents for this app's own name ("yes ses", "yaz says",
    "yacht says", ...). Applying it would have primed the decoder toward the broken
    spelling that the built-in prompt exists to prevent, alongside ``snapp``,
    ``cube`` and a ``free``/``lance`` split of "freelance".

    :func:`_propose_disfluency` already draws this same line, for the same reason.
    """
    return e.correction_text or ""


def _primed_terms(config: Config) -> set[str]:
    """Every term already in the *effective* ``initial_prompt``.

    Reads the merged prompt, not the configured one: ``stt/vocabulary.py`` always
    prepends the built-in app-name phrase, so a proposer that consults only
    ``[stt] initial_prompt`` cannot see it and will offer a term that is already
    primed. The daemon composes the same way in ``_effective_initial_prompt``.
    """
    from yazses.stt.vocabulary import merge_initial_prompt

    return set(_tokens(merge_initial_prompt(config.stt.initial_prompt, language=config.stt.language) or ""))


#: Function words that are never worth priming. Whisper's language model already knows
#: them perfectly; `initial_prompt` is a *bounded* budget (the decoder sees only the last
#: ~224 tokens), so every stopword in it displaces a term that would actually have helped.
#:
#: Mined from a real corpus, the top proposal was:
#:     for you thanks watching these cube assess within aspects can needed yasas grom
#:     two both and referees finished one etc why
#: Eleven of those twenty-one are function words. The miner's rule -- "in the correction,
#: absent from the live transcript" -- catches them because ordinary rephrasing changes
#: which function words appear, not because the model cannot hear them.
#:
#: Only words longer than two characters are listed: the caller already drops the rest.
_VOCAB_STOPWORDS = frozenset("""
    the and for you are was were his her she him they them their there here that this
    these those with from have has had been being not but all any can could would should
    will shall may might must one two three both each other some such only own same than
    too very just now then when where why how what who whom which while about into over
    under again more most many much few own our your its out off down between through
    during before after above below because until against among upon also does did
    within without done
    got get make made take took come came goes went say said see saw know knew think
    thought want wanted need needed like well back even still way things thing lot etc
""".split())


def _worth_priming(token: str) -> bool:
    """Is this a term whose spelling Whisper genuinely needs priming for?

    Two rejections, and the second matters more than the first. A stopword wastes prompt
    budget. A word drawn from Whisper's own silence hallucination *actively harms*: the
    live clip decoded to "Thanks for watching", the re-dictation did not contain those
    words, so the miner reads them as vocabulary the model keeps missing -- and priming
    them biases the decoder toward the exact phrase `postprocess/hallucination.py`
    exists to delete.
    """
    from yazses.postprocess.hallucination import ghost_words

    return token not in _VOCAB_STOPWORDS and token not in ghost_words()


def _propose_vocabulary(events: list[EventRecord], config: Config) -> Proposal | None:
    # Words present in the user's own correction but missing from what the live model
    # produced — i.e. terms it consistently fails to hear. A model re-transcription is
    # deliberately not accepted here; see _corrected_text.
    missed: Counter[str] = Counter()
    spellings: dict[str, Counter[str]] = {}
    existing = _primed_terms(config)
    for e in events:
        better = _corrected_text(e)
        if not better:
            continue
        raw_tokens = set(_tokens(e.raw_text))
        # Count lowercased, but keep how the user wrote it: the prompt is a spelling hint.
        for word in _WORD_RE.findall(better.replace("\u2019", "'")):
            tok = word.lower()
            if (
                tok not in raw_tokens
                and tok not in existing
                and len(tok) > 2
                and _worth_priming(tok)
            ):
                missed[tok] += 1
                spellings.setdefault(tok, Counter())[word] += 1
    kept = [w for w, n in missed.most_common() if n >= _VOCAB_MIN_OCCURRENCES]
    terms = [spellings[w].most_common(1)[0][0] for w in kept]
    if not terms:
        return None
    combined = " ".join(filter(None, [config.stt.initial_prompt, " ".join(terms)]))
    return Proposal(
        kind="vocabulary",
        title="Add vocabulary to the Whisper prompt",
        detail=(
            f"{len(terms)} term(s) were repeatedly mis-transcribed and corrected by you: "
            f"{', '.join(terms)}. Priming them via initial_prompt helps Whisper "
            "spell them right."
        ),
        evidence=sum(missed[w] for w in kept),
        section="stt",
        key="initial_prompt",
        value=combined,
    )


def _could_be_a_filler(word: str) -> bool:
    """Is this a word a person might actually be filtering out as a filler? Pure.

    Correcting a dictation removes ordinary words all the time -- "send **this** to Bob"
    corrected to "send **that** to Bob" makes "this" look like a removed word. Twice, and
    it was proposed as a filler; applying that makes the disfluency filter DELETE the word
    "this" from every future dictation. Taken from a real corpus, the proposal was
    `okay, this, one`.

    That is the most destructive thing `yazses tune --apply` can write, so it is the one
    proposal that should not be discoverable by frequency alone.

    An ordinary function word is refused **unless** it is one a filler is plausibly drawn
    from -- "well" is both, and blocking it outright would stop a genuine filler being
    found. The two lists it consults already exist and are used elsewhere, so nothing new
    is introduced here to drift.
    """
    from yazses.stt.filters.disfluency import PLAUSIBLE_FILLERS

    low = word.lower()
    if low in PLAUSIBLE_FILLERS:
        return True
    # The stopword list is English, so it cannot vouch for a word in another script.
    return low.isascii() and low not in _VOCAB_STOPWORDS


def _propose_disfluency(events: list[EventRecord], config: Config) -> Proposal | None:
    # Words the user's correction removed from a wrong event — candidate fillers.
    existing = {w.lower() for w in config.filters.disfluency.filler_words}
    removed: Counter[str] = Counter()
    for e in events:
        # Explicit mark-wrong, or an inferred re-dictation correction (signal a).
        flagged = e.wrong_flag or (e.edit_signal or 0) > 0
        if not (flagged and e.correction_text):
            continue
        corrected = set(_tokens(e.correction_text))
        for tok in _tokens(e.raw_text):
            if tok not in corrected and tok not in existing:
                removed[tok] += 1
    candidates = [
        w for w, n in removed.most_common()
        if n >= _FILLER_MIN_OCCURRENCES and _could_be_a_filler(w)
    ]
    if not candidates:
        return None
    new_list = list(config.filters.disfluency.filler_words) + candidates
    return Proposal(
        kind="disfluency",
        title="Add filler words to the disfluency filter",
        detail=(
            f"These word(s) were removed in your corrections across multiple "
            f"events and look like fillers: {', '.join(candidates)}. Review before "
            "applying — adding a real word here would wrongly strip it."
        ),
        evidence=sum(removed[c] for c in candidates),
        section="filters.disfluency",
        key="filler_words",
        value=new_list,
    )


def _propose_few_shots(events: list[EventRecord], config: Config) -> Proposal | None:
    # False-positive commands: a command fired but the user flagged it wrong.
    # Teach the SLM these utterances are plain dictation.
    # Only the Tier 2 router reads them: without one, do not copy dictated text into a
    # plain file that nothing uses.
    if not config.commands.slm_model_path.strip():
        return None
    examples: list[str] = []
    for e in events:
        if e.wrong_flag and e.intent_type and e.intent_type != "dictate" and e.raw_text:
            examples.append(
                f'"{e.raw_text}" -> '
                '{"intent": "dictate", "action": "inject", "args": {}, "confidence": 0.95}'
            )
    if not examples:
        return None
    return Proposal(
        kind="few_shots",
        title="Add SLM few-shot examples for misfired commands",
        detail=(
            f"{len(examples)} utterance(s) were wrongly classified as commands. "
            "Adding them as dictation few-shots makes the SLM router less trigger-happy."
        ),
        evidence=len(examples),
        target="few_shots",
        examples=examples,
    )


# --------------------------------------------------------------------------
# Applying proposals
# --------------------------------------------------------------------------

def toml_literal(value: object) -> str:
    """Render a Python value as a TOML scalar/array literal."""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return repr(value)
    if isinstance(value, str):
        return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'
    if isinstance(value, (list, tuple)):
        return "[" + ", ".join(toml_literal(v) for v in value) + "]"
    raise TypeError(f"unsupported TOML value: {value!r}")


def set_toml_key(path: Path, section: str, key: str, value: object) -> str:
    """Set ``[section] key = value`` in a TOML file, preserving comments.

    Delegates to :func:`yazses.system.configedit.set_config_key`, which bounds its edit
    to the named section. This used to be a second implementation that substituted the
    key ANYWHERE in the file, with no section scope and no ``count`` -- so approving
    `tune`'s top proposal, "Upgrade the STT model" (`[stt] model`), also rewrote
    ``[meeting] model``, because both sections carry a key called ``model``. The user
    approved one change and got two, in a feature they were not looking at.

    Two writers, and each had what the other lacked: this one rendered arrays correctly
    and could not scope a section; the other scoped the section and rendered a list as a
    quoted Python repr. Now there is one, and it does both.
    """
    from yazses.system.configedit import set_config_key

    return set_config_key(path, section, key, value)

def apply_proposal(proposal: Proposal, config_path: Path, few_shots_path: Path) -> str:
    """Apply an approved proposal to disk and return a description."""
    if proposal.target == "few_shots":
        private_dir(few_shots_path.parent)
        existing = few_shots_path.read_text(encoding="utf-8") if few_shots_path.exists() else (
            "# YazSes SLM few-shot examples (auto-proposed by `yazses tune`).\n"
            "# One example per line, in the SLM router's classification format.\n"
        )
        # The same events are proposed again by the next run; do not append them twice.
        seen = {ln.strip() for ln in existing.splitlines()}
        new = []
        for example in proposal.examples:
            line = " ".join(example.splitlines()).strip()
            if line not in seen:
                seen.add(line)
                new.append(line)
        if new:
            replace_private_text(
                few_shots_path, existing.rstrip("\n") + "\n" + "\n".join(new) + "\n"
            )
        return (
            f"appended {len(new)} few-shot example(s) to {few_shots_path} (plain text; "
            "only the Tier 2 router, [commands] slm_model_path, reads it)"
        )
    assert proposal.section and proposal.key is not None
    return set_toml_key(config_path, proposal.section, proposal.key, proposal.value)


def load_few_shots(path: Path) -> list[str]:
    """Read non-comment example lines from a few-shots file (empty if absent)."""
    if not path.exists():
        return []
    return [
        ln.strip()
        for ln in path.read_text(encoding="utf-8").splitlines()
        if ln.strip() and not ln.lstrip().startswith("#")
    ]
