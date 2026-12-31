"""`corpus forget` still reaches few-shots and clips when corpus.db was removed by hand."""
from __future__ import annotations

import os
import time
from types import SimpleNamespace

from typer.testing import CliRunner

import yazses.cli as cli

runner = CliRunner()


def _run(tmp_path, monkeypatch):
    platform = SimpleNamespace(paths=SimpleNamespace(data_dir=tmp_path))
    monkeypatch.setattr(cli, "get_platform", lambda: platform)
    result = runner.invoke(cli.app, ["corpus", "forget", "-m", "5"])
    assert result.exit_code == 0, result.output
    return result.output


def test_recent_leftovers_go_and_no_database_is_created(tmp_path, monkeypatch):
    (tmp_path / "clips").mkdir()
    (tmp_path / "clips" / "1.wav.enc").write_bytes(b"x")
    (tmp_path / "few_shots.toml").write_text("secret\n", encoding="utf-8")

    out = _run(tmp_path, monkeypatch)

    assert not (tmp_path / "few_shots.toml").exists()
    assert not (tmp_path / "clips" / "1.wav.enc").exists()
    assert not (tmp_path / "corpus.db").exists()
    assert "Removed 2" in out
    assert "remain" not in out


def test_older_leftovers_stay_and_are_reported(tmp_path, monkeypatch):
    few_shots = tmp_path / "few_shots.toml"
    few_shots.write_text("old\n", encoding="utf-8")
    old = time.time() - 3600
    os.utime(few_shots, (old, old))

    out = _run(tmp_path, monkeypatch)

    assert few_shots.exists()
    assert "corpus destroy" in out


def test_nothing_on_disk(tmp_path, monkeypatch):
    assert "No corpus to forget from." in _run(tmp_path, monkeypatch)
