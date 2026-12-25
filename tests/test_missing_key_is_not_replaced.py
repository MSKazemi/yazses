"""A missing `corpus.key` is not replaced while something it encrypted is still there."""
from __future__ import annotations

import pytest

from yazses.config import LearningConfig
from yazses.learning.capture import build_writer, open_store
from yazses.learning.crypto import MissingKeyError, load_or_create_key
from yazses.learning.store import damage_advice


def _corpus_without_a_key(data_dir):
    store = open_store(data_dir)
    store.add_event({"final_text": "synthetic words"})
    store.close()
    (data_dir / "corpus.key").unlink()


def test_a_corpus_with_events_gets_no_new_key(tmp_path):
    _corpus_without_a_key(tmp_path)
    with pytest.raises(MissingKeyError) as info:
        load_or_create_key(tmp_path)
    assert "corpus destroy" in (damage_advice(info.value) or "")
    assert build_writer(tmp_path, LearningConfig(enabled=True)) is None
    assert not (tmp_path / "corpus.key").exists()


@pytest.mark.parametrize(
    "name", ["voiceprint.enc", "participants/Alice.vp", "clips/1.wav.enc"]
)
def test_other_encrypted_files_block_a_new_key(tmp_path, name):
    path = tmp_path / name
    path.parent.mkdir(exist_ok=True)
    path.write_bytes(b"synthetic ciphertext")
    with pytest.raises(MissingKeyError):
        load_or_create_key(tmp_path)
    assert not (tmp_path / "corpus.key").exists()


def test_a_configured_participants_directory_counts(tmp_path):
    other = tmp_path / "people"
    other.mkdir()
    (other / "Alice.vp").write_bytes(b"synthetic ciphertext")
    with pytest.raises(MissingKeyError):
        load_or_create_key(tmp_path / "data", str(other))


def test_an_empty_corpus_gets_a_key(tmp_path):
    open_store(tmp_path).close()
    (tmp_path / "corpus.key").unlink()
    assert len(load_or_create_key(tmp_path)) == 32


def test_status_and_forget_work_without_the_key(tmp_path):
    _corpus_without_a_key(tmp_path)
    store = open_store(tmp_path, without_text=True)
    assert store.stats().count == 1
    assert store.forget(10) == 1
    store.close()
    assert not (tmp_path / "corpus.key").exists()


def test_status_makes_no_key_over_voiceprints_it_was_not_told_about(tmp_path):
    open_store(tmp_path / "data").close()
    (tmp_path / "data" / "corpus.key").unlink()
    open_store(tmp_path / "data", without_text=True).close()
    assert not (tmp_path / "data" / "corpus.key").exists()
