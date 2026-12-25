"""Verbatim/autoformat mode command + state (pure) — ADR-v2-078.

Recognize the reserved mode phrases and hold the current mode so the pipeline knows whether to
bypass all formatting. Pure and deterministic; the daemon consults :meth:`VerbatimGate.is_verbatim`.
"""
from __future__ import annotations

import re

# A mode command is the whole utterance, never a phrase inside one: the daemon types nothing
# for a command, so a search match would swallow any sentence mentioning "normal mode".
_VERBATIM_ON = r"dictate verbatim|verbatim mode|literal mode|stop formatting|raw mode"
_VERBATIM_OFF = (
    r"resume formatting|format(?:ting)? mode|auto[ -]?format|stop verbatim|normal mode"
)
_COMMAND = re.compile(
    rf"(?:(?:okay|ok|please) )*(?:(?P<verbatim>{_VERBATIM_ON})|(?P<auto>{_VERBATIM_OFF}))"
    r"(?: please)?",
    re.IGNORECASE,
)


def detect_mode_command(text: str):
    """Return ``"verbatim"`` / ``"auto"`` if ``text`` is a mode command, else ``None``. Pure."""
    # The decoder adds commas and a full stop on its own, so they do not count.
    words = " ".join(re.sub(r"[.,!?;:]", " ", text or "").split())
    match = _COMMAND.fullmatch(words)
    return match.lastgroup if match else None


class VerbatimGate:
    """Holds the current formatting mode (``auto`` or ``verbatim``)."""

    def __init__(self, mode: str = "auto") -> None:
        self._mode = "verbatim" if mode == "verbatim" else "auto"

    @property
    def mode(self) -> str:
        return self._mode

    def is_verbatim(self) -> bool:
        """True if formatting should be bypassed for the current burst."""
        return self._mode == "verbatim"

    def handle_command(self, text: str) -> bool:
        """Consume a mode command; returns True if the mode was set by this text. Pure state."""
        cmd = detect_mode_command(text)
        if cmd is None:
            return False
        self._mode = cmd
        return True
