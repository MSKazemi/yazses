"""Focused-field role → format profile (pure) — ADR-v2-047.

Map an accessibility role/state to a formatting policy and apply it to dictated text. Pure and
deterministic; the role read comes from the platform accessibility layer.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

_PASSWORD = ("password", "passwordtext")
_NUMBER = ("spinbutton", "spin button", "number")
_SEARCH = ("search", "searchbox", "searchfield")
#: Marks a search field drops from the end of a query, ASCII and full-width Chinese.
_TRAILING_PUNCT = ".!?,;:。！？，、；："
#: What a number field keeps: digits, a sign that starts a word, a "." before a digit that
#: follows a digit or starts the number (".5"), and a "," between two digits.
_NUMBER_CHARS = re.compile(
    r"\d|(?<!\S)-(?=\.?\d)|(?:(?<=\d)|(?<![^\s-]))\.(?=\d)|(?<=\d),(?=\d)"
)
#: A lone comma in this shape groups thousands ("1,000"); "0,125" is a decimal.
_ONE_THOUSANDS = re.compile(r"-?[1-9]\d{0,2},\d{3}")


@dataclass(frozen=True)
class FormatProfile:
    """How to shape dictated text for a target field."""
    capitalize: bool = True
    trailing_punct: bool = True
    digits_only: bool = False
    refuse: bool = False       # never inject (e.g. a password field)


def profile_for_role(role, states=()) -> FormatProfile:
    """Map an accessibility role (+ optional state tokens) to a :class:`FormatProfile`. Pure."""
    r = (role or "").lower()
    st = {str(s).lower() for s in states}
    if any(p in r for p in _PASSWORD) or "password" in st:
        return FormatProfile(refuse=True)
    if any(n in r for n in _NUMBER) or "number" in st:
        return FormatProfile(capitalize=False, trailing_punct=False, digits_only=True)
    if any(s in r for s in _SEARCH):
        return FormatProfile(trailing_punct=False)
    return FormatProfile()


def _number_only(text: str) -> str:
    """The number in ``text``, keeping its sign and decimal mark. Pure."""
    out = "".join(_NUMBER_CHARS.findall(text))
    out = out[:1] + out[1:].replace("-", "")
    if "." in out and "," in out:
        # "1,234.5" and "1.234,5": the later mark is the decimal one.
        grouping = "," if out.rfind(".") > out.rfind(",") else "."
        out = out.replace(grouping, "")
    # A repeated mark is grouping ("1.000.000", "1,00,000"), not a decimal one.
    for mark in ".,":
        if out.count(mark) > 1:
            out = out.replace(mark, "")
    return out.replace(",", "") if _ONE_THOUSANDS.fullmatch(out) else out


def apply_profile(text: str, profile: FormatProfile):
    """Apply ``profile`` to ``text``. Returns the shaped text, or ``None`` to refuse. Pure."""
    if profile.refuse:
        return None
    if not text:
        return text
    if profile.digits_only:
        return _number_only(text)
    out = text
    if not profile.trailing_punct:
        out = out.rstrip()
        while out and out[-1] in _TRAILING_PUNCT:
            out = out[:-1].rstrip()
    if profile.capitalize and out:
        out = out[0].upper() + out[1:]
    return out
