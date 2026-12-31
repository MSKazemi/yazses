"""Minimal-edit guard + article rules (pure) — ADR-v2-050.

The safety primitive that keeps a grammar model from paraphrasing (``is_minimal_edit``) plus a
small dependency-free article-agreement fixer. Pure and deterministic; the neural GEC model
lives behind the ``gec`` extra and is always gated by ``is_minimal_edit``.
"""
from __future__ import annotations

import re
from difflib import SequenceMatcher

# Vowel-letter words pronounced with a consonant onset → take "a".
_CONSONANT_SOUND = frozenset(
    ["university", "unicorn", "unique", "unit", "user", "usage", "european", "euro",
     "one", "once", "ubiquitous", "useful", "uniform", "url", "ufo", "union", "unanimous",
     "usual", "usually", "utility", "universal", "usable", "utensil", "uterus", "euphemism",
     "eulogy", "euphoric", "ewe", "unified", "unity", "universe", "uniquely", "unisex",
     "unison", "uranium", "utopia", "utopian", "eucalyptus", "unilateral", "ukulele"]
)
# Consonant-letter words with a vowel onset → take "an".
_VOWEL_SOUND = frozenset(["hour", "honest", "honor", "honour", "heir", "heiress", "honestly", "hourly", "hours",
     "honorable", "honourable", "honorary", "honored", "honoured", "honesty"])
# No article is ever followed by one of these, so the "a" before it is a label or a letter
# ("plan A is ready", "between a and b") and must stay as said.
_NOT_A_NOUN = frozenset("and or is are if of in on at as it also isn".split())


def is_minimal_edit(src: str, out: str, min_keep_ratio: float = 0.6, max_edit_ratio: float = 0.4) -> bool:
    """True when ``out`` is a minimal edit of ``src`` (safe to apply). Pure.

    Requires high token overlap and a bounded length change, so a model that paraphrases or
    rewrites (rather than minimally correcting) is rejected. Empty ``src`` accepts only empty
    ``out``.
    """
    s = (src or "").split()
    o = (out or "").split()
    if not s:
        return not o
    overlap = SequenceMatcher(None, s, o).ratio()
    len_ok = abs(len(o) - len(s)) <= max(2, int(len(s) * max_edit_ratio))
    return overlap >= min_keep_ratio and len_ok


def _wants_an(word: str) -> bool:
    w = word.lower()
    if w in _CONSONANT_SOUND:
        return False
    if w in _VOWEL_SOUND:
        return True
    return w[:1] in "aeiou"


def fix_articles(text: str) -> str:
    """Fix a/an agreement before the following word (heuristic + exceptions). Pure."""
    def repl(m: re.Match) -> str:
        art, gap, word = m.group(1), m.group(2), m.group(3)
        # A line break or tab between them is the user's layout, not one noun phrase.
        if gap.strip(" ") or word.lower() in _NOT_A_NOUN:
            return m.group(0)
        # A single letter is said by its name ("an x-ray", "an f-string"), and a capital
        # "A" inside a sentence is a label ("Appendix A explains"), not an article.
        before = m.string[: m.start()].rstrip()
        if len(word) == 1 or (art[0] == "A" and before and before[-1] not in ".!?"):
            return m.group(0)
        if word.isupper():
            # An all-caps token's article depends on how it is SAID, which its spelling
            # does not reveal: "FBI" is spelled out ("an eff-bee-eye") while "NATO" is a
            # word ("a nay-toh"). Judging by the first letter got nine of ten initialisms
            # wrong -- "an FBI agent" -> "a FBI agent", "an MRI" -> "a MRI", "an XML file"
            # -> "a XML file" -- i.e. a grammar corrector introducing grammar errors into
            # text that was already right.
            #
            # No rule keyed on spelling can separate the two, so the user's own article
            # stands. A missed correction costs nothing; a false one corrupts.
            return m.group(0)
        correct = "an" if _wants_an(word) else "a"
        if art[0].isupper():
            correct = correct.capitalize()
        return f"{correct}{gap}{word}"

    return re.sub(r"(?<![&'./-])\b([Aa]n?)(\s+)([A-Za-z]+)", repl, text or "")
