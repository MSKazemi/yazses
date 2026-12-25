"""`corpus forget` and `corpus destroy` also remove `few_shots.toml` (plain-text words)."""

from __future__ import annotations

import os
import time

from yazses.learning.store import CorpusStore, destroy_files, has_corpus


class _Cipher:
    def encrypt_str(self, s: str) -> bytes:
        return s.encode()

    def decrypt_str(self, b: bytes) -> str:
        return b.decode()


def test_destroy_removes_few_shots_and_nothing_else(tmp_path):
    (tmp_path / "few_shots.toml").write_text("secret\n", encoding="utf-8")
    (tmp_path / "corpus.key").write_bytes(b"k")
    assert has_corpus(tmp_path)
    destroy_files(tmp_path)
    assert not (tmp_path / "few_shots.toml").exists()
    assert (tmp_path / "corpus.key").exists()


def test_forget_removes_few_shots_only_when_written_in_the_window(tmp_path):
    few_shots = tmp_path / "few_shots.toml"
    store = CorpusStore(tmp_path, _Cipher())
    try:
        few_shots.write_text("old\n", encoding="utf-8")
        old = time.time() - 3600
        os.utime(few_shots, (old, old))
        store.forget(5)
        assert few_shots.exists()

        few_shots.write_text("recent\n", encoding="utf-8")
        store.forget(5)
        assert not few_shots.exists()
    finally:
        store.close()
