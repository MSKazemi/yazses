"""``-o`` paths must not destroy YazSes's own files, and nothing else changes."""

from __future__ import annotations

from pathlib import Path

import pytest

from yazses.system.output_guard import refusal


@pytest.fixture
def dirs(tmp_path: Path) -> tuple[Path, Path]:
    config_dir, data_dir = tmp_path / "config", tmp_path / "data"
    config_dir.mkdir()
    data_dir.mkdir()
    return config_dir / "config.toml", data_dir


def _why(target: Path, dirs: tuple[Path, Path], *inputs: Path) -> str | None:
    config_file, data_dir = dirs
    return refusal(target, config_file=config_file, data_dir=data_dir, inputs=inputs)


@pytest.mark.parametrize(
    "name",
    ["config/config.toml", "config/vocabulary.txt", "data/corpus.db", "data/corpus.key",
     "data/voiceprint.enc", "data/meetings/m1/meeting.json", "data/Corpus.DB",
     "config/srscap.json"],
)
def test_own_files_are_refused(tmp_path, dirs, name):
    assert _why(tmp_path / name, dirs) is not None


@pytest.mark.parametrize(
    "name",
    ["notes.txt", "config.toml", "data/yazses-report.json", "data/eye-eval-x.json",
     "config/vocab-backup.txt", "data/meetings/m1/audio.txt", "data/clips/new-file.txt"],
)
def test_other_files_are_allowed(tmp_path, dirs, name):
    assert _why(tmp_path / name, dirs) is None


def test_existing_file_in_a_store_folder_is_refused(dirs):
    clip = dirs[1] / "clips" / "a.wav.enc"
    clip.parent.mkdir()
    clip.write_bytes(b"x")
    assert _why(clip, dirs) is not None


def test_symlink_to_the_config_is_refused(tmp_path, dirs):
    dirs[0].write_text("", encoding="utf-8")
    link = tmp_path / "out.json"
    try:
        link.symlink_to(dirs[0])
    except OSError:
        pytest.skip("symlinks need privileges here")
    assert _why(link, dirs) is not None


def test_input_file_is_refused(tmp_path, dirs):
    source = tmp_path / "outcomes.json"
    source.write_text("[]", encoding="utf-8")
    assert "input file" in _why(tmp_path / "." / "outcomes.json", dirs, source)


def test_vocab_export_refuses_the_config(tmp_path, dirs, monkeypatch):
    from types import SimpleNamespace

    from typer.testing import CliRunner

    from yazses import cli

    config_file, data_dir = dirs
    config_file.write_text("# mine\n", encoding="utf-8")
    platform = SimpleNamespace(paths=SimpleNamespace(config_file=config_file, data_dir=data_dir))
    monkeypatch.setattr(cli, "get_platform", lambda: platform)

    result = CliRunner().invoke(cli.app, ["vocab", "export", "-o", str(config_file)])

    assert result.exit_code == 1
    assert config_file.read_text(encoding="utf-8") == "# mine\n"
