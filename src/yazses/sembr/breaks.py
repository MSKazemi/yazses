"""Semantic line-break insertion (pure) — ADR-v2-111.

Break prose after sentence and major-clause boundaries so the source diffs cleanly. Pure regex/string
transformation; no model.
"""
from __future__ import annotations

import re

from yazses.sembr.abbrev import ends_sentence

_CLAUSE_WORDS = (
    "and", "but", "or", "so", "yet", "nor", "for", "because", "which", "while",
    "although", "though", "since", "whereas", "however", "therefore",
)
_COORD = re.compile(rf", +(?=(?:{'|'.join(_CLAUSE_WORDS)})\b)", re.IGNORECASE)


def _soft_wrap(line: str, max_len: int):
    out = []
    while len(line) > max_len:
        cut = line.rfind(" ", 0, max_len)
        if cut <= 0:
            break
        out.append(line[:cut])
        line = line[cut + 1:]
    out.append(line)
    return out


def _after_sentences(s: str, language: str) -> str:
    """Break after sentence terminators, but not after an abbreviation's full stop."""

    def sub(m: re.Match) -> str:
        i, j = m.start(), m.end()
        # Only the neighbouring words matter, so a short window is enough.
        if ends_sentence(s[max(0, i - 40):i + 1], s[j:j + 40], language):
            return m[1] + "\n"
        return m[0]

    return re.sub(r"([.!?\u061f]) +", sub, s)


def semantic_breaks(text: str, max_len=None, language: str = "en") -> str:
    """Insert newlines after sentence/clause boundaries; optionally soft-wrap long lines. Pure."""
    # Line breaks already in the text (a spoken "new line" / "new paragraph") are the
    # user's own and survive; each line is broken on its own.
    lines = (text or "").strip(" ").split("\n")
    return "\n".join(_break_line(line, max_len, language) for line in lines)


def _break_line(line: str, max_len, language: str) -> str:
    # Tabs are content (a spoken "tab key"), so only other whitespace is collapsed.
    s = re.sub(r"[^\S\t]+", " ", line.strip(" \r"))
    if not s:
        return ""
    s = _after_sentences(s, language)
    s = re.sub(r"([;:\u061b]) +", r"\1\n", s)  # after semicolons/colons (and the Arabic ؛)
    s = _COORD.sub(",\n", s)                    # before a comma-led clause word
    if max_len:
        lines = []
        for line in s.split("\n"):
            lines.extend(_soft_wrap(line, max_len))
        s = "\n".join(lines)
    return s
