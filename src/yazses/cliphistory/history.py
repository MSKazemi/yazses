"""Clipboard ring buffer + spoken-reference resolver (pure) — ADR-v2-060.

A bounded, newest-first clipboard history and a resolver that maps a spoken recall to one entry.
Pure and deterministic; the OS clipboard I/O and injection happen elsewhere.
"""
from __future__ import annotations

import re

_URL = re.compile(r"https?://\S+")
_EMAIL = re.compile(r"\S+@\S+\.\S+")
# "the last thing I copied a second ago": a time, not the second entry.
_AGO = re.compile(r"\b(?:a|one|few|\d+) (?:split )?seconds? (?:ago|back)\b")
# Phrases that hold "last" but do not mean the newest entry.
_LAST_BUT = re.compile(r"\b(?:last|latest) but (one|two|three)\b")
_NEXT_TO_LAST = re.compile(r"\b(?:next to (?:the )?(?:last|latest)|penultimate)\b")
_BUT = {"one": 1, "two": 2, "three": 3}
# ordinal word → index in the newest-first list. The numbered ordinals come first: "second
# to last" and "second most recent" also contain the words that mean the newest entry.
_ORDINALS = (
    ("second", 1), ("third", 2), ("fourth", 3), ("fifth", 4),
    ("most recent", 0), ("last", 0), ("latest", 0),
)


class ClipboardRing:
    """A bounded, consecutive-dedup clipboard history (newest first)."""

    def __init__(self, capacity: int = 20) -> None:
        self._cap = max(1, capacity)
        self._items: list = []

    def add(self, text: str) -> None:
        """Record a copy. Ignores empties and consecutive duplicates; caps at capacity."""
        if not text:
            return
        if self._items and self._items[0] == text:
            return
        self._items.insert(0, text)
        del self._items[self._cap:]

    def items(self) -> list:
        """The history, newest first."""
        return list(self._items)


def resolve_reference(query: str, items):
    """Resolve a spoken clipboard recall to one entry (newest-first ``items``), or ``None``. Pure.

    A keyword filter (url/link, email) narrows the history first. Within what is left it
    understands ordinals (last/second/…, "last but one"), "first/oldest", "second oldest"
    (counted from the oldest end) and "number N"; the default is the most recent entry.
    """
    q = _AGO.sub("", (query or "").lower())

    if "url" in q or "link" in q:
        items = [it for it in items or () if _URL.search(it)]
    elif "email" in q:
        items = [it for it in items or () if _EMAIL.search(it)]
    if not items:
        return None

    idx = _ordinal_index(q)
    if "oldest" in q:
        idx = idx or 0  # "the oldest", "the last of the oldest"
        return items[-1 - idx] if idx < len(items) else None
    if idx is not None:
        return items[idx] if idx < len(items) else None
    if "first" in q:
        return items[-1]

    m = re.search(r"\b(\d+)\b", q)
    if m:
        n = int(m.group(1)) - 1
        return items[n] if 0 <= n < len(items) else None

    return items[0]


def _ordinal_index(q: str) -> int | None:
    """The position an ordinal names, counted from 0, or ``None`` when there is none."""
    but = _LAST_BUT.search(q)
    if but:
        return _BUT[but.group(1)]
    if _NEXT_TO_LAST.search(q):
        return 1
    return next((idx for word, idx in _ORDINALS if word in q), None)
