"""StreamingInjector — tracks partial text cursor for correction-on-commit (ADR-004).

Usage:
    si = StreamingInjector(injector)
    si.inject_partial("hel")    # injects "hel", _chars_injected = 3
    si.inject_partial("lo ")    # injects "lo ", _chars_injected = 6
    si.commit("hello world")    # backspace ×6, then inject "hello world"
    # or:
    si.cancel()                 # backspace ×6 to remove partial

Thread safety matters here and is not incidental. ``inject_partial`` is driven
from the daemon's ``partial-poll`` background thread while ``commit``/``cancel``
run on the hold-release path, so the two genuinely race: hold-end could read the
character count, and *then* an in-flight partial could land and type more text.
The correction would then select a span computed before that text existed and
delete whatever sat next to it. Every mutation therefore happens under one lock,
held across the injection itself, and a committed injector is **sealed** so a
late partial becomes a no-op rather than typing after the final text.
"""
from __future__ import annotations

import logging
import threading
import unicodedata
from collections.abc import Callable

from yazses.inject.erase import backspace_count
from yazses.platform.base import InjectorBackend

log = logging.getLogger(__name__)


def _replace_count(text: str) -> int:
    """BackSpaces to send before typing over *text*: an under-count when in doubt.

    `backspace_count` counts marks of scripts such as Devanagari or Arabic one each,
    but GNU readline removes a zero-width character together with its base, and each
    extra press would delete the user's own text. Leaving those out can strand the
    first characters of the preview, which the user can see and delete.
    """
    visible = "".join(c for c in text if unicodedata.category(c) not in ("Mn", "Me", "Cf"))
    # `min`: dropping a joiner would otherwise count an emoji sequence as several.
    return min(backspace_count(text), backspace_count(visible))


class StreamingInjector:
    """Wraps an InjectorBackend with cursor-tracking for streaming correction."""

    def __init__(
        self, injector: InjectorBackend, may_erase: Callable[[], bool] | None = None
    ) -> None:
        self._injector = injector
        # Asked before erasing: False when the focused field is not where the partials
        # went and must not receive backspaces either.
        self._may_erase = may_erase
        self._chars_injected: int = 0
        self._partial_text = ""
        # Held across the subprocess call, not merely around the counter: the
        # point is that a partial and a commit must never be typing at once.
        self._lock = threading.RLock()
        self._sealed = False

    @property
    def chars_injected(self) -> int:
        with self._lock:
            return self._chars_injected

    @property
    def sealed(self) -> bool:
        """True once commit/cancel ran — further partials are refused."""
        with self._lock:
            return self._sealed

    def inject_partial(self, text: str) -> None:
        """Inject partial text and track character count.

        A no-op once the injector is sealed. Silently dropping a partial is
        correct: by then the final text is already being typed, so this text is
        both stale and actively harmful.
        """
        if not text:
            return
        with self._lock:
            if self._sealed:
                log.debug("Dropping partial after commit: %r", text)
                return
            self._injector.inject(text)
            self._chars_injected += len(text)
            self._partial_text += text

    def commit(self, final_text: str) -> None:
        """Backspace over the partial text and type final_text.

        Never a Shift+Left selection: the caret moves a whole grapheme cluster per
        press, so one press per code point selects the user's text before the
        partial (emoji, combining marks, Indic, Arabic).

        If nothing was typed, just injects final_text directly. Seals the
        injector, so a partial still in flight on the poll thread cannot append
        text behind the correction.
        """
        with self._lock:
            self._sealed = True
            pending = _replace_count(self._partial_text)
            self._chars_injected = 0
            self._partial_text = ""
            if pending > 0 and (self._may_erase is None or self._may_erase()):
                self._injector.inject_backspaces(pending)
            self._injector.inject(final_text)

    def cancel(self) -> None:
        """Remove all partial text by injecting backspaces."""
        with self._lock:
            self._sealed = True
            pending = backspace_count(self._partial_text)
            self._chars_injected = 0
            self._partial_text = ""
            if pending > 0 and (self._may_erase is None or self._may_erase()):
                self._injector.inject_backspaces(pending)

    def reset(self) -> None:
        """Reset counter without injecting anything (e.g. after error).

        Also unseals: this is the "pretend nothing happened" hook, so an injector
        put back into service must accept partials again.
        """
        with self._lock:
            self._chars_injected = 0
            self._partial_text = ""
            self._sealed = False
