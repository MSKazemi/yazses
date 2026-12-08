"""A damaged corpus must still be deletable, and must not stop dictation.

`corpus destroy` opened the database and loaded the key before deleting anything, so a
damaged `corpus.db` or `corpus.key` left the recorded audio on disk. With capture on,
the same damage raised out of daemon start-up.
"""
from __future__ import annotations

import dataclasses
import sqlite3
import sys

import numpy as np
import pytest
from typer.testing import CliRunner

from yazses import cli
from yazses.config import LearningConfig
from yazses.learning.capture import build_writer, open_store
from yazses.learning.store import damage_advice

GARBAGE = b"this is not a database" * 100


def _corpus(data_dir):
    store = open_store(data_dir)
    store.add_event({"raw_text": "private words"}, np.zeros(160, dtype="float32"))
    store.close()
    assert list((data_dir / "clips").glob("*.wav.enc"))


def _damage_db(data_dir):
    (data_dir / "corpus.db").write_bytes(GARBAGE)


def _damage_key(data_dir):
    (data_dir / "corpus.key").write_bytes(b"short")


@pytest.fixture
def data_dir(tmp_path, monkeypatch):
    class _Paths:
        pass

    class _Platform:
        paths = _Paths()

    _Paths.data_dir = tmp_path
    _Paths.config_file = tmp_path / "config.toml"
    monkeypatch.setattr(cli, "get_platform", lambda: _Platform())
    return tmp_path


def _run(*args):
    return CliRunner().invoke(cli.app, ["corpus", *args])


@pytest.mark.parametrize("damage", [_damage_db, _damage_key])
def test_destroy_removes_a_damaged_corpus(data_dir, damage):
    _corpus(data_dir)
    damage(data_dir)
    result = _run("destroy", "--i-mean-it")
    assert result.exit_code == 0, result.output
    assert not (data_dir / "corpus.db").exists()
    assert not (data_dir / "clips").exists()
    assert (data_dir / "corpus.key").exists()  # also protects voiceprints


def test_destroy_removes_clips_whose_database_is_gone(data_dir):
    _corpus(data_dir)
    (data_dir / "corpus.db").unlink()
    result = _run("destroy", "--i-mean-it")
    assert result.exit_code == 0, result.output
    assert not (data_dir / "clips").exists()


def test_destroy_with_nothing_there(data_dir):
    assert "No corpus to destroy" in _run("destroy", "--i-mean-it").output


@pytest.mark.parametrize("command", [("status",), ("forget", "-m", "5")])
@pytest.mark.parametrize(
    ("damage", "advice"), [(_damage_db, "corpus destroy"), (_damage_key, "corpus.key")]
)
def test_other_commands_say_what_is_wrong(data_dir, command, damage, advice):
    _corpus(data_dir)
    damage(data_dir)
    result = _run(*command)
    assert result.exit_code == 1
    assert isinstance(result.exception, SystemExit), result.exception
    assert advice in result.output


@pytest.mark.parametrize("damage", [_damage_db, _damage_key])
def test_the_daemon_starts_without_capture(data_dir, damage, caplog):
    _corpus(data_dir)
    damage(data_dir)
    cfg = dataclasses.replace(LearningConfig(), enabled=True)
    assert build_writer(data_dir, cfg) is None
    assert "Learning capture is OFF" in caplog.text


def test_a_busy_database_is_not_called_damaged():
    """The advice is an irreversible delete, so only real damage may produce it."""
    assert damage_advice(sqlite3.OperationalError("database is locked")) is None


def test_destroy_keeps_the_voiceprint(data_dir):
    _corpus(data_dir)
    (data_dir / "voiceprint.enc").write_bytes(b"voice")
    assert _run("destroy", "--i-mean-it").exit_code == 0
    assert (data_dir / "voiceprint.enc").read_bytes() == b"voice"


@pytest.mark.skipif(sys.platform == "win32", reason="symlinks need privileges on Windows")
def test_destroy_handles_a_symlinked_clips_folder(data_dir, tmp_path_factory):
    elsewhere = tmp_path_factory.mktemp("clips")
    (data_dir / "clips").symlink_to(elsewhere, target_is_directory=True)
    _corpus(data_dir)
    result = _run("destroy", "--i-mean-it")
    assert result.exit_code == 0, result.output
    assert not list(elsewhere.iterdir())
    assert not (data_dir / "corpus.db").exists()


def test_status_does_not_deny_recordings_whose_database_is_gone(data_dir):
    _corpus(data_dir)
    (data_dir / "corpus.db").unlink()
    assert "corpus destroy" in _run("status").output


def test_a_failed_open_leaves_no_handle_on_the_database(data_dir, monkeypatch):
    _corpus(data_dir)
    _damage_db(data_dir)
    opened = []
    connect = sqlite3.connect

    def _connect(*args, **kwargs):
        opened.append(connect(*args, **kwargs))
        return opened[-1]

    monkeypatch.setattr(sqlite3, "connect", _connect)
    with pytest.raises(sqlite3.DatabaseError):
        open_store(data_dir)
    with pytest.raises(sqlite3.ProgrammingError, match="closed"):
        opened[-1].execute("select 1")
