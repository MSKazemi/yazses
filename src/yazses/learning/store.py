"""Encrypted SQLite store for captured dictation events.

Metadata columns (timings, levels, intent labels) are stored in the clear so
``yazses corpus status`` stays cheap; every column holding transcript text is
encrypted with :class:`~yazses.learning.crypto.Cipher`. Source audio, when
captured, is written as an encrypted 16-bit-PCM WAV at ``clips/<id>.wav.enc``.
"""
from __future__ import annotations

import contextlib
import io
import logging
import re
import sqlite3
import time
import uuid
import wave
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from yazses.learning.crypto import BadKeyError, Cipher, MissingKeyError
from yazses.system.private_files import (
    ensure_private_file,
    private_dir,
    write_private_bytes,
    write_private_text,
)
from yazses.system.single_instance import SingleInstanceLock, locks_unsupported

log = logging.getLogger(__name__)

# Text fields encrypted at rest. Order matters only for readability.
_TEXT_FIELDS = (
    "raw_text",
    "cleaned_text",
    "filtered_text",
    "final_text",
    "correction_text",
    "retx_text",
)

_REDACTION = "[REDACTED]"

_SCHEMA = """
CREATE TABLE IF NOT EXISTS events (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    ts            REAL NOT NULL,
    audio_secs    REAL,
    decode_ms     REAL,
    model         TEXT,
    level         REAL,
    sample_rate   INTEGER,
    intent_type   TEXT,
    intent_action TEXT,
    injected      INTEGER DEFAULT 0,
    discard_reason TEXT,
    wrong_flag    INTEGER DEFAULT 0,
    edit_signal   REAL,
    retx_distance REAL,
    audio_path    TEXT,
    raw_text_enc        BLOB,
    cleaned_text_enc    BLOB,
    filtered_text_enc   BLOB,
    final_text_enc      BLOB,
    correction_text_enc BLOB,
    retx_text_enc       BLOB
);
"""


@dataclass
class EventRecord:
    """A decrypted corpus row."""

    id: int
    ts: float
    audio_secs: float | None
    decode_ms: float | None
    model: str | None
    level: float | None
    sample_rate: int | None
    intent_type: str | None
    intent_action: str | None
    injected: bool
    discard_reason: str | None
    wrong_flag: bool
    edit_signal: float | None
    retx_distance: float | None
    has_audio: bool
    raw_text: str
    cleaned_text: str
    filtered_text: str
    final_text: str
    correction_text: str
    retx_text: str


@dataclass
class CorpusStats:
    count: int
    discarded: int
    wrong: int
    size_bytes: int
    oldest_ts: float | None
    newest_ts: float | None


def _encode_wav(audio: np.ndarray, sample_rate: int) -> bytes:
    """Serialize float32 [-1, 1] mono audio to 16-bit PCM WAV bytes."""
    clipped = np.clip(audio, -1.0, 1.0)
    pcm = (clipped * 32767.0).astype("<i2")
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sample_rate)
        w.writeframes(pcm.tobytes())
    return buf.getvalue()


def _decode_wav(data: bytes) -> tuple[np.ndarray, int]:
    with wave.open(io.BytesIO(data), "rb") as w:
        sample_rate = w.getframerate()
        frames = w.readframes(w.getnframes())
    pcm = np.frombuffer(frames, dtype="<i2").astype(np.float32) / 32767.0
    return pcm, sample_rate


#: Bounds on one size trim.
#:
#: `_MAX_TRIM_SHARE` is the anti-wipe invariant made explicit: no single round may take
#: the whole corpus, so a cap smaller than the database's own floor degrades into
#: "trimmed as far as it goes" instead of "deleted everything and still over".
#: `_TRIM_MARGIN` overshoots the proportional estimate slightly, because a row's share of
#: the file is not its share of the rows once clips are in the mix. `_MAX_TRIM_ROUNDS`
#: bounds the work when neither converges.
_MAX_TRIM_ROUNDS = 8
_MAX_TRIM_SHARE = 0.9
_TRIM_MARGIN = 1.2

#: How many captured events between size/retention sweeps. A prune walks the clip
#: directory and deletes rows, so doing it per event would put disk work behind every
#: dictation; doing it only at start would let a daemon left running for weeks grow
#: without limit. 200 events is a few hours of heavy use.
#:
#: It lives here, beside `prune()`, rather than in the writer that counts to it, because
#: `capacity_line` has to name it: the cadence is what makes the reported size exceed the
#: cap, and a message that explains the number cannot be written without it.
PRUNE_EVERY_EVENTS = 200

#: Fraction of the cap above which `yazses corpus status` warns. This is a DISPLAY
#: threshold, not a measurement -- nothing in the store consults it.
#:
#: ⚠ its original rationale was backwards. It said a corpus held at the cap "reads a hair
#: under it", on the reasoning that `prune()` evicts while `_disk_size() > max_bytes`. But
#: prune runs at writer start and then every `PRUNE_EVERY_EVENTS` captures, not on every
#: write, so between sweeps the corpus reads *above* the cap and stays there. Measured on a
#: real machine: 514.2 MB against a 500 MB cap, with eviction working correctly and having
#: last run at daemon start. The threshold is still right -- it is the explanation that was
#: wrong, and the explanation is what a reader uses to decide whether to file a bug.
_NEARLY_FULL = 0.95


def capacity_line(size_bytes: int, max_mb: int, retention_days: int) -> tuple[str, str | None]:
    """``(size text, warning or None)`` for one corpus, against the limits that bind it.

    `yazses corpus status` printed ``size: 500.0 MB`` and nothing else -- a number with
    nothing to compare it to. On a corpus sitting on its cap that is the one fact the line
    fails to convey: the oldest events are being evicted, and `yazses tune` learns from
    what survives.

    The warning then described that eviction as happening "on every capture", which it does
    not: it runs at writer start and every `PRUNE_EVERY_EVENTS` captures. The difference is
    visible to the user, because it is why the reported size can sit *above* the cap --
    ``514.2 MB of 500 MB``, on the machine this was found on. Told the size is held at the
    cap on every write, the only conclusion available from a number above it is that
    eviction is broken. It was not; the sentence was.

    Both limits are named because either can be the binding one and they are not
    interchangeable -- age eviction drops what is stale, size eviction drops what is
    oldest regardless of how recent that is.

    Pure: no store, no config object, no filesystem, so both a CLI and a check can call it.
    """
    mb = size_bytes / 1_048_576
    if max_mb <= 0:
        return f"{mb:.1f} MB (no size cap)", None
    text = f"{mb:.1f} MB of {max_mb} MB"
    if mb < max_mb * _NEARLY_FULL:
        return text, None
    keeps = (
        f"{retention_days} days or {max_mb} MB, whichever binds first"
        if retention_days > 0
        else f"{max_mb} MB (no age limit)"
    )
    return text, (
        f"at the cap — the oldest events are evicted when the daemon starts and then "
        f"every {PRUNE_EVERY_EVENTS} captures, so between sweeps it reads above "
        f"{max_mb} MB rather than being held exactly at it. "
        f"Keeps {keeps}; raise `[learning] max_corpus_mb` to keep more."
    )


def corpus_disk_bytes(data_dir) -> int:
    """Bytes the corpus occupies: the database **plus its audio clips**.

    The clips are almost all of it -- measured on a real machine, a 3.0 MB
    database sat beside 1291.9 MB of encrypted audio. Anything reporting or
    capping "the corpus" has to count both, which is why this is a module-level
    function rather than a method: `yazses report` sized `corpus.db` alone and
    said 3.0 MB for a corpus `yazses corpus status` measured at 1294.9 MB, and a
    report that understates the corpus 430x is read by whoever is diagnosing the
    disk it filled.

    Filesystem metadata only. Nothing here opens or decrypts a clip.
    """
    from pathlib import Path

    data_dir = Path(data_dir)
    db = data_dir / "corpus.db"
    total = db.stat().st_size if db.exists() else 0
    for clip in (data_dir / "clips").glob("*.wav.enc"):
        total += clip.stat().st_size
    return total


_DB_FILES = ("corpus.db", "corpus.db-journal", "corpus.db-wal", "corpus.db-shm")
#: Utterances `yazses tune` copied out of the corpus, in plain text.
FEW_SHOTS_FILE = "few_shots.toml"
_FORGET_MARKER = "corpus.forgotten"
#: Held while the database is opened or destroyed. Never deleted: removing a lock file
#: lets two processes each lock a different file of the same name.
_LOCK_FILE = "corpus.lock"
_LOCK_WAIT_S = 30.0
_LOCK_RETRY_S = 0.05


@contextlib.contextmanager
def corpus_lock(data_dir: Path, wait: float | None = None) -> Iterator[bool]:
    """Keep the daemon and `corpus destroy` from working on the database at once.

    Without it, an open that started just before a destroy creates the database again
    just after it. Yields ``False`` when someone else still holds the lock after
    ``wait`` seconds (``_LOCK_WAIT_S``). Where no lock can be taken at all (no data folder, a filesystem
    without locks, an unopenable lock file) it yields ``True``.
    """
    path = data_dir / _LOCK_FILE
    if not data_dir.is_dir() or path.is_symlink():  # never write a PID through a link
        yield True
        return
    lock = SingleInstanceLock(path)
    deadline = time.monotonic() + (_LOCK_WAIT_S if wait is None else wait)
    held = True
    try:
        while not lock.acquire():
            if locks_unsupported(lock.error):
                break
            if time.monotonic() >= deadline:
                held = False
                break
            time.sleep(_LOCK_RETRY_S)
    except OSError:
        log.debug("Cannot open %s; continuing without the lock", path, exc_info=True)
    try:
        yield held
    finally:
        lock.release()


def has_corpus(data_dir: Path) -> bool:
    """True when any database file, recorded clip or derived few-shot file is on disk."""
    if any((data_dir / name).exists() for name in (*_DB_FILES, FEW_SHOTS_FILE)):
        return True
    return any((data_dir / "clips").glob("*.wav.enc"))


def destroy_files(data_dir: Path) -> None:
    """Delete the database, audio clips and few-shot file without opening any of them.

    A damaged database or key must not keep the recordings on disk.
    """
    # Marked before and after: a daemon writing while this runs then sees the token
    # differ and takes its event back out (`CorpusWriter._run`).
    mark_forgotten(data_dir)
    # A lock that never comes free does not stop the delete.
    with corpus_lock(data_dir):
        clips = data_dir / "clips"
        for clip in clips.glob("*.wav.enc"):
            clip.unlink(missing_ok=True)
        # A symlinked clips/ keeps the link: it is the user's, and rmdir() refuses it.
        if clips.is_dir() and not clips.is_symlink() and not any(clips.iterdir()):
            clips.rmdir()
        for name in (*_DB_FILES, FEW_SHOTS_FILE):
            _unlink_when_free(data_dir / name)
        # Inside the lock, so whatever was queued meanwhile is seen as older.
        mark_forgotten(data_dir)


def _unlink_when_free(path: Path, attempts: int = 20) -> None:
    """Delete *path*, waiting out the daemon's brief open of it (Windows refuses)."""
    for attempt in range(1, attempts + 1):
        try:
            path.unlink(missing_ok=True)
            return
        except PermissionError:
            if attempt == attempts:
                raise
            time.sleep(0.1)


def mark_forgotten(data_dir: Path) -> None:
    """Record that events were deleted, so a running daemon drops what it mined."""
    if not data_dir.is_dir():
        return
    try:
        write_private_text(data_dir / _FORGET_MARKER, uuid.uuid4().hex)
    except OSError:
        log.warning(
            "Could not write %s; restart YazSes to drop what it learned from the "
            "deleted events.", _FORGET_MARKER, exc_info=True,
        )


def _forget_few_shots(data_dir: Path, cutoff: float) -> bool:
    """Delete the few-shot file if it was written at or after ``cutoff``."""
    # An example copied from an event in the window was written after it, so the
    # file is at least that new. It has no per-line times: the whole file goes.
    few_shots = data_dir / FEW_SHOTS_FILE
    if few_shots.exists() and few_shots.stat().st_mtime >= cutoff:
        few_shots.unlink(missing_ok=True)
        return True
    return False


def forget_without_database(data_dir: Path, minutes: float) -> int:
    """`forget` when corpus.db is gone: delete the clips and few-shot file of the window.

    Opens nothing and creates no database. Returns the number of files removed.
    """
    cutoff = time.time() - minutes * 60.0
    mark_forgotten(data_dir)  # before and after, as in `destroy_files`
    removed = 0
    for clip in (data_dir / "clips").glob("*.wav.enc"):
        if clip.stat().st_mtime >= cutoff:
            clip.unlink(missing_ok=True)
            removed += 1
    removed += _forget_few_shots(data_dir, cutoff)
    mark_forgotten(data_dir)
    return removed


def forget_token(data_dir: Path) -> str:
    """A value that changes when events are deleted on request."""
    try:
        return (data_dir / _FORGET_MARKER).read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        return ""


def forget_generation(data_dir: Path) -> str:
    """A value that changes when events are deleted on request, or the database goes."""
    return f"{forget_token(data_dir)}:{(data_dir / 'corpus.db').exists()}"


class UnreadableCorpusError(RuntimeError):
    """The corpus has events and not one of them can be decrypted."""


def _decrypt_errors() -> tuple[type[Exception], ...]:
    """What decrypting one stored value raises when it is unreadable."""
    # Imported here for the reason `Cipher` does it: the daemon imports this module on
    # every start, and a user without the corpus should not pay for the bindings.
    from cryptography.exceptions import InvalidTag

    # ValueError: a truncated blob, or bytes that are not UTF-8. TypeError: not a blob.
    return (InvalidTag, ValueError, TypeError)


def damage_advice(exc: BaseException) -> str | None:
    """What to tell the user when *exc* means the corpus is damaged, else ``None``.

    Deliberately narrow: ``sqlite3.OperationalError`` (locked, disk full) is a subclass
    of ``DatabaseError`` and is not damage.
    """
    if isinstance(exc, UnreadableCorpusError):
        return (
            f"{exc}. corpus.key is not the key they were written with, or they are "
            "damaged. Nothing was deleted: restore corpus.key from a backup to read them. "
            "`yazses corpus destroy --i-mean-it` deletes them and the audio clips."
        )
    if isinstance(exc, MissingKeyError):
        return str(exc)
    if isinstance(exc, BadKeyError):
        return (
            f"corpus.key is unusable ({exc}). Restore it from a backup. Deleting it makes "
            "everything encrypted with it unreadable, voiceprints included. "
            "`yazses corpus destroy --i-mean-it` still deletes the recordings."
        )
    if type(exc) is sqlite3.DatabaseError:
        return (
            f"corpus.db is damaged ({exc}). `yazses corpus destroy --i-mean-it` deletes "
            "it and the audio clips."
        )
    return None


class CorpusStore:
    """CRUD over the encrypted event corpus."""

    def __init__(
        self, data_dir: Path, cipher: Cipher, redact_patterns: tuple[str, ...] = ()
    ) -> None:
        # Redaction lives here, at `_enc`, rather than in the caller that builds an
        # event. `_enc` is the ONE place text becomes a stored blob, so "encrypted" and
        # "redacted" are the same set by construction and cannot drift apart.
        #
        # They had drifted. `CorpusWriter` redacted a four-field tuple before enqueuing,
        # but `mark_wrong`, `update_correction_for` and `set_retx` write straight to the
        # store -- so `correction_text` and `retx_text` were stored unredacted. The
        # second one matters most: `retx_text` is a re-transcription of the SAME audio,
        # so a pattern the user added to keep a card number or a password out of the
        # corpus scrubbed it from `raw_text` and then `yazses tune` wrote it back in.
        self._redactors = [re.compile(pat) for pat in redact_patterns]
        self._dir = data_dir
        self._clips = data_dir / "clips"
        # Owner-only (0700) data dir and clips dir, 0600 clips and database, so the corpus
        # does not rely on `learning/crypto.py` having run first (system/private_files.py).
        private_dir(data_dir)
        private_dir(self._clips)
        self._cipher = cipher
        self._skipped_reported = 0
        self._db_path = data_dir / "corpus.db"
        ensure_private_file(self._db_path)  # 0600 before SQLite ever writes to it
        # check_same_thread=False: the daemon's background writer thread and the
        # IPC thread both touch the store; CorpusWriter serializes them with a
        # lock (see learning/capture.py).
        self._conn = sqlite3.connect(str(self._db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        try:
            self._prepare_database()
        except BaseException:
            # A handle left on a damaged file stops Windows deleting it.
            self._conn.close()
            raise

    def _prepare_database(self) -> None:
        # A plain DELETE only marks the page free; the bytes stay in the file until
        # something happens to reuse them. `yazses corpus forget` is documented as what to
        # run "after dictating something private", and the encrypted transcript of the
        # event it deleted was still carveable out of `corpus.db` afterwards -- with
        # `corpus.key` sitting in the same directory. Measured: forget one event, find its
        # exact blob at a byte offset in the freed page, decrypt it, read the sentence
        # back. This zeroes freed content on every delete path -- forget, retention, the
        # size trim -- rather than at one call site that could be added to later.
        self._conn.execute("PRAGMA secure_delete = ON")
        self._conn.executescript(_SCHEMA)
        self._conn.commit()

    # ---- writes -----------------------------------------------------------

    def add_event(
        self,
        event: dict,
        audio: np.ndarray | None = None,
        sample_rate: int = 16000,
    ) -> int:
        """Insert one event row and (optionally) its encrypted audio clip.

        All or nothing: if the clip cannot be written (a full disk) or the row cannot be
        committed, the row is rolled back and the clip removed. A clip with no row is
        audio nothing lists, and a row left in an open transaction would be committed by
        whatever wrote next.
        """
        written: list[Path] = []
        try:
            return self._insert_event(event, audio, sample_rate, written)
        except BaseException:
            self._conn.rollback()
            for clip in written:
                with contextlib.suppress(OSError):
                    clip.unlink(missing_ok=True)
            raise

    def _insert_event(
        self,
        event: dict,
        audio: np.ndarray | None,
        sample_rate: int,
        written: list[Path],
    ) -> int:
        cur = self._conn.cursor()
        cur.execute(
            """
            INSERT INTO events (
                ts, audio_secs, decode_ms, model, level, sample_rate,
                intent_type, intent_action, injected, discard_reason,
                edit_signal, retx_distance,
                raw_text_enc, cleaned_text_enc, filtered_text_enc,
                final_text_enc, correction_text_enc, retx_text_enc
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            (
                event.get("ts", time.time()),
                event.get("audio_secs"),
                event.get("decode_ms"),
                event.get("model"),
                event.get("level"),
                sample_rate,
                event.get("intent_type"),
                event.get("intent_action"),
                1 if event.get("injected") else 0,
                event.get("discard_reason"),
                event.get("edit_signal"),
                event.get("retx_distance"),
                *[self._enc(event.get(f, "")) for f in _TEXT_FIELDS],
            ),
        )
        assert cur.lastrowid is not None
        event_id = int(cur.lastrowid)

        if audio is not None and audio.size:
            clip_path = self._clips / f"{event_id}.wav.enc"
            blob = self._cipher.encrypt(_encode_wav(audio, sample_rate))
            # Recorded before the write, so a half-written clip is removed too.
            written.append(clip_path)
            write_private_bytes(clip_path, blob)
            cur.execute(
                "UPDATE events SET audio_path = ? WHERE id = ?",
                (str(clip_path), event_id),
            )
        self._conn.commit()
        return event_id

    def mark_wrong(self, event_id: int | None = None, correction: str | None = None) -> bool:
        """Flag an event as a misrecognition. Defaults to the most recent event."""
        if event_id is None:
            event_id = self._last_spoken_event_id()
        if event_id is None:
            return False
        cur = self._conn.execute(
            "UPDATE events SET wrong_flag = 1, correction_text_enc = ? WHERE id = ?",
            (self._enc(correction or ""), event_id),
        )
        self._conn.commit()
        # Not `total_changes`: that counts every change since the connection opened.
        return cur.rowcount > 0

    def update_correction_for(
        self, injected_text: str, corrected_text: str, signal: float = 1.0
    ) -> bool:
        """Record a captured in-place edit against the event that injected
        ``injected_text`` (most recent match within the last 50 events)."""
        rows = self._conn.execute(
            "SELECT id, final_text_enc FROM events ORDER BY id DESC LIMIT 50"
        ).fetchall()
        unreadable = _decrypt_errors()
        for r in rows:
            try:
                final_text = self._dec(r["final_text_enc"])
            except unreadable:
                continue  # left as it is; `events()` reports these
            if final_text.strip() == injected_text.strip():
                self._conn.execute(
                    "UPDATE events SET correction_text_enc = ?, edit_signal = ? WHERE id = ?",
                    (self._enc(corrected_text), signal, int(r["id"])),
                )
                self._conn.commit()
                return True
        return False

    def set_edit_signal(self, event_id: int, signal: float) -> None:
        """Record the inferred post-dictation edit signal for an event."""
        self._conn.execute(
            "UPDATE events SET edit_signal = ? WHERE id = ?", (signal, event_id)
        )
        self._conn.commit()

    def set_retx(self, event_id: int, text: str, distance: float) -> None:
        """Store re-transcription output and its distance from the live transcript."""
        self._conn.execute(
            "UPDATE events SET retx_text_enc = ?, retx_distance = ? WHERE id = ?",
            (self._enc(text), distance, event_id),
        )
        self._conn.commit()

    # ---- reads ------------------------------------------------------------

    def last_event_id(self) -> int | None:
        row = self._conn.execute("SELECT MAX(id) AS m FROM events").fetchone()
        return int(row["m"]) if row and row["m"] is not None else None

    def _last_spoken_event_id(self) -> int | None:
        """The newest event with a transcript, else the newest event.

        An accidental tap of the hotkey writes a silent event, and a correction filed
        against it is never read.
        """
        rows = self._conn.execute(
            "SELECT id, raw_text_enc FROM events ORDER BY id DESC LIMIT 20"
        ).fetchall()
        unreadable = _decrypt_errors()
        for r in rows:
            try:
                if self._dec(r["raw_text_enc"]).strip():
                    return int(r["id"])
            except unreadable:
                break  # the newest may be this one; do not reach past it
        return self.last_event_id()

    def events(self) -> list[EventRecord]:
        """Every event that can be decrypted, oldest first.

        A row that cannot be is skipped and left in the database, and a warning gives the
        count. When there are rows and none can be read, raises
        :class:`UnreadableCorpusError`, so a wrong key does not look like an empty history.
        """
        rows = self._conn.execute("SELECT * FROM events ORDER BY id").fetchall()
        unreadable = _decrypt_errors()
        records: list[EventRecord] = []
        failure: Exception | None = None
        for r in rows:
            try:
                records.append(self._row_to_record(r))
            except unreadable as exc:
                failure = exc
        skipped = len(rows) - len(records)
        if rows and not records:
            raise UnreadableCorpusError(
                f"none of the {len(rows)} corpus event(s) can be decrypted"
            ) from failure
        # Once per count: `yazses tune` reads the corpus several times over.
        if skipped and skipped != self._skipped_reported:
            log.warning(
                "Skipped %d of %d corpus event(s) that could not be decrypted "
                "(a different corpus.key, or damaged data). They were not deleted.",
                skipped, len(rows),
            )
        self._skipped_reported = skipped
        return records

    def load_audio(self, event_id: int) -> tuple[np.ndarray, int] | None:
        row = self._conn.execute(
            "SELECT audio_path FROM events WHERE id = ?", (event_id,)
        ).fetchone()
        if row is None or not row["audio_path"]:
            return None
        path = self._clip_path(row["audio_path"])
        if not path.exists():
            return None
        return _decode_wav(self._cipher.decrypt(path.read_bytes()))

    def stats(self) -> CorpusStats:
        row = self._conn.execute(
            """
            SELECT COUNT(*) AS n,
                   SUM(CASE WHEN discard_reason IS NOT NULL THEN 1 ELSE 0 END) AS disc,
                   SUM(wrong_flag) AS wrong,
                   MIN(ts) AS oldest, MAX(ts) AS newest
            FROM events
            """
        ).fetchone()
        return CorpusStats(
            count=int(row["n"] or 0),
            discarded=int(row["disc"] or 0),
            wrong=int(row["wrong"] or 0),
            size_bytes=self._disk_size(),
            oldest_ts=row["oldest"],
            newest_ts=row["newest"],
        )

    # ---- maintenance ------------------------------------------------------

    def forget(self, minutes: float) -> int:
        """Delete events captured within the last ``minutes``. Returns count removed.

        Also deletes audio clips written in that window that no event names, and
        ``few_shots.toml`` if it was written in that window.
        """
        cutoff = time.time() - minutes * 60.0
        mark_forgotten(self._dir)  # before and after, as in `destroy_files`
        removed = self._delete_where("ts >= ?", (cutoff,))
        self._delete_orphan_clips(lambda mtime: mtime >= cutoff)
        _forget_few_shots(self._dir, cutoff)
        mark_forgotten(self._dir)
        if removed:
            # Also reclaim what earlier deletes left behind: this is the one command
            # whose whole promise is that the thing is gone "now".
            self._conn.execute("VACUUM")
        return removed

    def delete_event(self, event_id: int) -> None:
        """Remove one event and its clip."""
        # The clip first: deleting the row fails if the database was unlinked meanwhile.
        (self._clips / f"{event_id}.wav.enc").unlink(missing_ok=True)
        self._delete_where("id = ?", (event_id,))

    def prune(self, retention_days: int, max_mb: int) -> int:
        """Evict events older than ``retention_days``, then trim to ``max_mb``.

        The size trim drops the oldest events, reclaims the freed database pages, and
        **stops as soon as a round frees nothing** rather than continuing to delete.
        Both halves of that matter, and neither is a refinement:

        ``DELETE`` does not shrink a SQLite file — the pages go on its free list and the
        file stays exactly as large. When the events carry audio the clips are unlinked
        alongside, so the directory does shrink and the old loop converged. With
        ``[learning] capture_audio = false``, a documented setting the privacy statement
        offers as *"store text but not audio"*, there are no clips: the loop deleted every
        event one at a time, ended with an **empty corpus still over the cap**, and freed
        no disk at all. Measured on a 2.95 MB text-only corpus against a 1 MB cap: 1500
        events in, 1500 deletions, 0 left, 2.95 MB on disk.

        So the file is vacuumed after each round, which is what makes the measurement
        honest, and the loop exits when the reclaimed size stops falling. Sitting a little
        over the cap is the right failure: a size limit is a disk-space control, and
        destroying the corpus to satisfy it costs the user everything the limit was
        protecting.
        """
        removed = 0
        if retention_days > 0:
            cutoff = time.time() - retention_days * 86400.0
            removed += self._delete_where("ts < ?", (cutoff,))
            self._delete_orphan_clips(lambda mtime: mtime < cutoff)
        if max_mb <= 0:
            return removed

        max_bytes = max_mb * 1024 * 1024
        size = self._disk_size()
        for _ in range(_MAX_TRIM_ROUNDS):
            if size <= max_bytes:
                break
            ids = self._oldest_ids(self._trim_batch(size, max_bytes))
            if not ids:
                break
            removed += self._delete_where(
                f"id IN ({','.join('?' * len(ids))})", tuple(ids)
            )
            # Reclaim the freed pages, or the next measurement is of a file that no
            # longer reflects what is in it.
            self._conn.execute("VACUUM")
            freed = self._disk_size()
            if freed >= size:
                log.warning(
                    "Corpus trim freed nothing at %.1f MB against a %d MB cap; stopping "
                    "with %d events rather than deleting more.",
                    freed / 1024 / 1024, max_mb, self.stats().count,
                )
                break
            size = freed
        return removed

    def _trim_batch(self, size: int, max_bytes: int) -> int:
        """How many of the oldest events to drop this round.

        Proportional to the overshoot, with a margin, so an ordinary trim finishes in one
        or two rounds. The one-row-at-a-time loop this replaces did a SELECT, a DELETE, a
        commit and a full directory walk per event — 32 s to clear 1500 rows.
        """
        total = self.stats().count
        if total <= 0 or size <= 0:
            return 0
        share = min(_MAX_TRIM_SHARE, (size - max_bytes) / size * _TRIM_MARGIN)
        return max(1, int(total * share))

    def _oldest_ids(self, limit: int) -> list[int]:
        if limit <= 0:
            return []
        rows = self._conn.execute(
            "SELECT id FROM events ORDER BY id LIMIT ?", (limit,)
        ).fetchall()
        return [int(r["id"]) for r in rows]

    def destroy(self) -> None:
        """Irreversibly remove the database and all audio clips."""
        self._conn.close()
        destroy_files(self._dir)

    def close(self) -> None:
        self._conn.close()

    # ---- internals --------------------------------------------------------

    def _enc(self, text: str) -> bytes:
        return self._cipher.encrypt_str(self.redact(text))

    def redact(self, text: str) -> str:
        """Apply the configured redaction patterns. Pure w.r.t. the store."""
        out = text or ""
        for pat in self._redactors:
            out = pat.sub(_REDACTION, out)
        return out

    def _dec(self, blob: bytes | None) -> str:
        return self._cipher.decrypt_str(blob) if blob else ""

    def _delete_where(self, clause: str, params: tuple) -> int:
        rows = self._conn.execute(
            f"SELECT id, audio_path FROM events WHERE {clause}", params
        ).fetchall()
        for r in rows:
            if r["audio_path"]:
                self._clip_path(r["audio_path"]).unlink(missing_ok=True)
        self._conn.execute(f"DELETE FROM events WHERE {clause}", params)
        self._conn.commit()
        return len(rows)

    def _clip_path(self, stored: str) -> Path:
        """Where the clip a row names is now: in this store's ``clips/``, by file name.

        ``audio_path`` holds the absolute path as it was when the row was written, and the
        data directory does not stay put. A snap keeps it in a per-revision folder, so
        after a refresh the files are in the new revision and the rows still name the old
        one; a moved home directory does the same. Deleting by the stored path then left
        the clip beside the database after `forget` and after retention.
        """
        return self._clips / Path(stored).name

    def _delete_orphan_clips(self, doomed: Callable[[float], bool]) -> None:
        """Remove clips that no row names and whose modification time ``doomed`` accepts.

        Such a clip is left by a process that died between writing it and committing its
        row, or by earlier versions deleting a row by a stale path. It is limited to the
        age range being deleted, so a replaced or empty database does not cost every clip.

        The write lock is held throughout: `add_event` writes its clip after the insert
        and before the commit, so without it a clip another process is saving right now
        would look like an orphan.
        """
        try:
            self._conn.execute("BEGIN IMMEDIATE")
        except sqlite3.OperationalError:
            log.warning("Corpus busy; unreferenced audio clips were not checked.")
            return
        try:
            named = {
                Path(r["audio_path"]).name
                for r in self._conn.execute(
                    "SELECT audio_path FROM events WHERE audio_path IS NOT NULL"
                )
            }
            for clip in self._clips.glob("*.wav.enc"):
                if clip.name in named:
                    continue
                with contextlib.suppress(FileNotFoundError):
                    if doomed(clip.stat().st_mtime):
                        clip.unlink()
        finally:
            self._conn.commit()

    def _disk_size(self) -> int:
        return corpus_disk_bytes(self._db_path.parent)

    def _row_to_record(self, r: sqlite3.Row) -> EventRecord:
        return EventRecord(
            id=int(r["id"]),
            ts=float(r["ts"]),
            audio_secs=r["audio_secs"],
            decode_ms=r["decode_ms"],
            model=r["model"],
            level=r["level"],
            sample_rate=r["sample_rate"],
            intent_type=r["intent_type"],
            intent_action=r["intent_action"],
            injected=bool(r["injected"]),
            discard_reason=r["discard_reason"],
            wrong_flag=bool(r["wrong_flag"]),
            edit_signal=r["edit_signal"],
            retx_distance=r["retx_distance"],
            has_audio=bool(r["audio_path"]),
            raw_text=self._dec(r["raw_text_enc"]),
            cleaned_text=self._dec(r["cleaned_text_enc"]),
            filtered_text=self._dec(r["filtered_text_enc"]),
            final_text=self._dec(r["final_text_enc"]),
            correction_text=self._dec(r["correction_text_enc"]),
            retx_text=self._dec(r["retx_text_enc"]),
        )
