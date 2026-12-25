"""`stop` and `restart` refuse mid write-up; `start` and `autostart disable` did not.

`yazses start` restarts a running daemon, and on Linux `yazses autostart disable` runs
`systemctl --user disable --now`. Both stop the daemon, so both lose the speaker labels
and minutes of a meeting that is still being written up.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from typer.testing import CliRunner

from yazses import cli


@pytest.fixture
def daemon(monkeypatch, tmp_path):
    """A running daemon made of fakes. ``calls`` records what would have stopped it."""
    state = SimpleNamespace(finalizing=True, systemd=True, calls=[])

    class _Lifecycle:
        def is_running(self):
            return True

        def read_pid(self):
            return 4242

        def uninstall_autostart(self):
            state.calls.append("uninstall_autostart")

    class _Client:
        def is_reachable(self):
            return True

        def call(self, _method, **_kw):
            return {"meeting_finalizing": state.finalizing}

    platform = SimpleNamespace(
        lifecycle=_Lifecycle(),
        paths=SimpleNamespace(ipc_socket="sock", config_file=tmp_path / "config.toml",
                              data_dir=tmp_path),
        ipc_client_factory=lambda _socket: _Client(),
    )
    monkeypatch.setattr(cli, "get_platform", lambda: platform)
    monkeypatch.setattr(cli, "_systemd_managed", lambda: state.systemd)
    monkeypatch.setattr(cli, "_leave_service_cgroup", lambda *_a: None)
    monkeypatch.setattr(cli, "_warn_unmet_prereqs", lambda: None)
    monkeypatch.setattr(cli, "_offer_dormant_install", lambda _p: None)
    monkeypatch.setattr(cli, "_restart_daemon", lambda _p: state.calls.append("restart"))
    monkeypatch.setattr(cli, "_wait_until_ready", lambda _p: ("ready", {}))
    monkeypatch.setattr(cli, "_report_start_outcome", lambda *_a: None)
    monkeypatch.setattr(cli, "_ensure_autostart", lambda _p: None)
    return state


@pytest.mark.parametrize("argv", [["start"], ["autostart", "disable"]])
def test_refuses_while_a_meeting_is_being_written_up(daemon, argv) -> None:
    result = CliRunner().invoke(cli.app, argv)
    assert result.exit_code == 1, result.output
    assert daemon.calls == []
    assert "still being written up" in result.output


@pytest.mark.parametrize("argv", [["start"], ["autostart", "disable"]])
def test_proceeds_when_nothing_is_being_written_up(daemon, argv) -> None:
    daemon.finalizing = False
    result = CliRunner().invoke(cli.app, argv)
    assert result.exit_code == 0, result.output
    assert len(daemon.calls) == 1


def test_autostart_disable_is_not_blocked_where_it_leaves_the_daemon_alone(daemon) -> None:
    daemon.systemd = False  # macOS, Windows: only the login item goes
    result = CliRunner().invoke(cli.app, ["autostart", "disable"])
    assert result.exit_code == 0, result.output
    assert daemon.calls == ["uninstall_autostart"]
