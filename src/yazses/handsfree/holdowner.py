"""Which activation source owns the open hold, so only that source can end it.

The hotkey, the command key, the face switch, an ``[emg]`` device and the biosignal switch
all reach the same start and end handlers, each on a thread of its own. Without an owner, a
press from a second source restarted the recording (dropping what had been said) and its
release ended the first source's dictation.

Pure bookkeeping: the daemon says whether a recording is open and whether it was latched.
"""
from __future__ import annotations

import threading

#: The hotkey and the command key: a physical key is down, so nothing may be typed or erased.
KEY_SOURCES = frozenset({"key", "command-key"})


class HoldOwner:
    """The source of the current hold, and the sources whose press was refused."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._owner: str | None = None
        #: Claimed, but the recording is not yet marked open.
        self._starting = False
        self._refused: set[str] = set()

    def claim(self, source: str, *, recording: bool, latched: bool) -> str | None:
        """A press from ``source``. None when accepted, else the source that holds the hold.

        ``latched`` is a tapped auto-stop turn: no key or switch is physically down, so
        another source may take it over, to stop it.
        """
        with self._lock:
            holder = self._owner
            if not latched and holder not in (None, source) and (self._starting or recording):
                self._refused.add(source)
                return holder
            self._refused.discard(source)
            self._owner = source
            self._starting = True
            return None

    def opened(self) -> None:
        """The claimed hold is now visible as a recording (or ended without one)."""
        with self._lock:
            self._starting = False

    def was_refused(self, source: str) -> bool:
        with self._lock:
            return source in self._refused

    def drop_release(self, source: str, *, recording: bool) -> bool:
        """A release from ``source``. True when it must not end anything."""
        with self._lock:
            if source in self._refused:
                self._refused.discard(source)
                return True
            return self._owner not in (None, source) and (self._starting or recording)
