"""A failed voiceprint save must leave the enrolled voiceprint as it was."""
from __future__ import annotations

import os
import stat

import numpy as np
import pytest

from yazses.learning.crypto import Cipher, load_or_create_key
from yazses.system import private_files as pf
from yazses.voiceprint.embedding import Embedding
from yazses.voiceprint.store import load_voiceprint, save_voiceprint


def _emb(value: float) -> Embedding:
    return Embedding(vector=np.full(8, value, dtype="float32"))


@pytest.fixture
def enrolled(tmp_path):
    cipher = Cipher(load_or_create_key(tmp_path))
    path = tmp_path / "voiceprint.enc"
    save_voiceprint(_emb(1.0), path, cipher)
    return path, cipher


@pytest.mark.parametrize("step", ["fsync", "replace"])
def test_failed_save_keeps_old_voiceprint(enrolled, monkeypatch, step):
    path, cipher = enrolled
    before = path.read_bytes()
    files = sorted(p.name for p in path.parent.iterdir())

    def _disk_full(*_args, **_kwargs):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(pf.os, step, _disk_full)
    with pytest.raises(OSError):
        save_voiceprint(_emb(2.0), path, cipher)

    assert path.read_bytes() == before
    assert sorted(p.name for p in path.parent.iterdir()) == files  # no temp file left


def test_resave_replaces_the_voiceprint(enrolled):
    path, cipher = enrolled
    save_voiceprint(_emb(2.0), path, cipher)
    loaded = load_voiceprint(path, cipher)
    assert loaded is not None
    assert np.array_equal(loaded.vector, _emb(2.0).vector)


@pytest.mark.skipif(os.name != "posix", reason="POSIX modes")
def test_temp_file_and_result_are_owner_only(enrolled, monkeypatch):
    path, cipher = enrolled
    path.chmod(0o644)
    seen: list[int] = []
    real_replace = os.replace

    def _record(src, dst):
        seen.append(stat.S_IMODE(os.stat(src).st_mode))
        real_replace(src, dst)

    monkeypatch.setattr(pf.os, "replace", _record)
    save_voiceprint(_emb(2.0), path, cipher)

    assert seen == [0o600]
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
