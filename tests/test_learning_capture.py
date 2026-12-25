import numpy as np
import pytest

from yazses.config import LearningConfig
from yazses.learning.capture import CorpusWriter, build_writer, open_store
from yazses.learning.crypto import Cipher, load_or_create_key
from yazses.learning.store import CorpusStore, destroy_files, mark_forgotten


@pytest.fixture
def writer(tmp_path):
    cipher = Cipher(load_or_create_key(tmp_path))
    store = CorpusStore(tmp_path, cipher)
    w = CorpusWriter(store)
    yield w
    w.stop()


def _event(**kw):
    base = {
        "raw_text": "hello",
        "cleaned_text": "hello",
        "filtered_text": "hello",
        "final_text": "hello",
        "injected": True,
    }
    base.update(kw)
    return base


def test_write_persists_via_background_thread(writer, tmp_path):
    writer.write(_event(raw_text="async world"))
    writer.flush()
    events = writer._store.events()
    assert len(events) == 1
    assert events[0].raw_text == "async world"


def test_write_with_audio(writer):
    audio = np.full(8000, 0.2, dtype=np.float32)
    writer.write(_event(), audio=audio, sample_rate=16000)
    writer.flush()
    eid = writer._store.last_event_id()
    assert writer._store.load_audio(eid) is not None


def test_write_never_raises_on_bad_event(writer):
    # A bad event must not propagate to the caller (hot path safety).
    writer.write(None)  # type: ignore[arg-type]
    writer.flush()  # worker swallows the failure
    assert writer._store.stats().count == 0


def test_mark_last_wrong(writer):
    writer.write(_event())
    writer.flush()
    assert writer.mark_last_wrong("corrected") is True
    assert writer._store.events()[0].correction_text == "corrected"


def test_redaction(tmp_path):
    cipher = Cipher(load_or_create_key(tmp_path))
    store = CorpusStore(tmp_path, cipher)
    w = CorpusWriter(store, redact_patterns=(r"\d{3}-\d{2}-\d{4}",))
    try:
        w.write(_event(raw_text="my ssn is 123-45-6789 ok", final_text="123-45-6789"))
        w.flush()
        rec = store.events()[0]
        assert "123-45-6789" not in rec.raw_text
        assert "[REDACTED]" in rec.raw_text
        assert rec.final_text == "[REDACTED]"
    finally:
        w.stop()


def test_build_writer_disabled_returns_none(tmp_path):
    assert build_writer(tmp_path, LearningConfig(enabled=False)) is None


def test_build_writer_enabled(tmp_path):
    w = build_writer(tmp_path, LearningConfig(enabled=True))
    assert w is not None
    try:
        w.write(_event())
        w.flush()
        assert _raw_texts(tmp_path) == ["hello"]
    finally:
        w.stop()


def _raw_texts(data_dir):
    store = open_store(data_dir)
    try:
        return [e.raw_text for e in store.events()]
    finally:
        store.close()


def test_capture_after_destroy_reaches_a_new_corpus_under_the_current_key(tmp_path):
    w = build_writer(tmp_path, LearningConfig(enabled=True))
    assert w is not None
    try:
        w.write(_event(raw_text="before"))
        w.flush()
        destroy_files(tmp_path)
        (tmp_path / "corpus.key").unlink()
        w.write(_event(raw_text="after"), audio=np.zeros(800, dtype=np.float32))
        w.flush()
        assert _raw_texts(tmp_path) == ["after"]
    finally:
        w.stop()


@pytest.mark.parametrize("enabled", [True, False])
def test_only_a_capture_with_learning_on_recreates_a_destroyed_corpus(tmp_path, enabled):
    w = build_writer(tmp_path, LearningConfig(enabled=True))
    assert w is not None
    w.still_enabled = lambda: enabled
    try:
        # The writer thread prunes once before it takes the first event. Without this the
        # prune can be opening the database while it is destroyed below.
        w.write(_event())
        w.flush()
        destroy_files(tmp_path)
        assert w.mark_last_wrong("x") is False
        assert w.update_correction_for("hello", "hallo") is False
        assert not (tmp_path / "corpus.db").exists()
        w.write(_event())
        w.flush()
        assert (tmp_path / "corpus.db").exists() is enabled
    finally:
        w.stop()


def test_an_event_queued_before_destroy_is_not_written_after_it(tmp_path):
    w = build_writer(tmp_path, LearningConfig(enabled=True))
    assert w is not None
    try:
        with w._lock:  # holds the writer thread back while the corpus is destroyed
            w.write(_event())
            destroy_files(tmp_path)
        w.flush()
        assert not (tmp_path / "corpus.db").exists()
    finally:
        w.stop()


def test_an_event_written_while_forget_runs_is_taken_back_out(tmp_path, monkeypatch):
    w = build_writer(tmp_path, LearningConfig(enabled=True))
    assert w is not None
    real = CorpusStore.add_event

    def _add_then_forget(store, *args):
        event_id = real(store, *args)
        mark_forgotten(tmp_path)  # another process, mid-write
        return event_id

    monkeypatch.setattr(CorpusStore, "add_event", _add_then_forget)
    try:
        w.write(_event(), audio=np.zeros(800, dtype=np.float32))
        w.flush()
        assert _raw_texts(tmp_path) == []
        assert not list((tmp_path / "clips").glob("*.wav.enc"))
    finally:
        w.stop()


def test_a_missing_key_is_not_replaced_under_an_existing_corpus(tmp_path):
    w = build_writer(tmp_path, LearningConfig(enabled=True))
    assert w is not None
    try:
        w.write(_event())
        w.flush()
        (tmp_path / "corpus.key").unlink()
        w.write(_event())
        w.flush()
        assert not (tmp_path / "corpus.key").exists()
    finally:
        w.stop()
