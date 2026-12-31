"""Relative-date resolution (pure) — ADR-v2-057.

Replace spoken relative-date expressions with concrete formatted dates, resolved against an
injected ``now`` (so the function is pure and deterministically testable). Stdlib datetime only.
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta

_WEEKDAYS = {
    "monday": 0, "tuesday": 1, "wednesday": 2, "thursday": 3, "friday": 4,
    "saturday": 5, "sunday": 6,
}
_WD_ALT = "|".join(_WEEKDAYS)

# A possessive names something belonging to the day ("today's agenda"), and a date in its
# place reads "Fri Jul 10 2026's", so the spoken words stay.
_NO_POSSESSIVE = r"(?!['\u2019]s\b)"
_NO_SPAN = r"(?!['\u2019]s?\s+(?:time|worth|notice)\b)"


def _in_a_name(m: re.Match) -> bool:
    """A capital mid-sentence marks a title ("USA Today"), not a date. Pure."""
    if m.group(0) != m.group(0).capitalize():
        return False
    before = m.string[: m.start()].rstrip(" \t\"'\u201c\u2018([{-\u2014")
    return bool(before) and before[-1] not in ".!?\u2026:;\n"


def _fmt(d: datetime) -> str:
    """Format a date as e.g. 'Fri Jul 10 2026' (no zero-padded day). Pure."""
    return f"{d:%a %b} {d.day} {d:%Y}"


def resolve_temporal(text: str, now: datetime) -> str:
    """Replace relative-date expressions in ``text`` with concrete dates. Pure.

    Handles today/tomorrow/yesterday, this/next <weekday>, and "in N days/weeks".
    Possessives and a title-cased day word inside a sentence are left as spoken.
    """
    if not text:
        return text

    def next_wd(m: re.Match) -> str:
        wd = _WEEKDAYS[m.group(1).lower()]
        days = (wd - now.weekday()) % 7 or 7      # strictly the upcoming one
        return _fmt(now + timedelta(days=days))

    def this_wd(m: re.Match) -> str:
        wd = _WEEKDAYS[m.group(1).lower()]
        return _fmt(now + timedelta(days=(wd - now.weekday()) % 7))

    def offset(m: re.Match, unit: str) -> str:
        try:
            return _fmt(now + timedelta(**{unit: int(m.group(1))}))
        except (OverflowError, ValueError):   # past the calendar: keep the spoken words
            return m.group(0)

    def in_days(m: re.Match) -> str:
        return offset(m, "days")

    def in_weeks(m: re.Match) -> str:
        return offset(m, "weeks")

    def relative(days: int):
        date = _fmt(now + timedelta(days=days))
        return lambda m: m.group(0) if _in_a_name(m) else date

    out = re.sub(rf"\bnext ({_WD_ALT})\b{_NO_POSSESSIVE}", next_wd, text, flags=re.IGNORECASE)
    out = re.sub(rf"\bthis ({_WD_ALT})\b{_NO_POSSESSIVE}", this_wd, out, flags=re.IGNORECASE)
    out = re.sub(rf"\bin (\d+) days?\b{_NO_SPAN}", in_days, out, flags=re.IGNORECASE)
    out = re.sub(rf"\bin (\d+) weeks?\b{_NO_SPAN}", in_weeks, out, flags=re.IGNORECASE)
    for word, days in (("tomorrow", 1), ("yesterday", -1), ("today", 0)):
        out = re.sub(
            rf"\b{word}\b{_NO_POSSESSIVE}", relative(days), out, flags=re.IGNORECASE
        )
    return out
