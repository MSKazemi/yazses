"""Injection undo/redo timeline (pure) — ADR-v2-089.

Record YazSes injections and compute the backspace/retype delta to undo/redo them across bursts.
Pure and deterministic; the injector applies the delta.
"""
from __future__ import annotations

import re
from collections import deque
from dataclasses import dataclass

from yazses.inject.erase import backspace_count

#: Bursts kept for undo. The daemon records every dictation and runs for days.
MAX_EVENTS = 500


@dataclass(frozen=True)
class UndoOp:
    """The edit to apply: press ``backspaces`` then type ``insert``."""
    backspaces: int
    insert: str


class InjectionTimeline:
    """A ring of injection events supporting word/sentence/burst undo and redo. Pure state."""

    def __init__(self, max_events: int = MAX_EVENTS) -> None:
        # live injected strings, oldest first; the oldest drops off when full
        self._events: deque[str] = deque(maxlen=max_events)
        self._redo: list = []     # removed fragments, for redo

    def record(self, text: str) -> None:
        """Record an injected string (clears the redo stack)."""
        if text:
            self._events.append(text)
            self._redo.clear()

    def text(self) -> str:
        """The concatenation of live events (for inspection/tests)."""
        return "".join(self._events)

    def newest(self) -> str:
        """The newest live event ("" if none)."""
        return self._events[-1] if self._events else ""

    def undone_length(self) -> int:
        """Characters the latest :meth:`undo` took off the newest event (0 if none)."""
        return len(self._redo[-1]) if self._redo else 0

    def clear(self) -> None:
        """Forget both stacks: the window or caret changed, so no delta applies."""
        self._events.clear()
        self._redo.clear()

    def replace_last(self, old: str, new: str) -> bool:
        """Rewrite the newest event from *old* to *new* (``""`` removes it).

        For an edit made outside this timeline that shortened the newest burst on
        screen (Interruptible Proofreading erases its tail). Without it the next
        "undo burst" would press as many backspaces as the burst *used* to have and
        delete text before it. Applies only when the newest event is exactly *old*;
        returns whether it did. Clears the redo stack, as :meth:`record` does.
        """
        if not self._events or self._events[-1] != old:
            return False
        if new:
            self._events[-1] = new
        else:
            self._events.pop()
        self._redo.clear()
        return True

    def _trailing_count(self, last: str, scope: str) -> int:
        if scope in ("last", "burst", "all"):
            return len(last)
        if scope == "word":
            m = re.search(r"\s*\S+\s*$", last)
            return len(m.group()) if m else len(last)
        if scope == "sentence":
            # Look for the boundary BEFORE the final sentence, ignoring the terminator
            # that ends the burst itself. Searching the whole string finds that trailing
            # "." instead, and the old guard (`idx < len(last) - 1`) then rejected it and
            # fell back to deleting the entire burst:
            #
            #     "One. Two three."  ->  15 backspaces, everything gone
            #     "One. Two three"   ->  11 backspaces, leaving "One."   (correct)
            #
            # So "undo that sentence" worked only on a burst whose last sentence had no
            # terminator -- and dictation ends sentences with one, whether from voice
            # punctuation or from Whisper's own. The common case was the broken one.
            body = last.rstrip()
            if body and body[-1] in ".!?":
                body = body[:-1]
            idx = max(body.rfind("."), body.rfind("!"), body.rfind("?"))
            return len(last) - idx - 1 if idx >= 0 else len(last)
        return len(last)

    def peek_undo(self, scope: str = "last"):
        """The :class:`UndoOp` that :meth:`undo` would return — **without mutating**.

        `undo()` mutates as it reports, so asking it what to do *is* doing it. A
        caller that then fails to apply the keystrokes has already lost the
        history, and the next undo silently targets the wrong text. Peeking
        first lets the caller inject and only then commit, which is the only
        ordering that survives a failed injection.

        Same trap the dictation ledger had; see `commands/revise.py`.
        """
        if not self._events:
            return None
        last = self._events[-1]
        fragment = last[len(last) - self._trailing_count(last, scope):]
        return UndoOp(backspaces=backspace_count(fragment), insert="")

    def peek_redo(self):
        """The :class:`UndoOp` that :meth:`redo` would return — **without mutating**."""
        if not self._redo:
            return None
        return UndoOp(backspaces=0, insert=self._redo[-1])

    def undo(self, scope: str = "last"):
        """Undo the last word/sentence/burst; returns an :class:`UndoOp`, or ``None``. Pure state.

        Mutates. Call :meth:`peek_undo` first if the caller has to do something
        fallible (like injecting keystrokes) before the change is real.
        """
        if not self._events:
            return None
        last = self._events[-1]
        n = self._trailing_count(last, scope)
        fragment = last[len(last) - n:]
        remaining = last[:len(last) - n]
        if remaining:
            self._events[-1] = remaining
        else:
            self._events.pop()
        self._redo.append(fragment)
        return UndoOp(backspaces=backspace_count(fragment), insert="")

    def redo(self):
        """Re-insert the last undone fragment; returns an :class:`UndoOp`, or ``None``. Pure state."""
        if not self._redo:
            return None
        fragment = self._redo.pop()
        self._events.append(fragment)
        return UndoOp(backspaces=0, insert=fragment)

_NUMBER_WORDS = {
    "one": 1, "two": 2, "three": 3, "four": 4, "five": 5,
    "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10,
}

# Spoken scope -> the `scope` argument :meth:`InjectionTimeline.undo` already takes.
_SCOPE_WORDS = {
    "word": "word", "words": "word",
    "sentence": "sentence", "sentences": "sentence",
    "burst": "burst", "bursts": "burst",
    "everything": "all", "all": "all",
}

# Whole-utterance undo/redo commands, normalized (lower, stripped, trailing sentence
# punctuation removed). Anchored at both ends for the same reason `_SCRATCH_RE` in
# commands/revise.py is: "undo" is an ordinary English word, and "click undo", "I need
# to undo that" or "press control z to undo" are things a person dictates and expects
# to see typed. A pattern that merely has to *end* the utterance obeys all of them.
_TIMELINE_RE = re.compile(
    r"^(?P<action>undo|redo)"
    r"(?:\s+(?:that|this))?"
    r"(?:\s+(?:the\s+)?last)?"
    r"(?:\s+(?P<count>\d+|one|two|three|four|five|six|seven|eight|nine|ten))?"
    r"(?:\s+(?P<scope>words?|sentences?|bursts?|everything|all))?"
    r"$"
)

MAX_REPEAT = 10


def parse_timeline_command(text: str):
    """Parse a whole-utterance timeline command.

    Returns ``(action, count, scope)`` — e.g. ``("undo", 2, "word")`` for "undo two
    words" — or ``None`` when the utterance is ordinary dictation. ``scope`` is one of
    the values :meth:`InjectionTimeline.undo` accepts. Pure.
    """
    if not text:
        return None
    norm = text.strip().lower().rstrip(".?!,\u2026").strip()
    m = _TIMELINE_RE.match(norm)
    if not m:
        return None

    raw_count = m.group("count")
    if raw_count is None:
        count = 1
    elif raw_count.isdigit():
        count = int(raw_count)
    else:
        count = _NUMBER_WORDS[raw_count]
    # A misheard number must not turn into a thousand backspaces at the injector.
    count = max(1, min(count, MAX_REPEAT))

    scope = _SCOPE_WORDS.get(m.group("scope") or "", "last")
    return (m.group("action"), count, scope)
