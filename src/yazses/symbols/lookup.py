"""Spoken symbol/emoji → Unicode (pure) — ADR-v2-055.

Replace spoken symbol/emoji names with their Unicode character from a curated table, longest
phrase first, word-boundary protected. Pure and deterministic; no dependency.
"""
from __future__ import annotations

import re

# Curated spoken-name → character table. Multi-word names are matched before their prefixes.
_SYMBOLS = {
    "shrug emoji": "🤷",
    "thumbs up emoji": "👍",
    "thumbs down emoji": "👎",
    "thumbs up": "👍",
    "thumbs down": "👎",
    "laughing emoji": "😂",
    "crying emoji": "😢",
    "smile emoji": "🙂",
    "heart emoji": "❤️",
    "fire emoji": "🔥",
    "rocket emoji": "🚀",
    "star emoji": "⭐",
    "check mark": "✓",
    "checkmark": "✓",
    "cross mark": "✗",
    "x mark": "✗",
    "warning sign": "⚠️",
    "right arrow": "→",
    "left arrow": "←",
    "up arrow": "↑",
    "down arrow": "↓",
    "degree sign": "°",
    "bullet point": "•",
    "bullet": "•",
    "ellipsis": "…",
    "em dash": "—",
    "en dash": "–",
    "copyright sign": "©",
    "registered sign": "®",
    "trademark sign": "™",
    "euro sign": "€",
    "pound sign": "£",
    "yen sign": "¥",
    "section sign": "§",
    "plus minus sign": "±",
    "times sign": "×",
    "divide sign": "÷",
    "not equal sign": "≠",
    "less than or equal": "≤",
    "greater than or equal": "≥",
    "infinity sign": "∞",
    "arrow right": "→",
    "arrow left": "←",
}

# Longest phrase first so "thumbs up emoji" wins over "thumbs up".
_PHRASES = sorted(_SYMBOLS, key=len, reverse=True)
_ALT = "|".join(re.escape(p) for p in _PHRASES)
# A name that labels a key or button ("the right arrow key", "up arrow and down arrow
# keys") or takes a possessive is a noun being talked about, not a character to insert.
_NOUN_USE = (
    r"(?:(?:\s*,\s*|\s+(?:and|or)\s+)(?:the\s+)?(?:" + _ALT + r"))*"
    r"[\s-]+(?:keys?|buttons?)\b|['\u2019]s\b"
)
# Atomic: once the longest phrase matches, a noun use must not fall back to a shorter one
# inside it ("thumbs up emoji button" is not "thumbs up" followed by " emoji button").
_PATTERN = re.compile(r"\b(?>(" + _ALT + r")\b)(?!" + _NOUN_USE + r")", re.IGNORECASE)


def apply_symbols(text: str) -> str:
    """Replace spoken symbol/emoji names in ``text`` with their character. Pure."""
    if not text:
        return text
    return _PATTERN.sub(lambda m: _SYMBOLS[m.group(1).lower()], text)
