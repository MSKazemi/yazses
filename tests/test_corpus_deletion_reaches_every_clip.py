"""Deleting from the corpus removes the audio, wherever the data directory is now.

`events.audio_path` holds the absolute path as it was when the row was written. The data
directory moves: a snap keeps it in a per-revision folder, so after a refresh the files are
copied to the new revision while every row still names the old one. `forget` and retention
deleted by the stored path, so the row went and the recording stayed beside the database.

A clip can also end up with no row at all (a full disk, or a process killed between writing
the clip and committing), and nothing then listed or deleted it short of `destroy`.
"""
from __future__ import annotations

import os
import shutil
import time

import numpy as np
import pytest

from yazses.learning import store as store_mod
from yazses.learning.crypto import Cipher, load_or_create_key
from yazses.learning.store import CorpusStore

_AUDIO = np.full(1600, 0.1, dtype=np.float32)
_DAY = 86400.0


def _open(root) -> CorpusStore:
    return CorpusStore(root, Cipher(load_or_create_key(root)))


def _event(ts: float) -> dict:
    return {"ts": ts, "raw_text": "x", "final_text": "x"}


def _clips(root) -> list[str]:
    return sorted(p.name for p in (root / "clips").glob("*.wav.enc"))


def _relocated(tmp_path, ts: float):
    """A corpus written in ``old/`` and copied to ``new/``, as a snap refresh does."""
    old, new = tmp_path / "old", tmp_path / "new"
    store = _open(old)
    eid = store.add_event(_event(ts), audio=_AUDIO)
    store.close()
    shutil.copytree(old, new)
    return old, new, eid


def test_forget_deletes_the_clip_beside_the_database_after_a_move(tmp_path):
    old, new, _eid = _relocated(tmp_path, time.time())
    store = _open(new)
    try:
        assert store.forget(minutes=5) == 1
    finally:
        store.close()
    assert _clips(new) == []
    assert len(_clips(old)) == 1, "a file outside this data directory is not ours"


def test_retention_deletes_the_clip_beside_the_database_after_a_move(tmp_path):
    _old, new, _eid = _relocated(tmp_path, time.time() - 40 * _DAY)
    store = _open(new)
    try:
        assert store.prune(retention_days=30, max_mb=0) == 1
    finally:
        store.close()
    assert _clips(new) == []


def test_audio_is_read_from_the_current_directory_after_a_move(tmp_path):
    old, new, eid = _relocated(tmp_path, time.time())
    shutil.rmtree(old)
    store = _open(new)
    try:
        loaded = store.load_audio(eid)
    finally:
        store.close()
    assert loaded is not None
    assert loaded[0].shape == _AUDIO.shape


def test_a_failed_clip_write_leaves_neither_row_nor_file(tmp_path, monkeypatch):
    store = _open(tmp_path)

    def _disk_full(path, data):
        path.write_bytes(data[:10])
        raise OSError(28, "No space left on device")

    try:
        with monkeypatch.context() as patched:
            patched.setattr(store_mod, "write_private_bytes", _disk_full)
            with pytest.raises(OSError):
                store.add_event(_event(time.time()), audio=_AUDIO)
        assert _clips(tmp_path) == []
        # The next write must not commit the abandoned row along with its own.
        store.add_event(_event(time.time()))
        assert store.stats().count == 1
    finally:
        store.close()


def _orphan(root, name: str, age_s: float):
    clip = root / "clips" / name
    clip.write_bytes(b"ciphertext")
    stamp = time.time() - age_s
    os.utime(clip, (stamp, stamp))
    return clip


def test_forget_removes_a_recent_clip_that_has_no_row(tmp_path):
    store = _open(tmp_path)
    try:
        kept = store.add_event(_event(time.time() - 3600), audio=_AUDIO)
        recent = _orphan(tmp_path, "900.wav.enc", 60)
        older = _orphan(tmp_path, "901.wav.enc", 3600)
        assert store.forget(minutes=10) == 0
    finally:
        store.close()
    assert not recent.exists()
    assert older.exists(), "outside the window the user asked to forget"
    assert f"{kept}.wav.enc" in _clips(tmp_path)


def test_retention_removes_only_expired_clips_that_have_no_row(tmp_path):
    store = _open(tmp_path)
    try:
        kept = store.add_event(_event(time.time()), audio=_AUDIO)
        # Referenced, but with an old file time: the row decides, not the file.
        stamp = time.time() - 40 * _DAY
        os.utime(tmp_path / "clips" / f"{kept}.wav.enc", (stamp, stamp))
        expired = _orphan(tmp_path, "900.wav.enc", 40 * _DAY)
        fresh = _orphan(tmp_path, "901.wav.enc", _DAY)
        store.prune(retention_days=30, max_mb=0)
    finally:
        store.close()
    assert not expired.exists()
    assert fresh.exists()
    assert f"{kept}.wav.enc" in _clips(tmp_path)


def test_the_orphan_sweep_waits_out_another_writer(tmp_path):
    """A clip is written before its row is committed, so it must not look abandoned."""
    writer = _open(tmp_path)
    other = _open(tmp_path)
    other._conn.execute("PRAGMA busy_timeout = 50")
    try:
        writer._conn.execute("BEGIN IMMEDIATE")
        in_flight = _orphan(tmp_path, "900.wav.enc", 1)
        # The sweep itself: `forget` would already fail on its DELETE while locked.
        other._delete_orphan_clips(lambda mtime: True)
        assert in_flight.exists()
    finally:
        writer._conn.rollback()
        writer.close()
        other.close()
