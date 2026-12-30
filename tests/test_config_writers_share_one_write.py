"""Every config writer refuses and reports the same way. Synthetic data only."""
from __future__ import annotations

import errno
import os
from types import SimpleNamespace

import pytest
from typer.testing import CliRunner

from yazses import cli
from yazses.acronyms import store as acronyms
from yazses.system import configedit
from yazses.wordgoal import store as wordgoal

_BEFORE = '[stt]\nmodel = "base.en"\n'

_WRITERS = {
    "one-key": lambda p: configedit.set_config_key(p, "stt", "model", "small.en"),
    "many-keys": lambda p: configedit.set_config_keys_atomic(
        p, [configedit.ConfigChange("stt", "model", "small.en")]
    ),
    "table": lambda p: configedit.set_config_table_array(
        p, "facegesture.switches", [(("gesture", "smile"), ("intent", "none"))]
    ),
    "text": lambda p: configedit.replace_text_atomic(p, "x = 1\n"),
}


def _config(tmp_path):
    path = tmp_path / "config.toml"
    path.write_text(_BEFORE, encoding="utf-8")
    return path


@pytest.mark.parametrize("write", _WRITERS.values(), ids=_WRITERS.keys())
def test_a_read_only_file_is_refused(tmp_path, monkeypatch, write):
    path = _config(tmp_path)
    # Patched rather than chmod-ed: root can write any file.
    monkeypatch.setattr(configedit.os, "access", lambda *_a: False)

    with pytest.raises(PermissionError) as info:
        write(path)

    assert info.value.strerror == configedit.READ_ONLY
    assert info.value.filename == str(path)
    assert path.read_text(encoding="utf-8") == _BEFORE
    assert not list(tmp_path.glob("*.tmp"))


@pytest.mark.parametrize("write", _WRITERS.values(), ids=_WRITERS.keys())
def test_a_full_disk_names_the_file_and_keeps_it(tmp_path, monkeypatch, write):
    path = _config(tmp_path)

    def full(*_args):
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(configedit, "replace_file", full)

    with pytest.raises(configedit.WriteFailedError) as info:
        write(path)

    assert info.value.filename == str(path)
    assert path.read_text(encoding="utf-8") == _BEFORE
    assert not list(tmp_path.glob("*.tmp"))


@pytest.mark.skipif(os.name != "posix", reason="POSIX mode bits")
@pytest.mark.parametrize("write", _WRITERS.values(), ids=_WRITERS.keys())
def test_the_mode_is_kept(tmp_path, write):
    path = _config(tmp_path)
    path.chmod(0o640)

    write(path)

    assert path.stat().st_mode & 0o777 == 0o640


@pytest.mark.parametrize(
    "error, words",
    [
        (PermissionError(errno.EACCES, configedit.READ_ONLY, "c.toml"), "is read-only"),
        (configedit.WriteFailedError(errno.ENOSPC, "No space left", "c.toml"), "was not saved"),
    ],
)
def test_the_cli_says_why_without_a_traceback(tmp_path, monkeypatch, error, words):
    def refuse(*_a, **_k):
        raise error

    platform = SimpleNamespace(
        paths=SimpleNamespace(config_file=tmp_path / "config.toml"),
    )
    monkeypatch.setattr(cli, "get_platform", lambda: platform)
    monkeypatch.setattr(configedit, "set_config_key", refuse)

    result = CliRunner().invoke(cli.app, ["hotkey", "command", "off"])

    assert result.exit_code == 1
    assert isinstance(result.exception, SystemExit)
    assert words in result.output


@pytest.mark.parametrize(
    "save",
    [
        lambda p: acronyms.add_entry(p, "API", "application programming interface"),
        lambda p: wordgoal.save_state(p, count=1, goal=2),
    ],
    ids=["acronyms", "wordgoal"],
)
def test_the_data_stores_keep_the_old_file(tmp_path, monkeypatch, save):
    path = tmp_path / "data.json"
    path.write_text("{}", encoding="utf-8")

    def full(*_args):
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(configedit, "replace_file", full)

    with pytest.raises(configedit.WriteFailedError):
        save(path)

    assert path.read_text(encoding="utf-8") == "{}"
