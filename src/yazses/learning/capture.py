"""Background-thread corpus writer.

The dictation pipeline must never pay for capture: :meth:`CorpusWriter.write`
only enqueues, returning immediately, and a daemon thread does the encryption +
disk I/O. Any failure in capture is swallowed and logged — a broken corpus must
never break dictation. All access to the underlying :class:`CorpusStore` is
serialized through a single lock so the writer thread and the IPC thread
(``mark_last_wrong``) cannot interleave.

The daemon's writer (:func:`build_writer`) holds no database handle or key between
operations: ``yazses corpus destroy`` runs in another process, and a connection kept
open across it writes into a deleted file.
"""
from __future__ import annotations

import contextlib
import logging
import os
import queue
import re
import threading
from collections.abc import Callable, Iterator
from pathlib import Path

import numpy as np

from yazses.config import LearningConfig
from yazses.learning.crypto import (
    Cipher,
    MissingKeyError,
    has_key,
    load_or_create_key,
)
from yazses.learning.store import (
    PRUNE_EVERY_EVENTS,
    CorpusStore,
    EventRecord,
    corpus_lock,
    damage_advice,
    forget_token,
)

log = logging.getLogger(__name__)

# Redaction itself lives in `learning/store.py`, applied at `_enc` -- the one place text
# becomes a stored blob. It used to live here, over a four-field tuple, and the three
# store methods that write text directly (`mark_wrong`, `update_correction_for`,
# `set_retx`) bypassed it entirely. See CorpusStore.__init__.




class CorpusWriter:
    """Enqueue dictation events; persist them off the hot path."""

    def __init__(
        self,
        store: CorpusStore | None,
        redact_patterns: tuple[str, ...] = (),
        anonymize_audio: bool = False,
        anonymize_strength: float = 1.08,
        retention_days: int = 0,
        max_corpus_mb: int = 0,
        data_dir: Path | None = None,
        reopen: Callable[[], CorpusStore] | None = None,
    ) -> None:
        # Either a `store` to hold, or `reopen` (with `data_dir`) to open one per operation.
        self._store = store
        self._data_dir = data_dir
        self._reopen = reopen
        #: Asked before a deleted corpus is created again.
        self.still_enabled: Callable[[], bool] = lambda: True
        self._patterns = [re.compile(p) for p in redact_patterns]
        self._anonymize_audio = anonymize_audio
        self._anonymize_strength = anonymize_strength
        # Both default to 0 (= no limit) so a caller that does not pass them keeps
        # the previous behaviour; `build_writer` passes what the config asks for.
        self._retention_days = retention_days
        self._max_corpus_mb = max_corpus_mb
        self._since_prune = 0
        self._lock = threading.Lock()
        self._queue: queue.Queue = queue.Queue()
        self._thread = threading.Thread(
            target=self._run, name="yazses-corpus-writer", daemon=True
        )
        self._thread.start()

    # ---- producer side (hot path) ----------------------------------------

    def write(
        self,
        event: dict,
        audio: np.ndarray | None = None,
        sample_rate: int = 16000,
    ) -> None:
        """Enqueue an event. Never blocks the caller and never raises."""
        try:
            self._queue.put_nowait(
                (self._redact(event), audio, sample_rate, self._forget_token())
            )
        except Exception:  # pragma: no cover - defensive
            log.debug("Corpus enqueue failed; dropping event", exc_info=True)

    # ---- store access -----------------------------------------------------

    def _forget_token(self) -> str:
        return "" if self._data_dir is None else forget_token(self._data_dir)

    @contextlib.contextmanager
    def _opened(self, new_since: str | None = None) -> Iterator[CorpusStore | None]:
        """The store, under the lock. ``None`` when there is no corpus to work on.

        ``new_since`` is the forget token a new capture was queued under. Only such a
        capture may bring back a deleted database, and only while learning is still
        enabled. ``None`` is also yielded for one queued before a `forget`/`destroy`:
        writing it would bring the deleted words back.
        """
        with self._lock:
            if self._reopen is None:
                stale = new_since is not None and new_since != self._forget_token()
                yield None if stale else self._store
                return
            assert self._data_dir is not None
            # Checked and opened under the cross-process lock, so a `destroy` in another
            # process cannot land in between and have the database created again.
            with corpus_lock(self._data_dir) as held:
                if not held:
                    log.warning("The corpus is in use by another process; skipped")
                    yield None
                    return
                if new_since is not None and new_since != self._forget_token():
                    yield None
                    return
                if not (self._data_dir / "corpus.db").exists() and not (
                    new_since is not None and self.still_enabled()
                ):
                    yield None
                    return
                # Opened now, so the key is the one on disk now.
                try:
                    store = self._reopen()
                except MissingKeyError as exc:
                    log.warning("Nothing is being written to the corpus: %s", exc)
                    yield None
                    return
                try:
                    yield store
                finally:
                    store.close()

    # ---- consumer side (background thread) --------------------------------

    def _prune(self) -> None:
        """Apply the configured limits. Background thread only; never raises.

        `CorpusStore.prune` has existed, with tests, since the corpus shipped, and
        nothing in `src/` ever called it -- so `[learning] retention_days` and
        `max_corpus_mb` were documented settings that did nothing. Measured on the
        maintainer's own machine: 1292 MB against a 500 MB cap, spanning 38 days
        against a 30-day retention. Retention is a privacy control (ADR-012), not
        housekeeping, so silently not applying it is the more serious half.

        It runs here rather than in `build_writer` because deleting several hundred
        megabytes of clips is not something to do on the way to a working daemon.
        """
        if self._retention_days <= 0 and self._max_corpus_mb <= 0:
            return
        try:
            # The lock lives here, not at the call sites: `threading.Lock` is not
            # reentrant, so a caller that already held it would deadlock the writer
            # thread outright -- and the two call sites had started to disagree.
            with self._opened() as store:
                if store is None:
                    return
                removed = store.prune(self._retention_days, self._max_corpus_mb)
            if removed:
                log.info(
                    "Learning corpus: evicted %d event(s) to honour "
                    "retention_days=%s / max_corpus_mb=%s",
                    removed, self._retention_days, self._max_corpus_mb,
                )
        except Exception:
            # A writer thread that dies takes capture with it, silently. Losing a
            # prune is recoverable; losing the thread is not.
            log.warning("Learning corpus prune failed", exc_info=True)

    def _run(self) -> None:
        # Once at start: a daemon that is restarted often would otherwise only ever
        # grow, and this is the moment the limits are cheapest to apply.
        self._prune()
        while True:
            item = self._queue.get()
            try:
                if item is None:
                    return
                event, audio, sample_rate, token = item
                if self._anonymize_audio and audio is not None and audio.size:
                    # De-identify the clip before the encrypted write (ADR-v2-048).
                    from yazses.voiceprivacy.anonymize import anonymize_clip

                    audio = anonymize_clip(audio, sample_rate, self._anonymize_strength)
                with self._opened(new_since=token) as store:
                    if store is None:
                        continue
                    event_id = store.add_event(event, audio, sample_rate)
                    # `forget`/`destroy` in another process may have run during the write.
                    if token != self._forget_token():
                        store.delete_event(event_id)
                        continue
                self._since_prune += 1
                if self._since_prune >= PRUNE_EVERY_EVENTS:
                    self._since_prune = 0
                    self._prune()
            except Exception:
                log.warning("Corpus write failed", exc_info=True)
            finally:
                self._queue.task_done()

    # ---- control / IPC-facing --------------------------------------------

    def mark_last_wrong(self, correction: str | None = None) -> bool:
        with self._opened() as store:
            return store is not None and store.mark_wrong(None, correction)

    def update_correction_for(self, injected: str, corrected: str, signal: float = 1.0) -> bool:
        """Record a captured in-place edit (from the EditWatcher). Thread-safe."""
        with self._opened() as store:
            return store is not None and store.update_correction_for(
                injected, corrected, signal
            )

    def flush(self) -> None:
        """Block until all queued events are persisted (used by tests/shutdown)."""
        self._queue.join()

    def stop(self) -> None:
        self._queue.put(None)
        self._thread.join(timeout=5.0)
        with self._lock:
            if self._store is not None:
                self._store.close()

    # ---- internals --------------------------------------------------------

    def _redact(self, event: dict) -> dict:
        """Scrub every text field before it is even queued.

        The store redacts again at `_enc`, which is the authority -- this exists so a
        secret does not sit in an in-memory queue while the writer thread catches up.
        Every string value is scrubbed rather than a hand-listed subset: the subset is
        what let `correction_text` and `retx_text` through, and a list of "which fields
        are text" that lives apart from the schema is a list that goes stale.
        """
        if not self._patterns:
            return event
        out = dict(event)
        for field, val in event.items():
            if isinstance(val, str) and val:
                for pat in self._patterns:
                    val = pat.sub("[REDACTED]", val)
                out[field] = val
        return out


def open_store(
    data_dir: Path,
    redact_patterns: tuple[str, ...] = (),
    participants_dir: str = "",
    *,
    without_text: bool = False,
) -> CorpusStore:
    """Open the corpus store directly (for CLI read/maintenance commands).

    ``redact_patterns`` matters on this path too: `yazses tune --retranscribe` writes
    `retx_text` through a store opened here, and that text is a re-transcription of the
    same audio the patterns were added to scrub.

    ``without_text`` is for callers that neither read nor write transcripts (`status`,
    `forget`): they work when the key is missing, and never make one.
    """
    if without_text and not has_key(data_dir):
        key = os.urandom(32)  # never stored, and nothing is encrypted with it
    else:
        key = load_or_create_key(data_dir, participants_dir)
    cipher = Cipher(key)
    return CorpusStore(data_dir, cipher, redact_patterns)


def read_events(
    data_dir: Path, participants_dir: str = "", wait: float | None = None
) -> list[EventRecord] | None:
    """Every event of an existing corpus, else ``[]``. Never creates one.

    ``None`` when the lock stayed busy, so a caller does not take that for "no events".
    """
    with corpus_lock(data_dir, wait) as held:
        if not held:
            return None
        # Opening a store would recreate a destroyed corpus.
        if not (data_dir / "corpus.db").exists():
            return []
        store = open_store(data_dir, participants_dir=participants_dir)
        try:
            return store.events()
        finally:
            store.close()


def build_writer(
    data_dir: Path, cfg: LearningConfig, participants_dir: str = ""
) -> CorpusWriter | None:
    """Construct a writer when learning is enabled, else ``None`` (dormant)."""
    if not cfg.enabled:
        return None
    # Fail CLOSED on a redaction pattern that will not compile. `CorpusStore.__init__`
    # compiles them, so an invalid one used to raise `re.PatternError` out of daemon
    # startup -- the daemon did not start at all, which `configcheck` exists to prevent
    # ("no config file can stop the daemon starting").
    #
    # Dropping the bad pattern and capturing anyway would be worse than either: a pattern
    # the user wrote to scrub secrets would be silently skipped, and the text it was
    # meant to remove would be stored. So capture stays dormant until it is fixed, which
    # honours both promises at once. `configcheck` reports the pattern, so `yazses doctor`
    # names it under Config validity.
    import re as _re

    bad = []
    for pat in cfg.redact_patterns:
        try:
            _re.compile(str(pat))
        except _re.error as exc:
            bad.append(f"{pat!r} ({exc})")
    if bad:
        log.error(
            "Learning capture is OFF: [learning] redact_patterns contains a pattern that "
            "is not a valid regular expression -- %s. Nothing is being captured, because "
            "a redaction you asked for must not be silently skipped. Fix the pattern and "
            "restart.",
            "; ".join(bad),
        )
        return None
    # Capture is optional; whatever is wrong with its files, dictation still starts.
    def reopen() -> CorpusStore:
        return open_store(data_dir, tuple(cfg.redact_patterns), participants_dir)

    try:
        reopen().close()
    except Exception as exc:  # noqa: BLE001
        log.error(
            "Learning capture is OFF: %s", damage_advice(exc) or f"cannot open the corpus ({exc})"
        )
        return None
    log.info("Learning corpus enabled at %s (audio=%s)", data_dir, cfg.capture_audio)
    return CorpusWriter(
        None,
        tuple(cfg.redact_patterns),
        anonymize_audio=cfg.anonymize_audio,
        anonymize_strength=cfg.anonymize_strength,
        retention_days=cfg.retention_days,
        max_corpus_mb=cfg.max_corpus_mb,
        data_dir=data_dir,
        reopen=reopen,
    )
