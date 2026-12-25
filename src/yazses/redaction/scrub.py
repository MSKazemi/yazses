"""Structured PII/secret detection + masking (pure) — ADR-v2-046.

Dependency-free detectors (regex + Luhn checksum) for the highest-risk structured secrets, run
on the injection path so a spoken card number / SSN / key never lands in the wrong window.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

_EMAIL = re.compile(r"\b[\w.+-]+@[\w-]+\.[\w.-]+\b")
_SSN = re.compile(r"\b\d{3}-\d{2}-\d{4}\b")
_IPV4 = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b")
_PHONE = re.compile(r"\b(?:\+?\d[\s-]?){9,14}\d\b")
# A North American number as a decoder writes it with brackets or dots, which the rule above
# cannot cross. Only the 3-3-4 layout, so versions, amounts and addresses do not match.
_NANP = re.compile(
    r"(?<![\w.])(?:\+?1[ .-]?)?(?:\(\d{3}\) ?\d{3}[ .-]|\d{3}\.\d{3}\.)\d{4}(?!\w|\.\d)"
)
# Common secret-key shapes: OpenAI sk-, AWS AKIA, GitHub ghp_/gho_, generic long hex.
_KEY = re.compile(r"\b(?:sk-[A-Za-z0-9]{16,}|AKIA[0-9A-Z]{12,}|gh[po]_[A-Za-z0-9]{16,})\b")
# A run of digit groups joined by single spaces/dashes; cards are looked for inside it.
_DIGIT_RUN = re.compile(r"\b\d(?:[ -]?\d)*\b")
# The same, but the groups may also be separated by dots or commas.
_PUNCTUATED_RUN = re.compile(r"\b\d(?:(?:[.,] ?|[ -])?\d)*\b")
# Issuer prefix ranges (as strings of equal width) and the lengths each one issues.
_ISSUERS = (
    ("4", "4", (13, 16, 19)),                   # Visa
    ("51", "55", (16,)),                        # Mastercard
    ("2221", "2720", (16,)),                    # Mastercard
    ("34", "34", (15,)),                        # American Express
    ("37", "37", (15,)),                        # American Express
    ("300", "305", (14, 16, 17, 18, 19)),       # Diners Club
    ("36", "36", (14, 15, 16, 17, 18, 19)),     # Diners Club
    ("38", "39", (14, 16, 17, 18, 19)),         # Diners Club
    ("3528", "3589", (16, 17, 18, 19)),         # JCB
    ("6011", "6011", (16, 17, 18, 19)),         # Discover
    ("644", "649", (16, 17, 18, 19)),           # Discover
    ("65", "65", (16, 17, 18, 19)),             # Discover
    ("62", "62", (16, 17, 18, 19)),             # UnionPay
)
# How printed cards are grouped. Dots and commas also separate ordinary lists.
_CARD_LAYOUTS = {(4, 4, 4, 4), (4, 4, 4, 4, 3), (4, 6, 5), (4, 6, 4)}


@dataclass(frozen=True)
class RedactionResult:
    """Masked text plus the categories that were found."""
    text: str
    redactions: list


def _luhn(digits: str) -> bool:
    """Luhn checksum over a pure digit string. Pure."""
    if len(digits) < 13:
        return False
    total = 0
    for i, ch in enumerate(reversed(digits)):
        d = int(ch)     # not ord(): \d also matches Persian, Arabic-Indic, ... digits
        if i % 2 == 1:
            d *= 2
            if d > 9:
                d -= 9
        total += d
    return total % 10 == 0


def _issued(digits: str) -> bool:
    """Luhn-valid, with a known issuer prefix and a length that issuer uses. Pure."""
    plain = "".join(str(int(ch)) for ch in digits)
    return _luhn(plain) and any(
        len(plain) in lengths and low <= plain[: len(low)] <= high
        for low, high, lengths in _ISSUERS
    )


def _merge(spans: list, start: int, end: int) -> None:
    """Add a span found at or after the last one, joining the two if they overlap. Pure."""
    if spans and start < spans[-1][1]:
        spans[-1] = (spans[-1][0], max(spans[-1][1], end))
    else:
        spans.append((start, end))


def _punctuated_card_spans(run: str) -> list:
    """``(start, end)`` spans of a card written with dots or commas. Pure.

    Stricter than :func:`_card_spans`, because "2024, 2025, 2026" is an ordinary list:
    the groups must be laid out like a card (or be single digits) and carry an issuer
    prefix and length as well as the checksum.

    Single digits with a decimal point and some other separator are readings
    ("4.1, 3.7, 5.2"), and a long enough list of them nearly always holds a window
    that passes all of those, so such a window is not a card.
    """
    groups = list(re.finditer(r"\d+", run))
    spans: list = []
    for i, first in enumerate(groups):
        digits = ""
        sizes: tuple = ()
        end = None
        separators: set = set()
        previous = None
        for g in groups[i:]:
            digits += g.group()
            sizes += (len(g.group()),)
            if previous is not None:
                separators.add(run[previous:g.start()])
            previous = g.end()
            if len(digits) > 19:
                break
            single = set(sizes) == {1}
            if single and "." in separators and len(separators) > 1:
                break
            if (single or sizes in _CARD_LAYOUTS) and _issued(digits):
                end = g.end()
        if end is not None:
            _merge(spans, first.start(), end)
    return spans


def _card_spans(run: str) -> list:
    """``(start, end)`` spans of ``run`` that hold a card number. Pure.

    A card dictated with its expiry or CVV is one longer digit run, so looking only at
    the whole run let the number through. Every window of whole groups is checked, and
    overlapping hits are merged so no part of a matching number is left behind.

    A card read out digit by digit is a run of one-digit groups. Those windows need an
    issuer prefix and length too, since a list of digits passes Luhn one time in ten.
    """
    groups = list(re.finditer(r"\d+", run))
    if _luhn("".join(g.group() for g in groups)) and sum(len(g.group()) for g in groups) <= 19:
        return [(0, len(run))]
    spans: list = []
    for i, first in enumerate(groups):
        spoken = len(first.group()) == 1
        if not spoken and len(first.group()) < 4:   # no card layout starts this short
            continue
        matches = _issued if spoken else _luhn
        digits = ""
        end = None
        for g in groups[i:]:
            if spoken and len(g.group()) != 1:
                break
            digits += g.group()
            if len(digits) > 19:
                break
            if matches(digits):
                end = g.end()
        if end is not None:
            _merge(spans, first.start(), end)
    return spans


def redact(text: str, mode: str = "mask") -> RedactionResult:
    """Detect structured secrets and mask them (or just report them). Pure.

    ``mode="mask"`` replaces each hit with ``[CATEGORY]``; any other mode leaves the text intact
    and only reports the categories found (for a hold-and-confirm flow).
    """
    found: list = []
    out = text or ""

    def sub(pattern, tag, s):
        def repl(_m):
            if tag not in found:
                found.append(tag)
            return f"[{tag}]"
        return pattern.sub(repl, s)

    # Cards first (validate Luhn on the digits only).
    # This has to stay ahead of the phone rule, which would take only part of a card.
    def card_sub(pattern, spans, s):
        def repl(m):
            run = m.group(0)
            for start, end in reversed(spans(run)):
                if "CARD" not in found:
                    found.append("CARD")
                run = f"{run[:start]}[CARD]{run[end:]}"
            return run
        return pattern.sub(repl, s)

    out = card_sub(_DIGIT_RUN, _card_spans, out)
    out = card_sub(_PUNCTUATED_RUN, _punctuated_card_spans, out)
    out = sub(_KEY, "KEY", out)
    out = sub(_SSN, "SSN", out)
    out = sub(_EMAIL, "EMAIL", out)
    out = sub(_IPV4, "IP", out)
    out = sub(_NANP, "PHONE", out)
    out = sub(_PHONE, "PHONE", out)

    if mode == "mask":
        return RedactionResult(text=out, redactions=found)
    # non-mask ("hold"): report categories but return the original text untouched
    return RedactionResult(text=text or "", redactions=found)
