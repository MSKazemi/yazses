"""Staged dictation: speak → review → commit (#294).

Every transcript types straight into the focused app. For prose that is the whole
point of hold-to-talk. For **code and terminal input it is the wrong default**,
because a mis-transcribed token is not a typo you skim past — it is a command you
did not mean to run, or a symbol that does not exist.

Staged mode puts an explicit review step in between: bursts accumulate in a
buffer, you look at it, and the *commit* is the thing that types.

## Why this is not "just use the clipboard"

The clipboard path exists already — it is what the no-text-target guard falls back
to — but it is a **failure** path, not a workflow. Staged mode is chosen
deliberately, is visible while you speak, and puts correction *before* anything
reaches the target application. That last part is the point: `scratch that` is
already too late when the wrong text is in your editor.

## The decisions this module makes

The issue left two things open. Both are decided here, and both are decided the
same way — **the review step must not be defeatable by the very mis-transcription
it exists to catch.**

1. **Commit is deterministic by default, spoken only if asked for.** A spoken
   commit inside a buffer whose purpose is catching mis-recognition has an obvious
   failure mode: prose mis-heard as "commit" types the buffer early, which is
   exactly the accident staged mode was turned on to prevent. So the default path
   is an explicit action (`yazses staged commit`, the tray, or a key), and the
   spoken phrase is opt-in via `[staged] spoken_commit`. When it *is* on, the
   grammar is anchored at both ends like `commands/revise.py::_SCRATCH_RE` — "commit"
   is an ordinary word, and a suffix match would swallow "git commit" instead of
   staging it.

2. **While something is pending, revision edits the buffer, not the document.**
   "scratch that" during staged mode drops the last staged chunk. Editing already
   committed text would be a different, more surprising action reached by the same
   words, and the buffer is the thing the user is looking at.

The asymmetry that drives both: a **missed** commit is visible and costs one more
action, while a **premature** commit has already typed into your terminal.

Pure and dependency-free — no I/O, no clock, no Qt. The daemon owns an instance and
the overlay renders :meth:`StagedBuffer.preview`.
"""

from __future__ import annotations

import re
import threading
from dataclasses import dataclass, field
from enum import Enum

from yazses.postprocess.cjk import count_words, needs_space

# Anchored at both ends: a suffix match would turn "git commit" into a commit and
# "let's discard that idea" into a discard. Whole utterance or nothing.
_COMMIT_RE = re.compile(
    r"^\s*(commit(?: that| it| this)?|send it|type it|paste it)[.!]?\s*$", re.IGNORECASE
)
_DISCARD_RE = re.compile(
    r"^\s*(discard(?: that| it| this)?|throw (?:that|it) away|clear the buffer)[.!\u2026]*\s*$",
    re.IGNORECASE,
)
_UNDO_RE = re.compile(
    r"^\s*(scratch that|undo that|take that back)[.!\u2026]*\s*$", re.IGNORECASE
)


#: What "new line", "new paragraph" and "tab key" turn into.
_BREAKS = "\n\t"


class StagedAction(Enum):
    """What an utterance means while staged mode is active."""

    STAGE = "stage"        # ordinary dictation → append to the buffer
    COMMIT = "commit"      # type the buffer into the focused app and clear it
    DISCARD = "discard"    # drop everything pending
    UNDO = "undo"          # drop the last staged chunk


@dataclass
class CommitResult:
    """The outcome of a commit attempt."""

    text: str
    committed: bool
    #: Exactly the bursts :attr:`text` was joined from, for putting them back.
    chunks: tuple[str, ...] = ()

    @property
    def is_empty(self) -> bool:
        return not self.committed


def classify(text: str, *, spoken_commands: bool) -> StagedAction:
    """What does this utterance mean in staged mode?

    With ``spoken_commands`` off, everything is :attr:`StagedAction.STAGE` — the
    buffer can then only be committed by an explicit action, which is the default
    precisely because a spoken commit can be triggered by a mis-transcription.

    ``undo`` is recognised either way: it only ever *removes* pending text, so the
    failure mode of a false positive is one repeated sentence, not text typed into
    a terminal.
    """
    if _UNDO_RE.match(text or ""):
        return StagedAction.UNDO
    if not spoken_commands:
        return StagedAction.STAGE
    if _COMMIT_RE.match(text or ""):
        return StagedAction.COMMIT
    if _DISCARD_RE.match(text or ""):
        return StagedAction.DISCARD
    return StagedAction.STAGE


def join_chunks(chunks: list[str]) -> str:
    """Join staged bursts the way successive dictations would have been typed.

    Mirrors `postprocess/spacing.py`: one separating space, suppressed before
    closing punctuation and where `postprocess/cjk.py::needs_space` says an unspaced
    script takes none (between two Han clauses, around a full-width mark), so a
    staged burst reads identically to an unstaged one.

    A spoken line break or tab between two bursts is kept. One at either end of the
    result is not: a trailing newline would press Enter and submit the text.
    """
    out = ""
    for chunk in chunks:
        piece = chunk.strip(" \r")
        if not piece:
            continue
        if not out:
            out = piece
            continue
        if (
            out[-1] in _BREAKS
            or piece[0] in _BREAKS
            or piece[0] in ",.;:!?)]}"
            or not needs_space(out, piece)
        ):
            out += piece
        else:
            out += " " + piece
    return out.strip()


def untyped_chunks(chunks: list[str], typed: str) -> list[str] | None:
    """*chunks* without the leading text already *typed*, burst boundaries intact.

    Whitespace is ignored when matching, because typing changes it (joins, paced
    clauses). None when *typed* is not how the chunks begin.
    """
    wanted = "".join(typed.split())
    pos = 0
    for index, chunk in enumerate(chunks):
        for offset, char in enumerate(chunk):
            if pos == len(wanted):
                break
            if char.isspace():
                continue
            if char != wanted[pos]:
                return None
            pos += 1
        else:
            continue
        rest = [chunk[offset:].lstrip(" \r"), *chunks[index + 1:]]
        break
    else:
        if pos != len(wanted):
            return None
        rest = []
    # A break left at the front has nothing left to follow.
    while rest and not rest[0].strip():
        del rest[0]
    return rest


@dataclass
class StagedBuffer:
    """Pending dictation, awaiting review.

    Chunks are kept separately rather than as one string so "scratch that" can
    remove exactly the last burst — which is what the user means by it, and what
    a single concatenated string cannot support.

    The hotkey pipeline and the IPC thread (CLI, tray) both change the buffer, so
    every change is made under ``_lock``. It is a leaf lock: nothing else is called
    or acquired that could block while it is held.
    """

    chunks: list[str] = field(default_factory=list)
    _lock: threading.Lock = field(
        default_factory=threading.Lock, init=False, repr=False, compare=False
    )

    # ---- state ----

    @property
    def is_empty(self) -> bool:
        return not any(c.strip() for c in self.chunks)

    @property
    def text(self) -> str:
        """Everything pending, as it would be typed."""
        return join_chunks(self.chunks)

    def preview(self, *, max_chars: int = 240) -> str:
        """What the overlay shows. Truncated from the *left*.

        The tail is where the words you just said are, and that is what you are
        checking; an ellipsis at the front says plainly that there is more above.
        """
        full = self.text
        if len(full) <= max_chars:
            return full
        return "…" + full[-(max_chars - 1):]

    # ---- transitions ----

    def stage(self, text: str) -> bool:
        """Add one burst; False when there was nothing to add.

        Blank input is not a chunk, since it would make undo a no-op. A line break
        or tab is one once there is text for it to follow.
        """
        if not text:
            return False
        with self._lock:
            if not text.strip() and (self.is_empty or not any(c in text for c in _BREAKS)):
                return False
            self.chunks.append(text)
        return True

    def undo(self) -> bool:
        """Drop the most recent chunk. False when there was nothing to drop."""
        with self._lock:
            if not self.chunks:
                return False
            self.chunks.pop()
        return True

    def discard(self) -> str:
        """Drop everything, returning what was thrown away (for the notification)."""
        with self._lock:
            text = self.text
            self.chunks.clear()
        return text

    def requeue(self, chunks: list[str]) -> None:
        """Put undelivered *chunks* back, in front of anything staged since."""
        with self._lock:
            self.chunks[:0] = chunks

    def discard_sent(self, sent: list[str]) -> None:
        """Drop the chunks of *sent* (an earlier copy of :attr:`chunks`), nothing newer.

        For a delivery slow enough that the buffer can change under it. Only the
        leading chunks that are still the very objects in *sent* are removed; where
        the buffer changed, the rest stays, so a doubt keeps text rather than
        losing it.
        """
        with self._lock:
            count = 0
            for current, gone in zip(self.chunks, sent):
                if current is not gone:
                    break
                count += 1
            del self.chunks[:count]
            # A break staged meanwhile has nothing left to follow.
            while self.chunks and not self.chunks[0].strip():
                del self.chunks[0]

    def commit(self) -> CommitResult:
        """Take the pending text and clear the buffer.

        An empty commit returns ``committed=False`` rather than injecting "" — the
        caller must be able to tell "nothing was pending" from "typed nothing",
        because the first deserves a message and the second is a bug.
        """
        with self._lock:
            chunks = tuple(self.chunks)
            text = join_chunks(list(chunks))
            if not text:
                return CommitResult(text="", committed=False)
            self.chunks.clear()
        return CommitResult(text=text, committed=True, chunks=chunks)


def describe(buffer: StagedBuffer) -> str:
    """One line for `yazses staged status` and the tray tooltip."""
    if buffer.is_empty:
        return "Staged mode: nothing pending."
    words = count_words(buffer.text)
    bursts = len([c for c in buffer.chunks if c.strip()])
    return (
        f"Staged mode: {words} word{'s' if words != 1 else ''} pending "
        f"in {bursts} burst{'s' if bursts != 1 else ''} — "
        "`yazses staged commit` to type it, `yazses staged discard` to drop it."
    )
