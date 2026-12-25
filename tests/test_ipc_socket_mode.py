"""The IPC socket must be owner-only from the instant it exists, not after a chmod."""

from __future__ import annotations

import os
import stat
import sys
import tempfile
from pathlib import Path

import pytest

from yazses.ipc import ownership
from yazses.ipc import server as server_mod
from yazses.ipc.client import IpcUntrustedError, JsonRpcClient
from yazses.ipc.server import JsonRpcServer

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="Unix-domain socket modes")


def _short_dir() -> tempfile.TemporaryDirectory[str]:
    # AF_UNIX paths are length-limited; pytest's tmp_path can exceed it.
    return tempfile.TemporaryDirectory(prefix="ys")


def test_socket_is_0600_even_if_chmod_never_runs(monkeypatch: pytest.MonkeyPatch) -> None:
    """Bind itself must create the file owner-only (umask), so the later chmod is
    only defence in depth. Neutralise chmod and use a permissive 022 umask."""
    monkeypatch.setattr(server_mod.os, "chmod", lambda *a, **k: None)
    old = os.umask(0o022)
    try:
        with _short_dir() as d:
            path = Path(d) / "s.sock"
            srv = JsonRpcServer.unix(path)
            srv.serve_in_thread()
            try:
                assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
            finally:
                srv.shutdown()
    finally:
        os.umask(old)


def test_umask_is_restored_after_serve_in_thread() -> None:
    old = os.umask(0o022)
    try:
        with _short_dir() as d:
            srv = JsonRpcServer.unix(Path(d) / "s.sock")
            srv.serve_in_thread()
            srv.shutdown()
        assert os.umask(0o022) == 0o022
    finally:
        os.umask(old)


def test_umask_is_restored_when_bind_fails() -> None:
    old = os.umask(0o022)
    try:
        # Parent is a file, so mkdir/bind fails.
        with _short_dir() as d:
            blocker = Path(d) / "f"
            blocker.write_text("x", encoding="utf-8")
            srv = JsonRpcServer.unix(blocker / "s.sock")
            with pytest.raises(OSError):
                srv.serve_in_thread()
        assert os.umask(0o022) == 0o022
    finally:
        os.umask(old)


@pytest.mark.parametrize("mask", [0o000, 0o022])
def test_every_directory_the_server_creates_is_owner_only(mask: int) -> None:
    """With no XDG_RUNTIME_DIR the socket sits two levels below /tmp; both are ours to make."""
    old = os.umask(mask)
    try:
        with _short_dir() as d:
            existing = stat.S_IMODE(os.stat(d).st_mode)
            path = Path(d) / "rt" / "app" / "s.sock"
            srv = JsonRpcServer.unix(path)
            srv.serve_in_thread()
            try:
                assert stat.S_IMODE(os.stat(path.parent).st_mode) == 0o700
                assert stat.S_IMODE(os.stat(path.parent.parent).st_mode) == 0o700
                assert stat.S_IMODE(os.stat(d).st_mode) == existing
            finally:
                srv.shutdown()
    finally:
        os.umask(old)


def test_a_directory_of_another_user_is_refused_by_both_ends(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with _short_dir() as d:
        path = Path(d) / "app" / "s.sock"
        path.parent.mkdir()
        other = os.geteuid() + 1
        monkeypatch.setattr(ownership, "trusted_uids", lambda: frozenset({other}))
        with pytest.raises(PermissionError, match="another user"):
            JsonRpcServer.unix(path).serve_in_thread()
        assert not path.exists()
        client = JsonRpcClient.unix(path)
        assert not client.is_reachable()
        with pytest.raises(IpcUntrustedError, match="another user"):
            client.call("status")


def test_a_symlink_is_accepted_only_from_a_trusted_user(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with _short_dir() as d:
        (Path(d) / "real").mkdir()
        (Path(d) / "rt").symlink_to(Path(d) / "real")
        path = Path(d) / "rt" / "s.sock"
        assert ownership.socket_dir_problem(path) is None
        real_lstat = os.lstat

        def lstat(target, **kwargs):
            st = real_lstat(target, **kwargs)
            if str(target) != str(path.parent):
                return st
            fields = list(st[:10])
            fields[stat.ST_UID] = os.geteuid() + 1
            return os.stat_result(fields)

        monkeypatch.setattr(ownership.os, "lstat", lstat)
        problem = ownership.socket_dir_problem(path)
        assert problem is not None and "symlink" in problem


def test_world_writable_directory_is_refused_by_client_and_tightened_by_server() -> None:
    with _short_dir() as d:
        path = Path(d) / "app" / "s.sock"
        path.parent.mkdir()
        path.parent.chmod(0o777)
        with pytest.raises(IpcUntrustedError, match="writable by every user"):
            JsonRpcClient.unix(path).call("status")
        srv = JsonRpcServer.unix(path)
        srv.serve_in_thread()
        try:
            assert stat.S_IMODE(os.stat(path.parent).st_mode) == 0o755
            assert JsonRpcClient.unix(path).is_reachable()
        finally:
            srv.shutdown()


def test_root_also_accepts_the_user_it_acts_for(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ownership.os, "geteuid", lambda: 0)
    monkeypatch.setenv("SUDO_UID", "4242")
    assert {0, 4242} <= ownership.trusted_uids()


def test_status_gives_the_ownership_reason_not_starting_up(monkeypatch) -> None:
    from types import SimpleNamespace

    from typer.testing import CliRunner

    import yazses.cli as cli

    def refuse(*_a, **_k):
        raise IpcUntrustedError("/x/y.sock", "it belongs to another user")

    platform = SimpleNamespace(
        lifecycle=SimpleNamespace(is_running=lambda: True, read_pid=lambda: 1),
        paths=SimpleNamespace(ipc_socket="/x/y.sock"),
        ipc_client_factory=lambda _p: SimpleNamespace(call=refuse),
    )
    monkeypatch.setattr(cli, "get_platform", lambda: platform)
    result = CliRunner().invoke(cli.app, ["status"])
    assert result.output.count("another user") == 1
    assert "starting up" not in result.output
