"""`corpus destroy` running while the daemon opens the corpus leaves nothing behind.

The daemon checked that `corpus.db` existed and then opened it, and opening creates the
file. A destroy between the two left a new database behind: empty after the start-up
prune, holding a clip after a write that was already past its forget-token check.

The destroy is started from inside the writer's open, so the interleaving is fixed. With
the lock it waits for the writer; without it, it finishes before the database is made.
"""
from __future__ import annotations

import threading
from types import SimpleNamespace

import numpy as np
import pytest

from yazses.config import Config, LearningConfig
from yazses.core import daemon
from yazses.core.daemon import Daemon
from yazses.learning import capture, store
from yazses.learning.capture import build_writer, read_events
from yazses.learning.store import corpus_lock, destroy_files

_EVENT = {"raw_text": "hello", "final_text": "hello", "injected": True}


def _left_behind(data_dir):
    names = [p.name for p in data_dir.glob("corpus.db*")]
    return names + [p.name for p in data_dir.glob("clips/*")]


class _DestroyDuringOpen:
    """Wraps `open_store` and runs one `destroy_files` just before the real open."""

    def __init__(self, data_dir, monkeypatch):
        self.data_dir = data_dir
        self.done = threading.Event()
        self.armed = False
        real = capture.open_store

        def opening(*args, **kwargs):
            if self.armed:
                self.armed = False
                self.thread = threading.Thread(target=self._destroy)
                self.thread.start()
                # Long enough for an unguarded destroy to finish; a guarded one waits.
                self.done.wait(1.0)
            return real(*args, **kwargs)

        monkeypatch.setattr(capture, "open_store", opening)

    def _destroy(self):
        destroy_files(self.data_dir)
        self.done.set()

    def finish(self):
        self.thread.join(10)
        assert self.done.is_set()


@pytest.fixture
def writer(tmp_path):
    w = build_writer(tmp_path, LearningConfig(enabled=True, retention_days=30))
    assert w is not None
    w.write(_EVENT)
    w.flush()
    yield w
    w.stop()


@pytest.mark.parametrize("operation", ["prune", "write", "mark_wrong", "correction", "read"])
def test_destroy_during_a_daemon_open_leaves_nothing(tmp_path, monkeypatch, writer, operation):
    race = _DestroyDuringOpen(tmp_path, monkeypatch)
    race.armed = True
    if operation == "prune":
        writer._prune()
    elif operation == "write":
        writer.write(_EVENT, audio=np.zeros(800, dtype=np.float32))
        writer.flush()
    elif operation == "mark_wrong":
        writer.mark_last_wrong("x")
    elif operation == "correction":
        writer.update_correction_for("hello", "hallo")
    else:
        read_events(tmp_path)
    race.finish()
    assert _left_behind(tmp_path) == []


def test_an_event_queued_while_destroy_holds_the_lock_is_dropped(tmp_path, monkeypatch, writer):
    real = store._unlink_when_free

    def unlink_then_queue(path):
        real(path)
        if path.name == "corpus.db":
            writer.write(_EVENT)

    monkeypatch.setattr(store, "_unlink_when_free", unlink_then_queue)
    destroy_files(tmp_path)
    writer.flush()
    assert _left_behind(tmp_path) == []


def test_a_lock_that_stays_held_skips_the_write_but_not_the_destroy(tmp_path, monkeypatch, writer):
    monkeypatch.setattr(store, "_LOCK_WAIT_S", 0.0)
    with corpus_lock(tmp_path) as held:
        assert held
        assert writer.mark_last_wrong("x") is False
        assert read_events(tmp_path) is None
        destroy_files(tmp_path)
    assert _left_behind(tmp_path) == []


def test_a_busy_lock_is_not_mistaken_for_an_empty_corpus(tmp_path, writer):
    """The dictation path waits briefly, and `None` makes it mine again later."""
    with corpus_lock(tmp_path) as held:
        assert held
        assert read_events(tmp_path, wait=0.0) is None
    assert len(read_events(tmp_path, wait=0.0)) == 1


def test_a_busy_corpus_is_mined_at_a_later_burst(tmp_path, monkeypatch, writer):
    cfg = Config()
    cfg.learning.enabled = True
    fake = SimpleNamespace(
        _config=cfg,
        _correction_table_cache=None,
        _drop_forgotten_caches=lambda: None,
        _platform=SimpleNamespace(paths=SimpleNamespace(data_dir=tmp_path)),
    )
    monkeypatch.setattr(daemon, "_CORPUS_MINE_WAIT_S", 0.0)
    with corpus_lock(tmp_path):
        assert Daemon._correction_table(fake) == {}
    assert fake._correction_table_cache is None
