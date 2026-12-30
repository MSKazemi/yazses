"""Spoken Edit Mode — text operations + command parsing (v2.0.0 Wave A, ADR-v2-003).

Pure functions that apply open-ended edits to the last-injected dictation span, plus
a small parser mapping a spoken phrase to an operation. Kept independent of the
grammar/dispatch + injection layers so they are unit-testable and reusable: the
daemon decides *when* to apply these (command-key gated) and how to realise the change
(re-type / backspace); this module only computes the new text.
"""
from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterator
from dataclasses import dataclass

from yazses.postprocess.cjk import is_cjk_punct, is_unspaced_letter

# Where one sentence ends and the next begins. A closing quote or bracket belongs to the
# sentence it closes, Chinese and Japanese marks need no space after them, and a dictated
# line break ends a sentence even without a mark.
_CLOSERS = "[\"'\u201d\u2019\u00bb)\\]}\u300d\u300f\uff09]*"
_SENTENCE_SPLIT = re.compile(
    rf"(?<=[.!?\u061f\u06d4\u0964\u0965]){_CLOSERS}\s+"
    rf"|(?<=[\u3002\uff01\uff1f]){_CLOSERS}\s*"
    r"|\n\s*"
)
_LAST_WORD = re.compile(r"(\w+)(\W*)$")
_WORD = re.compile(r"\S+")

# Thai, Lao, Myanmar and Khmer are written without spaces between words too. The CJK
# module does not list them: its spacing rules are not theirs.
_SEA_LETTERS = (
    (0x0E01, 0x0E3A), (0x0E40, 0x0E4E), (0x0E81, 0x0EDF),
    (0x1000, 0x103F), (0x1050, 0x109F), (0x1780, 0x17D3),
)
#: Vowels stored before (Thai, Lao) or after their consonant that must not be left
#: behind, or removed, on their own.
_LEADING_VOWELS = frozenset(map(chr, (*range(0x0E40, 0x0E45), *range(0x0EC0, 0x0EC5))))
_TRAILING_VOWELS = frozenset("\u0e30\u0e32\u0e33\u0e45\u0eb0\u0eb2\u0eb3")
#: Khmer coeng and Myanmar virama: the next consonant is stacked under this one.
_STACKERS = frozenset("\u17d2\u1039")

_NUMBER_WORDS = {
    "a": 1, "an": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5,
    "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10,
}


@dataclass(frozen=True)
class EditResult:
    text: str
    changed: bool


def _n(token: str, default: int = 1) -> int:
    token = token.strip().lower()
    if token.isdigit():
        return int(token)
    return _NUMBER_WORDS.get(token, default)


# ── operations ─────────────────────────────────────────────────────────────

def replace_words(text: str, old: str, new: str) -> EditResult:
    """Case-insensitive, word-boundary replace of every occurrence of ``old``."""
    if not old:
        return EditResult(text, False)
    # A boundary is only asked for on a side of ``old`` that is a word character:
    # ``\b`` after "C++" demands a letter next, so it never matched before a space.
    head = r"(?<!\w)" if re.match(r"\w", old[0]) else ""
    tail = r"(?!\w)" if re.match(r"\w", old[-1]) else ""
    pattern = re.compile(head + re.escape(old) + tail, re.IGNORECASE)
    # A function, so ``new`` is typed literally: as a template "C:\Users" raised
    # ``re.error`` and "\n" became a line break.
    new_text, count = pattern.subn(lambda _m: new, text)
    return EditResult(new_text, count > 0)


def delete_last_sentence(text: str) -> EditResult:
    stripped = text.rstrip()
    if not stripped:
        return EditResult(text, False)
    # Cut at the last sentence boundary rather than re-joining the kept sentences: a
    # join would flatten any "new line" / "new paragraph" break between them into a
    # space, and the daemon re-types this text over the original burst.
    boundaries = [m for m in _SENTENCE_SPLIT.finditer(stripped) if m.end() < len(stripped)]
    if not boundaries:
        return EditResult("", True)  # only one sentence → clear it
    return EditResult(stripped[:boundaries[-1].end()].rstrip(), True)


def _is_unspaced(ch: str) -> bool:
    if is_unspaced_letter(ch):
        return True
    # Digits and punctuation of the South-East Asian blocks are not letters.
    cp = ord(ch)
    return any(lo <= cp <= hi for lo, hi in _SEA_LETTERS) and unicodedata.category(ch)[0] in "LM"


def _extends(prev: str, ch: str) -> bool:
    """True when *ch* belongs to the same on-screen character as *prev* before it."""
    cp = ord(ch)
    if unicodedata.category(ch)[0] == "M" or ch in _TRAILING_VOWELS:
        return True
    # Joiners, half-width kana voicing marks, emoji skin tones and tag characters.
    if cp in (0x200C, 0x200D, 0xFF9E, 0xFF9F) or 0x1F3FB <= cp <= 0x1F3FF or 0xE0020 <= cp <= 0xE007F:
        return True
    return prev == "\u200d" or prev in _STACKERS or prev in _LEADING_VOWELS


def _clusters(token: str) -> list[tuple[int, str]]:
    """``(start, cluster)`` pairs: enough of grapheme clustering to never cut one."""
    starts: list[int] = []
    flags = 0  # regional indicators in a row; they pair up into one flag
    for i, ch in enumerate(token):
        regional = 0x1F1E6 <= ord(ch) <= 0x1F1FF
        joins = i > 0 and (_extends(token[i - 1], ch) or (regional and flags % 2 == 1))
        flags = flags + 1 if regional else 0
        if not joins:
            starts.append(i)
    return [(a, token[a:b]) for a, b in zip(starts, [*starts[1:], len(token)])]


def _word_starts(token: str) -> Iterator[int]:
    """Where each "word" of a space-free token starts, last word first.

    A token holding no unspaced-script letter is one word. Otherwise there is no
    dictionary to find the words with, so one character (cluster) of the unspaced script
    counts as a word: deleting too little is repaired by saying it again, deleting the
    whole sentence is not. A Latin word or number inside the run counts as one word, and
    punctuation goes with the word before it.
    """
    if not any(map(_is_unspaced, token)):
        yield 0
        return
    clusters = _clusters(token)
    i = len(clusters) - 1
    while i >= 0:
        while i >= 0 and _is_punct(clusters[i][1][0]):
            i -= 1
        if i < 0:
            return
        if _in_latin_run(clusters[i][1][0]):
            while i > 0:
                prev = clusters[i - 1][1][0]
                if _in_latin_run(prev):
                    i -= 1
                # "3.5", "don't", "example.com": a mark between two letters or digits.
                elif (i > 1 and _is_punct(prev) and not is_cjk_punct(prev)
                        and _in_latin_run(clusters[i - 2][1][0])):
                    i -= 2
                else:
                    break
        yield clusters[i][0]
        i -= 1


def _is_punct(ch: str) -> bool:
    return unicodedata.category(ch)[0] == "P"


def _in_latin_run(ch: str) -> bool:
    """A letter or digit of a script that does put spaces between words."""
    return unicodedata.category(ch)[0] in "LN" and not _is_unspaced(ch)


def delete_last_words(text: str, n: int = 1) -> EditResult:
    """Remove the last *n* words; see :func:`_word_starts` for Chinese, Thai and co."""
    if n <= 0:
        return EditResult(text, False)
    tokens = list(_WORD.finditer(text))
    if not tokens:
        return EditResult(text, False)
    starts = (t.start() + s for t in reversed(tokens) for s in _word_starts(t.group()))
    cut = 0
    for count, start in enumerate(starts, 1):
        if count == n:
            cut = start
            break
    # Slice the original rather than " ".join the kept words, which rewrote every line
    # break the user dictated before the deleted words into a space.
    return EditResult(text[:cut].rstrip(), True)


def _recase_last_word(text: str, fn) -> EditResult:
    m = _LAST_WORD.search(text)
    if not m:
        return EditResult(text, False)
    word = m.group(1)
    replaced = fn(word)
    if replaced == word:
        return EditResult(text, False)
    start = m.start(1)
    return EditResult(text[:start] + replaced + text[m.end(1):], True)


def capitalize_last_word(text: str) -> EditResult:
    return _recase_last_word(text, lambda w: w[:1].upper() + w[1:])


def uppercase_last_word(text: str) -> EditResult:
    return _recase_last_word(text, str.upper)


def lowercase_last_word(text: str) -> EditResult:
    return _recase_last_word(text, str.lower)


# ── parsing ────────────────────────────────────────────────────────────────

_RE_REPLACE = re.compile(
    r"^(?:change|replace)\s+(.+?)\s+(?:to|with)\s+(.+)$", re.IGNORECASE
)
_RE_DEL_SENTENCE = re.compile(
    r"^delete\s+(?:the\s+)?last\s+sentence$", re.IGNORECASE
)
# The count must be a word of its own. With `(\w+)?\s*words?` the regex backtracked into
# a longer word and matched its tail: "delete the last passwords" parsed as a count of
# "pass" (unknown, so 1) plus "words" -- a destructive edit from a word that merely ends
# in "words". tests/test_spoken_edit_does_not_match_a_word_ending_in_words.py holds it.
_RE_DEL_WORDS = re.compile(
    r"^delete\s+(?:the\s+)?last\s+(?:(\w+)\s+)?words?$", re.IGNORECASE
)
_RE_CAP = re.compile(
    r"^capital(?:ize|ise)\s+(?:that|the\s+last\s+word)$", re.IGNORECASE
)
_RE_UPPER = re.compile(
    r"^(?:uppercase|upper case)\s+(?:that|the\s+last\s+word)$", re.IGNORECASE
)
_RE_LOWER = re.compile(
    r"^(?:lowercase|lower case)\s+(?:that|the\s+last\s+word)$", re.IGNORECASE
)


def parse_edit(phrase: str) -> tuple[str, dict] | None:
    """Map a spoken edit phrase to ``(op, args)`` or ``None`` if unrecognised.

    Outer punctuation/whitespace is stripped first (Whisper adds trailing periods).
    """
    p = phrase.strip().strip(".!?,").strip()
    if not p:
        return None
    if m := _RE_REPLACE.match(p):
        return ("replace", {"old": m.group(1).strip(), "new": m.group(2).strip()})
    if _RE_DEL_SENTENCE.match(p):
        return ("delete_sentence", {})
    if m := _RE_DEL_WORDS.match(p):
        return ("delete_words", {"n": _n(m.group(1) or "one")})
    if _RE_CAP.match(p):
        return ("capitalize", {})
    if _RE_UPPER.match(p):
        return ("uppercase", {})
    if _RE_LOWER.match(p):
        return ("lowercase", {})
    return None


_DISPATCH = {
    "replace": lambda text, a: replace_words(text, a["old"], a["new"]),
    "delete_sentence": lambda text, a: delete_last_sentence(text),
    "delete_words": lambda text, a: delete_last_words(text, a.get("n", 1)),
    "capitalize": lambda text, a: capitalize_last_word(text),
    "uppercase": lambda text, a: uppercase_last_word(text),
    "lowercase": lambda text, a: lowercase_last_word(text),
}

# Operations that remove text over a multi-word span → require confirmation
# (human-in-the-loop invariant, ADR-v2-000).
DESTRUCTIVE = frozenset({"delete_sentence", "delete_words"})


def apply_edit(text: str, phrase: str) -> EditResult:
    """Parse ``phrase`` and apply it to ``text``; unchanged if unrecognised."""
    parsed = parse_edit(phrase)
    if parsed is None:
        return EditResult(text, False)
    op, args = parsed
    return _DISPATCH[op](text, args)
