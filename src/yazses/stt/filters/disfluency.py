"""Offline disfluency filter — removes filler words, repetitions, and self-corrections."""
from __future__ import annotations

import re
from dataclasses import dataclass

from yazses.config import DisfluencyConfig

#: Single words that can plausibly BE a filler. Not the active filter list -- that is
#: ``[filters.disfluency] filler_words`` -- and not a list of things to strip. It answers
#: one question: *could this word be a filler at all?*
#:
#: Used by ``learning/analysis.py`` as the exception to its stopword rule, so `yazses tune`
#: can still discover a real filler ("okay") without proposing that an ordinary word
#: ("this") be deleted from every future dictation.
#:
#: Deliberately NOT the same list as ``reflow/outline.py``'s leading fillers, which are
#: *phrases* matched at the start of a sentence ("so basically", "okay so", "and then").
#: The two overlap but answer different questions and have different shapes, and merging
#: them would mean one of the two callers getting a list that does not fit its job.
PLAUSIBLE_FILLERS = frozenset("""
    um uh er ah hmm mm erm huh
    like well okay right actually basically anyway so
    sort kind guess think know mean
""".split())


@dataclass
class FilterResult:
    text: str
    chars_removed: int


#: Default fillers that are ordinary words in another language: German "er" (he) and
#: "um" (at, around), Portuguese "um" (a), Danish/Norwegian "er" (is).
_WORD_IN_LANGUAGE = {
    "um": frozenset({"de", "pt"}),
    "so um": frozenset({"de", "pt"}),
    "er": frozenset({"de", "nl", "da", "no", "nn", "sv"}),
}

# Words that, directly before a phrase filler with no comma between, make it part of
# the sentence: "do you know him", "what i mean", "is it okay so far".
_PHRASE_IN_USE_AFTER = {
    "you know": frozenset(
        """do does did don't doesn't didn't if as that what how when where whether once
        unless until let would will can could should may might must""".split()
    ),
    "i mean": frozenset("what how that which whatever do does did if see".split()),
    "okay so": frozenset(
        """is it be was are that's it's looks seems you i'm we're he's she's
        they're that sounds sound seemed everything the a an my your our
        their""".split()
    ),
}

# The same evidence from the other side: a phrase that runs, with no comma, into its
# own object is the verb ("before you know it", "you know him", "okay so far").
_PHRASE_IN_USE_BEFORE = {
    "you know": frozenset(
        """me him her us them it this that these those the a an my your his their
        our its how what why who when where whether if""".split()
    ),
    "okay so": frozenset({"far", "long"}),
}


_FOLLOWING_WORD = re.compile(r"\s+(\w+)")


def _word_before(text: str, pos: int) -> str:
    """The last whitespace-delimited token that ends at or before ``pos`` ('' if none).

    Reads only that token, never the text in front of it, so a filler pass over a long
    dictation stays linear. ``text[:pos].split()[-1]`` returns the same token but copies
    and splits the whole prefix for every match.
    """
    end = pos
    while end > 0 and text[end - 1].isspace():
        end -= 1
    start = end
    while start > 0 and not text[start - 1].isspace():
        start -= 1
    return text[start:end]


def _word_after(text: str, pos: int) -> str:
    """The word that follows ``pos`` after whitespace ('' if none). Reads only that word."""
    m = _FOLLOWING_WORD.match(text, pos)
    return m.group(1) if m else ""


def _phrase_is_in_use(phrase: str, previous: str, following: str) -> bool:
    """True when a neighbouring word binds ``phrase``, so it is not a filler. Pure.

    ``previous`` is the whitespace-delimited token before the phrase ('' when nothing
    but whitespace precedes it); ``following`` is the word after it ('' when none). A
    comma before the phrase stays on ``previous``, so that word no longer governs it. A
    comma after the phrase likewise ends it.
    """
    if previous and following and following.lower() in _PHRASE_IN_USE_BEFORE.get(phrase, ()):
        return True
    if not previous:
        return False
    return previous.lower().replace("\u2019", "'") in _PHRASE_IN_USE_AFTER.get(phrase, ())


def filter_transcript(
    text: str, config: DisfluencyConfig | None = None, language: str = ""
) -> FilterResult:
    """Apply three-pass disfluency filter. Returns cleaned text and chars removed.

    Rule A: filler word removal (case-insensitive word boundary regex).
            Guard: do NOT remove tokens that contain uppercase, underscore, slash, or dot
            (those are proper nouns or code identifiers). Exception: a capitalised filler
            at utterance position 0 is removed only when it is an unambiguous filler —
            Whisper capitalises sentence starts, so leading "Um"/"Uh" would otherwise
            never be stripped (see #117). Content words like "Right"/"Like" and
            multi-word fillers like "You know" stay protected (see #120).
    Rule B: consecutive 2-gram deduplication (repeat until stable).
    Rule B.5: sub-word repetition & prolongation collapse (opt-in; ADR-015).
    Rule C: self-correction trigger detection — if found, remove from last sentence
            boundary before the trigger, through to end of trigger phrase.
    """
    if config is None:
        config = DisfluencyConfig()
    if not config.enabled or not text.strip():
        return FilterResult(text=text, chars_removed=0)

    original_len = len(text)

    # Rule A — filler word removal
    code = language.lower().replace("_", "-").split("-")[0]
    fillers = [w for w in config.filler_words
               if code not in _WORD_IN_LANGUAGE.get(w.lower(), ())]
    text = _remove_fillers(text, fillers)

    # Rule B — 2-gram consecutive dedup
    text = _dedup_2grams(text)

    # Rule B.5 — sub-word repetition & prolongation collapse (opt-in; ADR-015)
    text = _collapse_dysfluencies(text, config)

    # Rule C — self-correction rollback
    text = _apply_self_corrections(text, config.self_correction_triggers)

    # Normalise multiple spaces
    text = re.sub(r'  +', ' ', text).strip()

    return FilterResult(text=text, chars_removed=max(0, original_len - len(text)))


def _is_protected(token: str) -> bool:
    """Return True if this token should NOT be altered (proper noun or code id)."""
    return bool(
        any(c.isupper() for c in token)
        or '_' in token
        or '/' in token
        or '.' in token
    )


# Sentence punctuation that Whisper hangs off a hesitation ("Uh...", "Um,").
# It is not evidence of a code identifier, so it is trimmed before that check.
_TRAILING_PUNCTUATION = '.,;:!?…'

# Their full-width (CJK) counterparts (#501). Kept separate from
# `_TRAILING_PUNCTUATION` on purpose: that set also feeds the code-identifier and
# hyphen guards, which have no business learning about Han text. These are used only
# where a filler or a correction trigger meets a full-width mark -- an English filler
# inside Mandarin text ("我觉得，um，很好") -- so no English input can reach them.
_CJK_CLAUSE_PUNCTUATION = '，、；：'
_CJK_SENTENCE_END = '。！？'


def _is_code_or_path_token(token: str) -> bool:
    """True when the token looks like a code identifier or path/URL fragment.

    Only a dot *inside* the token counts. Whisper writes a hesitation as
    ``"Uh..."``, and treating that trailing dot like the one in ``main.py`` left
    a leading filler permanently protected (issue #122). ``Actually.`` at the
    end of a sentence stays safe regardless: it is not a hesitation particle,
    so ``_is_unambiguous_filler`` refuses it before this check matters.
    """
    core = token.rstrip(_TRAILING_PUNCTUATION)
    return '_' in core or '/' in core or '.' in core


# Non-lexical hesitation sounds. These are never ordinary English words, which
# is what makes them safe to strip at utterance position 0 despite Whisper's
# capitalisation.
#
# The membership test is lexical, not phonetic: a particle qualifies only when
# it has no dictionary sense outside interjection. "err" looked like it belonged
# here and does not — it is a verb ("to err is human"), so it was removed from
# both this set and the default filler list (issue #125). "ah" stays: it is an
# interjection in every sense, so dropping it costs tone, never meaning.
_HESITATION_PARTICLES = frozenset({'um', 'uh', 'er', 'ah', 'hmm'})


def _is_unambiguous_filler(filler: str) -> bool:
    """True when ``filler`` contains a non-lexical hesitation particle.

    Position 0 is the one place Whisper's capitalisation is uninformative, so
    the uppercase guard is relaxed there — but only for fillers that cannot
    open a real sentence. A filler qualifies when any of its words is a
    hesitation particle, which admits ``"so um"`` / ``"so uh"`` (issue #122)
    while still refusing ``"you know"``, ``"i mean"`` and ``"okay so"``: those
    are three real words that legitimately start a sentence, and deleting one
    is worse than leaving a filler in (issue #120).
    """
    return any(word in _HESITATION_PARTICLES for word in filler.split())


def _is_utterance_initial(text: str, match_start: int) -> bool:
    """True when ``match_start`` is the first non-whitespace content in ``text``."""
    return not text[:match_start].strip()


def _collapse_prolongations(text: str, min_run: int) -> str:
    """Collapse a run of the same letter of length >= ``min_run`` to one letter.

    Per token; protected tokens (proper nouns / code / URLs) are left untouched.
    English double letters (run length 2) stay safe when ``min_run`` >= 3.
    """
    if min_run < 2:
        return text
    pattern = re.compile(rf'([a-zA-Z])\1{{{min_run - 1},}}')
    out: list[str] = []
    for token in text.split():
        if _is_protected(token):
            out.append(token)
        else:
            out.append(pattern.sub(r'\1', token))
    return ' '.join(out)


def _collapse_repetitions(text: str, max_fragment_len: int) -> str:
    """Collapse stutter repetitions: hyphenated false starts, short fragment
    runs, and heavy unigram repeats. Conservative by design — intentional
    hyphenation (re-read), emphasis pairs (very very), and protected tokens
    are left untouched."""

    def _fix_hyphen(tok: str) -> str:
        if '-' not in tok or _is_protected(tok):
            return tok
        parts = tok.split('-')
        if len(parts) >= 3:  # >= 2 leading fragments + final word
            lead, final = parts[:-1], parts[-1]
            frag = lead[0]
            if final and frag.isalpha() and all(p == frag for p in lead) \
               and final.lower().startswith(frag.lower()):
                return final
        return tok

    tokens = [_fix_hyphen(t) for t in text.split()]
    result: list[str] = []
    i, n = 0, len(tokens)
    while i < n:
        tok = tokens[i]
        # (b) >=2 identical short fragments followed by a longer word they prefix
        if tok.isalpha() and not _is_protected(tok) and len(tok) <= max_fragment_len:
            j = i
            while j < n and tokens[j] == tok:
                j += 1
            if (j - i) >= 2 and j < n and not _is_protected(tokens[j]) \
               and len(tokens[j]) > len(tok) and tokens[j].lower().startswith(tok.lower()):
                result.append(tokens[j])
                i = j + 1
                continue
        # (c) unigram run of length >= 3
        if not _is_protected(tok):
            j = i
            while j < n and tokens[j] == tok:
                j += 1
            if (j - i) >= 3:
                result.append(tok)
                i = j
                continue
        result.append(tok)
        i += 1
    return ' '.join(result)


def _collapse_dysfluencies(text: str, config: DisfluencyConfig) -> str:
    """Opt-in Rule B.5 — sub-word repetition + prolongation collapse (ADR-015)."""
    if config.collapse_repetitions:
        text = _collapse_repetitions(text, config.repetition_max_fragment_len)
    if config.collapse_prolongations:
        text = _collapse_prolongations(text, config.prolongation_min_run)
    return text


def _hyphen_parts(token: str) -> list[str]:
    """The hyphen-separated parts of a token, ignoring surrounding punctuation."""
    core = token.strip(_TRAILING_PUNCTUATION + '"\'()[]')
    return [p for p in core.split('-') if p]


def _is_all_filler_hyphenated(token: str, fillers: frozenset[str]) -> bool:
    """True when every part of a hyphenated token is a filler word.

    ``um-um`` and ``uh-uh`` qualify; ``a-a-actually`` does not, because
    ``actually`` is a real word the user said.
    """
    parts = _hyphen_parts(token)
    return len(parts) > 1 and all(p.lower() in fillers for p in parts)


def _drop_all_filler_hyphen_tokens(text: str, fillers: frozenset[str]) -> str:
    """Remove hyphenated tokens that are nothing but fillers, whole.

    Removing them part-by-part is what left an orphan ``-`` glued to the next
    word (``um-um the meeting`` -> ``-the meeting``).
    """
    kept = [t for t in text.split(' ') if not _is_all_filler_hyphenated(t, fillers)]
    return ' '.join(kept)


# Stand-ins `_remove_fillers` leaves where it took a filler out, so the punctuation
# repair below acts at that seam only. `_SEAM` marks an ordinary removal. `_KEPT_TOKEN`
# marks one whose following punctuation starts the next word (".env", ":wq"), which
# therefore stays exactly where it was.
_SEAM = "\x00"
_KEPT_TOKEN = "\x01"
_STARTS_WITH_PUNCTUATION = re.compile(
    r"[.,;:!?…]+(?=[^\s.,;:!?…])")
# What a filler removed from position 0 leaves behind: the seam, spaces, punctuation
# attached to the filler or standing alone, and CJK punctuation. Punctuation after a
# space that runs into a word ("... .env") is not matched.
_LEADING_LEFTOVERS = re.compile(
    rf"^(?:{_SEAM}|\s+|[{_CJK_CLAUSE_PUNCTUATION}{_CJK_SENTENCE_END}]"
    rf"|(?<={_SEAM})[{_TRAILING_PUNCTUATION}]+"
    rf"|[{_TRAILING_PUNCTUATION}]+(?=\s|{_SEAM}|$))+"
)


def _tidy_orphaned_punctuation(text: str) -> str:
    """Repair punctuation left stranded by removing a filler.

    The filler pattern consumes a comma *after* the word but not before it, so a
    filler that closed a clause left the comma dangling — "this is probably fine,
    you know" became "this is probably fine," and "the tests, you know, are slow"
    became "the tests, are slow". Both are text typed into someone's document, and
    both read as a bug in the tool rather than as speech.

    Only ever applied when the filler pass actually removed something, so text
    nobody touched keeps whatever punctuation was dictated. The space before a
    separator is closed only where a filler was removed (``_SEAM``): a space the
    user dictated elsewhere ("add a :hover rule") is theirs.
    """
    # ", ," -> ","  (filler sat between two commas)
    text = re.sub(r",\s*,", ",", text)
    # " ," -> ","   (the word before the comma was the one removed)
    text = re.sub(rf"(?:\s*{_SEAM})+\s*(?=[,;:])", "", text)
    text = text.replace(_SEAM, "").replace(_KEPT_TOKEN, "")
    # a clause separator with nothing left after it (ASCII or full-width)
    text = re.sub(r"[,;:，、；：]\s*$", "", text)
    return text


def _remove_fillers(text: str, filler_words: list[str]) -> str:
    if not filler_words:
        return text

    # A hyphen is a word boundary, so Rule A would otherwise reach *inside* a
    # hyphenated token and delete one part of it — turning "right-click" into
    # "-click" and, worse, "a-a-actually" (what a stutter looks like once
    # transcribed) into a fragment glued to the next word. Since this filter is
    # the implementation of dysfluency-friendly mode, destroying a stuttered
    # word is the worst possible failure for the user it exists to serve.
    #
    # So hyphenated tokens are handled here, at token level, and never opened
    # up by the regex below: a token that is *entirely* filler is dropped whole,
    # and any other hyphenated token is left exactly as spoken. Collapsing
    # "a-a-actually" to "actually" would be the more ambitious repair, but it
    # cannot be done safely by a filler-removal pass — "w-w-want" proves the
    # repeated fragment is not always a filler — so that belongs to the
    # repetition rules (issue #144).
    fillers = frozenset(w.lower() for w in filler_words)
    text = _drop_all_filler_hyphen_tokens(text, fillers)
    # Sort longest first so multi-word fillers match before single words.
    # The trailing \b is load-bearing: without it "like" matched the prefix of
    # "likely" and left "ly" behind, and "actually" was eaten out of the middle
    # of a URL. Every filler is alphabetic, so a word boundary on both sides is
    # always the right anchor.
    sorted_fillers = sorted(filler_words, key=len, reverse=True)
    # The optional leading `,\s*` matters as much as the trailing one: a filler
    # is often a parenthetical ("the tests, you know, are slow"), and consuming
    # only the closing comma left "the tests, are slow" — a comma between subject
    # and verb, typed into the user's document.
    pattern = re.compile(
        r'(?:,\s*)?\b(' + '|'.join(re.escape(w) for w in sorted_fillers) + r')\b[,，、]?\s*',
        re.IGNORECASE,
    )

    # One scan of the text, not one per matched word: the callback below runs for every
    # filler, and an all-caps dictation has no lowercase letter to stop an `any()` early.
    has_lowercase = any(c.islower() for c in text)

    def _enclosing_token(start: int, end: int) -> str:
        """The whitespace-delimited token(s) the match sits inside."""
        while start > 0 and not text[start - 1].isspace():
            start -= 1
        while end < len(text) and not text[end].isspace():
            end += 1
        return text[start:end]

    # Set when a filler is removed from position 0, so its own trailing
    # punctuation can be cleared afterwards ("Uh... so I think" must not be
    # left as "... so I think"). The regex cannot consume it inside the match
    # without also eating sentence punctuation after a mid-utterance filler.
    removed_leading = False

    def _replacer(m: re.Match) -> str:
        nonlocal removed_leading
        matched = m.group(0)
        # Protect uppercase / code tokens. This must test the *enclosing* token,
        # not the matched filler: "basically" inside "basically_fn" is a bare
        # lowercase word on its own and would sail past the guard, turning a code
        # identifier into "_fn" mid-dictation.
        enclosing = _enclosing_token(m.start(1), m.end(1))
        # Never reach inside a hyphenated token. Anything still containing a
        # hyphen at this point has at least one non-filler part, i.e. a real
        # word the user said; removing the filler part alone would corrupt it.
        if '-' in enclosing.strip(_TRAILING_PUNCTUATION):
            return matched
        at_start = _is_utterance_initial(text, m.start())
        if _phrase_is_in_use(
            m.group(1).lower(),
            _word_before(text, m.start(1)),
            _word_after(text, m.end(1)),
        ):
            return matched
        # "ER" and "AH" are acronyms, not a capitalised sentence start.
        word = m.group(1)
        if len(word) > 1 and word.isupper() and has_lowercase:
            return matched
        if _is_protected(enclosing):
            # Exception (issue #117 / option 2, narrowed by #120 and #122):
            # Whisper capitalises the first word of an utterance, so
            # sentence-initial fillers ("Um …") trip the uppercase guard and
            # would otherwise never be removed. Relax the *uppercase* check only
            # at position 0, and only for fillers that cannot open a real
            # sentence.
            if (
                _is_code_or_path_token(enclosing)
                or not at_start
                or not _is_unambiguous_filler(m.group(1).lower())
            ):
                return matched
        # Punctuation that follows after a space and runs straight into a word is
        # the start of that word, not something the filler left behind.
        own_token = matched[-1].isspace() and _STARTS_WITH_PUNCTUATION.match(text, m.end())
        if at_start and not own_token:
            removed_leading = True
        # When the match swallowed the parenthetical's opening comma it also
        # swallowed the space in front of it, so returning nothing would glue the
        # neighbours together ("the tests, you know, are slow" -> "the testsare
        # slow"). One space; the collapse pass at the end tidies any doubling.
        mark = _KEPT_TOKEN if own_token else _SEAM
        return (' ' if matched.lstrip().startswith(',') else '') + mark

    out = pattern.sub(_replacer, text)
    if removed_leading:
        out = _LEADING_LEFTOVERS.sub('', out)
    if out != text:
        out = _tidy_orphaned_punctuation(out)
    return out


_ENGLISH_DIGIT_WORDS = frozenset(
    """
    zero one two three four five six seven eight nine ten
    eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen
    twenty thirty forty fifty sixty seventy eighty ninety
    hundred thousand million billion
    """.split()
)


def _is_spoken_digit(token: str) -> bool:
    """True when ``token`` is a digit or an English digit word.

    A repeated digit pair is data, not a stutter: "4 7 4 7" is a PIN, "9 9 9 9" is a
    run of nines. A hyphenated token ("twenty-five") counts if any part does. Any Unicode decimal digit (``str.isdecimal``, category Nd: Latin,
    Arabic-Indic, Persian, Devanagari, fullwidth, ...) anywhere in the token counts,
    so "7," and "\u0664\u0667" are covered. The English number words count after
    trailing sentence punctuation is trimmed. "oh" (spoken zero) needs no entry of its
    own: it is only digit-like beside another digit, and a 2-gram holding that digit is
    already held by this test.

    Digit words in any other language are NOT recognised (only their numerals are).
    """
    return any(c.isdecimal() for c in token) or any(
        part in _ENGLISH_DIGIT_WORDS
        for part in token.strip(_TRAILING_PUNCTUATION).lower().split("-")
    )


#: Pairs that `[commands] voice_punctuation` turns into a line break or a tab. Saying one
#: twice asks for two of them, so it is not a stutter. Order is ignored because "new line
#: new line" also repeats as "line new line new".
_FORMATTING_PAIRS = (
    frozenset({"new", "line"}),
    frozenset({"new", "paragraph"}),
    frozenset({"tab", "key"}),
)


def _is_formatting_pair(first: str, second: str) -> bool:
    pair = {first.strip(_TRAILING_PUNCTUATION).lower(), second.strip(_TRAILING_PUNCTUATION).lower()}
    return pair in _FORMATTING_PAIRS


def _dedup_2grams(text: str) -> str:
    """Remove second occurrence of consecutive identical 2-grams.

    A 2-gram in which either token is a spoken digit (see ``_is_spoken_digit``) is never
    removed, so dictated PINs, phone numbers, codes and amounts keep every digit. Digit
    words in languages other than English are NOT covered. Every other repeat, including
    emphatic or legitimate ones such as "New York New York", is treated as before.
    """
    while True:
        tokens = text.split()
        changed = False
        i = 0
        result: list[str] = []
        while i < len(tokens):
            if (
                i + 3 < len(tokens)
                and tokens[i] == tokens[i + 2]
                and tokens[i + 1] == tokens[i + 3]
                and not _is_spoken_digit(tokens[i])
                and not _is_spoken_digit(tokens[i + 1])
                and not _is_formatting_pair(tokens[i], tokens[i + 1])
            ):
                result.append(tokens[i])
                result.append(tokens[i + 1])
                i += 4
                changed = True
            else:
                result.append(tokens[i])
                i += 1
        text = ' '.join(result)
        if not changed:
            break
    return text


# Words that, immediately before a self-correction trigger, mean the speaker is
# *talking about* the action rather than performing it. "Please do not delete that
# branch" is an instruction whose whole point is the negation; treating it as a
# rollback deleted the sentence and left the object of the instruction behind
# ("branch"), which is the most dangerous output the filter can produce — it does
# not garble the meaning, it inverts it.
_NEGATIONS_BEFORE_TRIGGER = (
    "not", "don't", "dont", "doesn't", "doesnt", "didn't", "didnt",
    "won't", "wont", "can't", "cant", "cannot", "never", "no",
    # Modals, auxiliaries and infinitive/politeness markers put the trigger
    # *inside* a verb phrase, which is prose describing the action rather than
    # performing it: "you should never mind the warning", "we can forget that
    # idea", "remember to delete that file". Those still lost their first half
    # after the utterance-initial guard above, because they are mid-sentence.
    #
    # A correction is an interjection — it interrupts a clause, it never
    # continues one — so a governing verb is decisive evidence against it. Only
    # the immediately preceding word is consulted, for the reason below.
    "should", "would", "could", "can", "will", "shall", "must", "may", "might",
    "do", "does", "did", "to", "please", "let", "lets", "let's",
)


# The same evidence, for the two phrase types a *verb* guard cannot see. Both were
# still losing their first half after #302 was closed, because that fix reached only
# triggers governed by a verb.
#
# A determiner or possessive requires a noun head, so the trigger after one is part
# of a noun phrase and cannot be an interjection: "the no wait policy applies to
# walk-ins" became "policy applies to walk-ins", and "your delete that habit worries
# me" became "habit worries me". Nobody says "the scratch that".
#
# A reporting verb makes the trigger *quoted* rather than performed -- the speaker is
# describing a correction somebody else made: "she said no wait for the second batch"
# became "for the second batch".
#
# A copula covers the residue where the trigger heads a predicate noun phrase and the
# determiner sits inside the trigger itself, as in "there is no wait time at this
# branch" -- the word before "no wait" is "is", not a determiner.
#
# Every entry biases the filter toward *not* rolling back, which is the direction this
# module already chose: a missed rollback is a visible extra sentence the user can fix,
# while a wrong one silently destroys meaning.
_PHRASE_CONTEXT_BEFORE_TRIGGER = (
    # Articles and possessives only. Demonstratives are deliberately absent: "this"
    # and "that" are as often the *object* of the preceding verb as a determiner on
    # the trigger, and "please do this strike that please do that" is a real
    # correction that a demonstrative entry would suppress.
    "the", "a", "an", "my", "your", "our", "their", "its", "his", "her",
    # reporting verbs -- the trigger is quoted, not performed
    "said", "says", "say", "saying", "told", "tells", "tell", "asked", "asks",
    "wrote", "writes", "replied", "answered", "shouted", "yelled", "whispered",
    # copulas
    "is", "are", "was", "were", "be", "been", "being",
    # Nominative-only personal pronouns. A subject immediately before the trigger
    # makes the trigger the clause's own verb -- "they never mind the noise from the
    # street" became "the noise from the street", and "we never mind waiting for the
    # next train" became "waiting for the next train".
    #
    # Nominative *only*, and the boundary is measured rather than chosen: in real
    # corrections the word before the trigger is the object being replaced, and one
    # of them is a pronoun -- "i think we should ship it never mind lets wait" turns
    # on "it". So "it" and "you", which are both subject and object, would suppress
    # genuine corrections and are deliberately absent, as are the indefinites
    # ("email everyone scratch that email bob" is a real correction).
    "i", "we", "they", "he", "she",
)


def _trigger_is_negated(lower: str, idx: int) -> bool:
    """True when the trigger at *idx* is governed by a preceding verb phrase.

    Only the word immediately before it is consulted. A wider window would start
    suppressing genuine corrections in long sentences that merely happen to
    contain a "not" somewhere earlier, and a missed rollback is a visible extra
    sentence while a wrong one is silently destroyed meaning.
    """
    before = lower[:idx].rstrip(" ,")
    if not before:
        return False
    preceding = before.rsplit(" ", 1)[-1]
    return (
        preceding in _NEGATIONS_BEFORE_TRIGGER
        or preceding in _PHRASE_CONTEXT_BEFORE_TRIGGER
    )


def _has_text_to_roll_back(text: str, start: int, end: int) -> bool:
    """True when something precedes the trigger for it to correct.

    A self-correction replaces what was just said, so a trigger with nothing in
    front of it cannot be one — it is the sentence starting with those words.
    That single observation accounts for every ordinary-English use of the default
    trigger list, because each of them opens the sentence:

        "delete that file when you are done"
        "strike that clause from the contract"
        "scratch that itch on the backlog"
        "never mind the warning"
        "forget that idea for now"
        "no wait for the build to finish"

    Each of those previously discarded everything before the trigger and left the
    remainder — "file when you are done" — which is the worst thing this filter
    can do, because the result reads as fluent text the user never said.

    Deliberately does NOT require punctuation around the trigger: Whisper does not
    reliably render a spoken pause, and mid-utterance corrections without it are a
    supported case. The residual ambiguity — a trigger mid-sentence in prose, as in
    "you should never mind the warning" — is tracked as a known gap rather than
    guessed at (issue #302).
    """
    if text[:start].strip():
        # Something precedes it, so it can genuinely roll back. Left as it was:
        # mid-utterance corrections without punctuation are a supported case,
        # because Whisper does not reliably render a spoken pause.
        return True
    # At the very start there is nothing to roll back, so the trigger is either a
    # correction marker the user opened with ("Scratch that. Meet at four") or the
    # first words of an ordinary sentence ("Delete that file when you are done").
    # Those are indistinguishable by the following word — "no wait I should
    # reconsider" and "no wait for the build to finish" differ only in meaning —
    # so the punctuation Whisper writes for the pause is the only signal, and the
    # safe default is to require it. Without one the words are typed as spoken.
    return text[end:end + 1] in tuple(".,;:!?…" + _CJK_CLAUSE_PUNCTUATION + _CJK_SENTENCE_END)


def _trigger_positions(lower: str, trigger: str, *, require_boundary: bool = True):
    """Every position where *trigger* is a real rollback, earliest first.

    ``str.find`` matched anywhere, including inside ordinary prose, so a sentence
    that merely contains the words fired a rollback that discarded everything
    before it. Each candidate is filtered on word boundaries and on whether a
    negation governs it.
    """
    start = 0
    while (idx := lower.find(trigger, start)) != -1:
        start = idx + 1
        before_ok = idx == 0 or not (lower[idx - 1].isalnum() or lower[idx - 1] == "'")
        after = idx + len(trigger)
        after_ok = after >= len(lower) or not (lower[after].isalnum() or lower[after] == "'")
        if not (before_ok and after_ok) or _trigger_is_negated(lower, idx):
            continue
        if require_boundary and not _has_text_to_roll_back(lower, idx, after):
            continue
        yield idx


def _apply_self_corrections(text: str, triggers: list[str]) -> str:
    if not triggers:
        return text
    # A configured trigger is folded like the text below, or one with "İ" never matches.
    triggers = [trigger.replace("\u0130", "i") for trigger in triggers]
    while True:
        # "İ" (U+0130) lowercases to two characters, which would shift every offset
        # found in `lower` against `text`, so it is folded to a plain "i" first.
        lower = text.replace("\u0130", "i").lower()
        # Resolve the trigger that was *spoken* first, not the one that happens
        # to be declared first in config (#145). Iterating the config list meant
        # "scratch that. no wait …" resolved "no wait" first purely because it
        # sits earlier in the default list, discarding the correction the user
        # actually made first.
        found = min(
            (
                (idx, trigger)
                for trigger in triggers
                for idx in _trigger_positions(lower, trigger.lower())
            ),
            default=None,
        )
        if found is None:
            return text
        idx, trigger = found

        # Find last sentence boundary before the trigger
        boundary = max(
            text.rfind('. ', 0, idx),
            text.rfind('! ', 0, idx),
            text.rfind('? ', 0, idx),
        )
        # A full-width sentence end (。！？) is a boundary with or without a space
        # after it -- Chinese puts none (#501 F4). Without this the whole earlier
        # sentence was rolled back: "我今天很忙。 scratch that 我很闲" -> "我很闲".
        cjk_boundary = max(text.rfind(c, 0, idx) for c in _CJK_SENTENCE_END)
        end = idx + len(trigger)
        # Consume the punctuation that belongs to the trigger clause. Periods
        # were previously left behind, so "delete that." — the ordinary way
        # people phrase it, as a complete sentence — deposited a bare " . " in
        # the middle of the output (#145).
        while end < len(text) and text[end] in ' ,.!?…' + _CJK_CLAUSE_PUNCTUATION + _CJK_SENTENCE_END:
            end += 1
        if boundary == -1 and cjk_boundary == -1:
            # No sentence boundary — remove everything up to end of trigger
            text = text[end:].strip()
        else:
            # Remove from after the boundary separator through end of trigger
            keep_end = boundary + 2 if boundary != -1 else -1  # keep '. '
            if cjk_boundary != -1:
                # keep '。' and the one space after it, if the user's text had one
                cjk_end = cjk_boundary + 1
                if text[cjk_end:cjk_end + 1] == ' ' and cjk_end < idx:
                    cjk_end += 1
                keep_end = max(keep_end, cjk_end)
            text = (text[:keep_end] + text[end:]).strip()
