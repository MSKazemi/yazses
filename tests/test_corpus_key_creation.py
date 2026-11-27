"""`corpus.key` appears complete or not at all, and an existing key is never replaced.

It was opened with `O_TRUNC` at its final name and then written. An interrupted first run
left an empty file that every later start rejected ("key must be 32 bytes, got 0"), and two
processes creating it together could overwrite a key the other had already encrypted with.
"""
from __future__ import annotations

import errno
import os
import stat

from yazses.learning import crypto


def test_an_empty_key_file_is_replaced(tmp_path):
    (tmp_path / "corpus.key").write_bytes(b"")
    key = crypto.load_or_create_key(tmp_path)
    assert len(key) == 32
    assert (tmp_path / "corpus.key").read_bytes() == key


def test_a_key_created_by_another_process_wins(tmp_path, monkeypatch):
    rival = b"r" * 32
    real_link = os.link

    def _lose_the_race(src, dst):
        dst.write_bytes(rival)
        real_link(src, dst)  # raises FileExistsError

    monkeypatch.setattr(crypto.os, "link", _lose_the_race)
    assert crypto.load_or_create_key(tmp_path) == rival
    assert (tmp_path / "corpus.key").read_bytes() == rival
    assert [p.name for p in tmp_path.iterdir()] == ["corpus.key"]


def test_a_filesystem_without_hard_links_still_gets_a_key(tmp_path, monkeypatch):
    def _no_links(src, dst):
        raise OSError(errno.EPERM, "operation not permitted")

    monkeypatch.setattr(crypto.os, "link", _no_links)
    key = crypto.load_or_create_key(tmp_path)
    assert len(key) == 32
    assert (tmp_path / "corpus.key").read_bytes() == key
    assert [p.name for p in tmp_path.iterdir()] == ["corpus.key"]


def test_creation_leaves_only_the_owner_only_key(tmp_path):
    crypto.load_or_create_key(tmp_path)
    assert [p.name for p in tmp_path.iterdir()] == ["corpus.key"]
    if os.name == "posix":
        assert stat.S_IMODE((tmp_path / "corpus.key").stat().st_mode) == 0o600
