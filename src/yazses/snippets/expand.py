"""Voice-snippet match/expand (pure) — ADR-v2-026.

Map a spoken trigger phrase to a stored template. An optional leading verb
("insert/expand/snippet") is stripped; matching is on the normalized phrase, longest
trigger first. Pure and deterministic.
"""
from __future__ import annotations

import unicodedata

_LEADING_VERBS = ("insert", "expand", "snippet", "paste snippet")


def words_only(text: str) -> str:
    """*text* with everything but words turned into spaces. Pure.

    A combining mark stays with the letter before it: ``\\w`` does not match one, and
    without it Hindi "पता" and "पति" are the same word.
    """
    out: list[str] = []
    in_word = False
    for ch in unicodedata.normalize("NFC", text):
        in_word = ch.isalnum() or (in_word and unicodedata.category(ch).startswith("M"))
        out.append(ch if in_word else " ")
    return "".join(out)


def _norm(text: str) -> str:
    # Unicode-aware: an ASCII class reduced "امضا 1" and "آدرس 1" to the same "1".
    return " ".join(words_only((text or "").lower()).split())


def _strip_verb(norm: str) -> str:
    for v in _LEADING_VERBS:
        if norm == v:
            return norm
        if norm.startswith(v + " "):
            return norm[len(v) + 1:]
    return norm


def expand_snippet(phrase, entries) -> str | None:
    """Return the template for a spoken trigger, or ``None`` if none matches.

    The phrase is normalized and an optional leading verb removed, then matched exactly
    against each entry's normalized trigger; the longest trigger wins on ties. Empty
    phrase or empty store returns ``None``. Pure.
    """
    if not entries:
        return None
    norm = _strip_verb(_norm(phrase))
    if not norm:
        return None
    best_template: str | None = None
    best_len = -1
    for trigger, template in entries.items():
        tnorm = _norm(trigger)
        if tnorm and tnorm == norm and len(tnorm) > best_len:
            best_template = template
            best_len = len(tnorm)
    return best_template
