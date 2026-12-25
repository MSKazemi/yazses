"""A refused config edit and a refused `stop` end in a sentence, not a traceback."""
from __future__ import annotations

from types import SimpleNamespace

import pytest
from typer.testing import CliRunner

from yazses import cli
from yazses.system import configedit
from yazses.system.configedit import ConfigChange, ConfigEditValidationError
from yazses.system.stop_request import FILENAME


def _platform(tmp_path, stop_daemon=lambda pid: None):
    return SimpleNamespace(
        paths=SimpleNamespace(config_file=tmp_path / "config.toml", data_dir=tmp_path),
        lifecycle=SimpleNamespace(
            read_pid=lambda: 4242, is_running=lambda: True, stop_daemon=stop_daemon
        ),
    )


def test_refused_config_edit_is_a_message(tmp_path, monkeypatch):
    def refuse(path, *args, **kwargs):
        raise ConfigEditValidationError(f"{path} was not changed: nope")

    monkeypatch.setattr(cli, "get_platform", lambda: _platform(tmp_path))
    monkeypatch.setattr(configedit, "set_config_key", refuse)

    result = CliRunner().invoke(cli.app, ["hotkey", "command", "off"])

    assert result.exit_code == 1
    assert isinstance(result.exception, SystemExit)
    assert "was not changed" in result.output


def test_atomic_refusal_names_the_config_file(tmp_path, monkeypatch):
    path = tmp_path / "config.toml"
    path.write_text("[stt]\n", encoding="utf-8")

    def refuse(temp, *args, **kwargs):
        raise ConfigEditValidationError(f"{temp} was not changed")

    monkeypatch.setattr(configedit, "_set_config_key_unlocked", refuse)

    with pytest.raises(ConfigEditValidationError) as info:
        configedit.set_config_keys_atomic(path, [ConfigChange("stt", "model", "small")])

    assert str(info.value).startswith(f"{path} was not changed")


def test_refused_stop_is_a_message_and_takes_back_the_note(tmp_path, monkeypatch):
    def refuse(pid):
        raise OSError(f"could not terminate daemon {pid}, which is still running")

    monkeypatch.setattr(cli, "get_platform", lambda: _platform(tmp_path, refuse))
    monkeypatch.setattr(cli, "_refuse_while_finalizing", lambda *a: None)

    result = CliRunner().invoke(cli.app, ["stop"])

    assert result.exit_code == 1
    assert isinstance(result.exception, SystemExit)
    assert "was not stopped" in result.output
    assert "YazSes stopped" not in result.output
    assert not (tmp_path / FILENAME).exists()
