"""A refused config edit and a refused `stop` end in a sentence, not a traceback."""
from __future__ import annotations

from types import SimpleNamespace

import pytest
import typer
from typer.testing import CliRunner

from yazses import cli
from yazses.system import configedit, single_instance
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


def test_refused_restart_says_why_and_starts_nothing(tmp_path, monkeypatch):
    def refuse(pid):
        raise OSError(f"could not terminate daemon {pid}. Use an elevated terminal.")

    spawned: list[object] = []
    monkeypatch.setattr(cli, "_systemd_managed", lambda: False)
    monkeypatch.setattr(cli, "_kill_yazses_daemons", lambda *a, **k: 0)
    monkeypatch.setattr(cli, "_wait_for_daemon_exit", lambda *a, **k: False)
    monkeypatch.setattr(cli, "_spawn_daemon", spawned.append)
    monkeypatch.setattr(single_instance, "holder_pid", lambda path: 4242)
    monkeypatch.setattr("time.sleep", lambda s: None)

    app = typer.Typer()
    app.command()(lambda: cli._restart_daemon(_platform(tmp_path, refuse)))
    result = CliRunner().invoke(app, [])

    assert result.exit_code == 1
    assert "could not restart" in result.output
    assert "elevated terminal" in result.output
    assert not spawned
