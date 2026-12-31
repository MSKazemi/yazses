"""Spoken find-and-replace command parsing + apply (pure) — ADR-v2-068.

Parse "replace every X with Y" style commands into a :class:`ReplaceOp` and apply it to text for
previews/tests. Deterministic and dependency-free; the live-editor backend lives elsewhere.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

_CMD = re.compile(
    r"^(replace|change|substitute|swap),?\s+"
    r"(?:(every|all|each|the\s+first|first|the\s+next|next|one),?\s+)?"
    r"(.+?)\s*$",
    re.IGNORECASE,
)
# The separator each verb takes in English, tried before any other. "to", "for" and "by"
# are common inside the phrases themselves ("thank you for coming", "Call to Action"), so
# the first of the four words is not necessarily the one that separates them.
_SEPARATORS = {
    "replace": ("with", "with|to|for|by"),
    "change": ("to", "with|to|for|by"),
    "substitute": ("with", "for", "with|to|for|by"),
    "swap": ("with", "for", "with|to|for|by"),
}
_SINGULAR = {"first", "the first", "next", "the next", "one"}


@dataclass(frozen=True)
class ReplaceOp:
    """A find/replace: replace ``find`` with ``replace`` (all or first, case-sensitive or not)."""
    find: str
    replace: str
    all: bool = True
    case_sensitive: bool = False


def _strip_quotes(s: str) -> str:
    s = s.strip()
    if len(s) >= 2 and s[0] in "\"'" and s[-1] == s[0]:
        return s[1:-1]
    return s


#: A closing full stop that is part of the last word: "e.g.", "D.C.", "etc.", "Inc.".
_ABBREVIATION_END = re.compile(
    r"(?<![\w.])(?:(?:[^\W\d_]\.){2,}|(?:etc|inc|ltd|corp|jr|sr)\.)$", re.IGNORECASE
)


def strip_closing_stop(text: str) -> str:
    """Drop the decoder's closing full stop, but not an abbreviation's own. Pure."""
    if _ABBREVIATION_END.search(text):
        return text
    return re.sub(r"(?<=[\w\"'])[.\u2026]$", "", text)


def parse_replace_command(text: str):
    """Parse a spoken find-and-replace command into a :class:`ReplaceOp`, or ``None``. Pure."""
    # The decoder's closing full stop is not part of the replacement; quote it to keep it.
    raw = (text or "").strip()
    t = strip_closing_stop(raw)
    case_sensitive = False
    m = re.search(r"\s+case[- ]sensitive(?:ly)?\s*$", t, re.IGNORECASE)
    if m:
        case_sensitive = True
        t = t[:m.start()].strip()

    match = _CMD.match(t)
    if not match:
        return None
    verb, scope, rest = match.group(1).lower(), match.group(2), match.group(3)
    for separator in _SEPARATORS[verb]:
        parts = re.match(rf"(.+?)\s+({separator})\s+(.+)$", rest, re.IGNORECASE)
        if parts:
            break
    else:
        return None
    find, replace = parts.group(1), parts.group(3)
    if verb == "substitute" and parts.group(2).lower() == "for":
        find, replace = replace, find  # "substitute butter for margarine" puts butter in
    find = _strip_quotes(find.rstrip(",") or find)
    replace = _strip_quotes(replace)
    if not find:
        return None
    # "replace Dr with Dr.": without its stop this changes nothing, so the stop was meant.
    if replace == find and raw.endswith(f"{replace}."):
        replace += "."
    all_ = not (scope and scope.lower() in _SINGULAR)
    return ReplaceOp(find=find, replace=replace, all=all_, case_sensitive=case_sensitive)


def apply_replace(op: ReplaceOp, text: str) -> str:
    """Apply a :class:`ReplaceOp` to ``text`` (literal find). Pure — used for previews/tests."""
    flags = 0 if op.case_sensitive else re.IGNORECASE
    count = 0 if op.all else 1
    return re.sub(re.escape(op.find), op.replace.replace("\\", "\\\\"), text,
                  count=count, flags=flags)
