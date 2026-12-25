"""How many BackSpaces take back a piece of typed text. Pure (stdlib only).

``len(text)`` counts code points, but one BackSpace can delete several of them, and each
extra press then deletes text that was there before the burst. So anything *some* major
toolkit removes with a single press counts as one:

* emoji sequences (ZWJ, skin tone, variation selector, keycap, tags, flags): Chromium
  (``backspace_state_machine.cc``), Qt (``QTextCursor::deletePreviousChar``) and GTK
  (Pango ``backspace_deletes_character``) delete the whole sequence;
* a letter of Latin, Cyrillic, Greek, Kana or Hangul with its combining marks: GTK does.

Where a toolkit deletes code point by code point instead, part of the burst is left
behind, which the user can see and finish by hand.

Marks of other scripts (Devanagari, Thai, Arabic, Hebrew, ...) count one each: GTK, Qt
and Chromium delete them one at a time. GNU readline is the known exception: it removes
a zero-width mark together with its base.
"""

from __future__ import annotations

import unicodedata
from typing import Any

# Scripts whose letter-plus-marks GTK deletes at once, by Unicode character name.
_WHOLE_CLUSTER_SCRIPTS = (
    "LATIN ", "CYRILLIC ", "GREEK ", "HIRAGANA ", "KATAKANA", "HANGUL ",
    "HALFWIDTH KATAKANA ", "HALFWIDTH HANGUL ", "FULLWIDTH LATIN ",
)
_PICTOGRAPHS_BELOW_EMOJI_PLANE = frozenset(
    (0xA9, 0xAE, 0x203C, 0x2049, 0x2122, 0x2139, 0x3030, 0x303D, 0x3297, 0x3299)
)
_ZWJ = "\u200d"


class CopiedAfterPartialTyping(RuntimeError):
    """Typing failed part-way or unknowably; the whole request is on the clipboard.

    ``system/diagnosis.py`` matches this class name.
    """

    maybe_partial = True


class PartialEraseError(RuntimeError):
    """An erase failed after some of its BackSpaces may already have been sent.

    How much is still on screen is unknown, so the same count must never be sent again.
    """


def send_backspaces(injector: Any, count: int) -> None:
    """Press BackSpace *count* times for an undo.

    Raises :class:`PartialEraseError` when the presses failed in a way that may have
    sent some of them (a timeout, a tool that died). ``FileNotFoundError`` and
    ``PermissionError`` pass through: the tool never started, so nothing was deleted.
    """
    try:
        sent = injector.inject_key_sequence(["BackSpace"] * count)
    except (FileNotFoundError, PermissionError):
        raise
    except Exception as exc:
        raise PartialEraseError("the backspaces may have been sent in part") from exc
    if sent is False:
        raise PartialEraseError("the injector reported that the backspaces failed")


def _is_flag_letter(cp: int) -> bool:
    return 0x1F1E6 <= cp <= 0x1F1FF


def _is_skin_tone(cp: int) -> bool:
    return 0x1F3FB <= cp <= 0x1F3FF


def _is_pictograph(ch: str) -> bool:
    if not ch:
        return False
    cp = ord(ch)
    if _is_flag_letter(cp) or _is_skin_tone(cp):
        return False
    if 0x1F000 <= cp <= 0x1FAFF or cp in _PICTOGRAPHS_BELOW_EMOJI_PLANE:
        return True
    return 0x2190 <= cp <= 0x2BFF and unicodedata.category(ch) in ("So", "Sm")


def _takes_marks(ch: str) -> bool:
    """True when a combining mark after *ch* goes away in the same BackSpace."""
    if _is_pictograph(ch) or unicodedata.category(ch) == "Sm":
        return True
    return unicodedata.category(ch)[0] == "L" and unicodedata.name(ch, "").startswith(
        _WHOLE_CLUSTER_SCRIPTS
    )


def backspace_count(text: str) -> int:
    """The number of BackSpaces that is safe for erasing *text*: never more than any
    toolkit above needs."""
    count = 0
    base = ""  # first code point of the current unit
    prev = ""
    flags = 0  # regional indicators in a row; they pair up into one flag
    for i, ch in enumerate(text):
        cp = ord(ch)
        flags = flags + 1 if _is_flag_letter(cp) else 0
        joins = bool(prev) and (
            (flags > 0 and flags % 2 == 0)
            or (prev == "\r" and ch == "\n")
            # Variation selectors, the keycap circle and emoji tag characters.
            or 0xFE00 <= cp <= 0xFE0F or 0xE0100 <= cp <= 0xE01EF
            or cp == 0x20E3 or 0xE0020 <= cp <= 0xE007F
            or (_is_skin_tone(cp) and _is_pictograph(base))
            # Combining marks, including the half-width kana voicing marks.
            or ((unicodedata.category(ch)[0] == "M" or cp in (0xFF9E, 0xFF9F))
                and _takes_marks(base))
            # Decomposed Hangul: a vowel or final consonant joins its syllable.
            or (0x1160 <= cp <= 0x11FF and 0x1100 <= ord(prev) <= 0x11FF)
        )
        if not joins and _is_pictograph(base) and _is_pictograph(ch) and prev == _ZWJ:
            count -= 1  # the joiner was counted on its own; it and *ch* are one unit
            joins = True
        # A joiner that turns out to join two pictographs keeps the first one as base.
        if not joins:
            count += 1
            next_is_pictograph = i + 1 < len(text) and _is_pictograph(text[i + 1])
            if not (ch == _ZWJ and next_is_pictograph and _is_pictograph(base)):
                base = ch
        prev = ch
    return count
