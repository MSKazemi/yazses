"""One unreadable corpus row must not take the other rows with it.

`CorpusStore.events()` decrypted every row in one comprehension, so a single bad value
failed recall, coach and tune outright. All data here is synthetic.
"""
from __future__ import annotations

import logging
import sqlite3
import time
import types

import pytest
from typer.testing import CliRunner

from yazses import cli
from yazses.learning.capture import open_store
from yazses.learning.crypto import Cipher
from yazses.learning.store import CorpusStore, UnreadableCorpusError


def _seed(data_dir, *texts):
    store = open_store(data_dir)
    try:
        return [
            store.add_event(
                {"ts": time.time(), "raw_text": t, "final_text": t, "injected": True}
            )
            for t in texts
        ]
    finally:
        store.close()


def _damage(data_dir, event_id, blob=b"\x00" * 40):
    conn = sqlite3.connect(str(data_dir / "corpus.db"))
    try:
        conn.execute("UPDATE events SET final_text_enc = ? WHERE id = ?", (blob, event_id))
        conn.commit()
    finally:
        conn.close()


def _rows(data_dir):
    conn = sqlite3.connect(str(data_dir / "corpus.db"))
    try:
        return conn.execute("SELECT * FROM events ORDER BY id").fetchall()
    finally:
        conn.close()


@pytest.mark.parametrize("blob", [b"\x00" * 40, b"short", "not a blob"])
def test_a_bad_row_is_skipped_counted_once_and_kept(tmp_path, caplog, blob):
    _first, bad, _last = _seed(tmp_path, "alpha", "bravo", "charlie")
    _damage(tmp_path, bad, blob)
    before = _rows(tmp_path)

    store = open_store(tmp_path)
    try:
        with caplog.at_level(logging.WARNING, logger="yazses.learning.store"):
            assert [e.final_text for e in store.events()] == ["alpha", "charlie"]
            store.events()
    finally:
        store.close()

    assert caplog.text.count("Skipped 1 of 3") == 1
    assert "bravo" not in caplog.text
    assert _rows(tmp_path) == before


def test_a_wrong_key_is_not_an_empty_history(tmp_path):
    _seed(tmp_path, "alpha", "bravo")
    before = _rows(tmp_path)
    store = CorpusStore(tmp_path, Cipher(b"\x01" * 32))
    try:
        with pytest.raises(UnreadableCorpusError, match="none of the 2"):
            store.events()
    finally:
        store.close()
    assert _rows(tmp_path) == before


def test_an_empty_corpus_is_still_just_empty(tmp_path):
    store = open_store(tmp_path)
    try:
        assert store.events() == []
    finally:
        store.close()


def test_a_captured_edit_looks_past_a_bad_row(tmp_path):
    _target, newer = _seed(tmp_path, "alpha", "bravo")
    _damage(tmp_path, newer)
    store = open_store(tmp_path)
    try:
        assert store.update_correction_for("alpha", "Alpha")
        assert store.events()[0].correction_text == "Alpha"
    finally:
        store.close()


def test_forget_still_removes_a_bad_row(tmp_path):
    (bad,) = _seed(tmp_path, "alpha")
    _damage(tmp_path, bad)
    store = open_store(tmp_path)
    try:
        assert store.forget(5) == 1
    finally:
        store.close()
    assert _rows(tmp_path) == []


def test_coach_explains_a_wrong_key(tmp_path, monkeypatch):
    _seed(tmp_path, "alpha")
    (tmp_path / "corpus.key").write_bytes(b"\x01" * 32)
    paths = types.SimpleNamespace(data_dir=tmp_path, config_file=tmp_path / "config.toml")
    monkeypatch.setattr(cli, "get_platform", lambda: types.SimpleNamespace(paths=paths))

    result = CliRunner().invoke(cli.app, ["coach"])

    assert result.exit_code == 1
    assert isinstance(result.exception, SystemExit), result.exception
    assert "corpus.key" in result.output
