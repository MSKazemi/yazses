"""`stop` and `restart` cut off a recording meeting without saying so.

The recording is kept and `meeting recover` can write it up, but nothing told the user
there was anything to recover. A warning, never a refusal: the exit status is unchanged.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from typer.testing import CliRunner

from yazses import cli
from yazses.tray import fix as tray_fix


class _Client:
    def __init__(self, status):
        self._status = status

    def is_reachable(self):
        return True

    def call(self, _method, **_kw):
        return self._status


@pytest.fixture
def platform(monkeypatch, tmp_path):
    """A platform that is all stubs: no real daemon is ever signalled."""
    status: dict = {}
    lifecycle = SimpleNamespace(
        read_pid=lambda: 4242,
        is_running=lambda: True,
        stop_daemon=lambda _pid: None,
        clear_pid=lambda: None,
    )
    fake = SimpleNamespace(
        lifecycle=lifecycle,
        paths=SimpleNamespace(data_dir=tmp_path, ipc_socket=tmp_path / "s"),
        ipc_client_factory=lambda _path: _Client(status),
    )
    monkeypatch.setattr(cli, "get_platform", lambda: fake)
    monkeypatch.setattr(cli, "_systemd_managed", lambda: False)
    monkeypatch.setattr(cli, "_kill_yazses_daemons", lambda _sig: None)
    monkeypatch.setattr(cli, "_wait_for_daemon_exit", lambda *_a, **_k: True)
    monkeypatch.setattr(cli, "_spawn_daemon", lambda _p: None)
    monkeypatch.setattr("time.sleep", lambda _s: None)
    return SimpleNamespace(platform=fake, status=status)


@pytest.mark.parametrize("active", [True, False])
def test_stop_warns_only_while_a_meeting_is_recording(platform, active):
    platform.status["meeting_active"] = active

    result = CliRunner().invoke(cli.app, ["stop"])

    assert result.exit_code == 0
    assert ("yazses meeting recover" in result.output) is active


@pytest.mark.parametrize("active", [True, False])
def test_restart_warns_only_while_a_meeting_is_recording(platform, capsys, active):
    platform.status["meeting_active"] = active

    cli._restart_daemon(platform.platform)

    assert ("yazses meeting recover" in capsys.readouterr().err) is active


def test_the_commands_the_warning_names_exist():
    for command in ("list", "recover"):
        assert CliRunner().invoke(cli.app, ["meeting", command, "--help"]).exit_code == 0


def test_tray_restart_fix_warns_while_a_meeting_is_recording():
    _title, body = tray_fix.run_fix_action(
        tray_fix.RESTART, launcher=lambda _argv, **_kw: None, meeting_active=True
    )

    assert body == tray_fix.MEETING_ENDS


@pytest.mark.parametrize("action", ["_on_restart", "_on_stop_daemon"])
def test_linux_tray_warns_while_a_meeting_is_recording(monkeypatch, action):
    from yazses.platform.linux.tray import LinuxTray

    shown: list[str] = []
    tray = LinuxTray()
    tray._controller = SimpleNamespace(
        restart=lambda _report: True, stop_daemon=lambda: {"ok": True}
    )
    tray._meeting_active = True
    monkeypatch.setattr(tray, "_notify", lambda _title, body: shown.append(body))

    getattr(tray, action)()

    assert shown == [tray_fix.MEETING_ENDS]
