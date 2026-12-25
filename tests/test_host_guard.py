"""The suite-wide guard in `tests/_host_guard.py` refuses every real route.

Each case that performs an effect is built so that nothing happens even if the guard
is gone: the files sit in a directory that does not exist, and the programs are named
by a path that does not exist.
"""
from __future__ import annotations

import os
import socket
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

from tests._host_guard import GUARD, REFUSED, HostGuard
from yazses.platform.factory import get_paths

pytestmark = pytest.mark.skipif(not GUARD.enabled, reason="the guard is switched off")

_NOWHERE = "yazses-guard-probe-that-does-not-exist"


def _probe() -> Path:
    return Path(get_paths().data_dir) / _NOWHERE / "file"


def test_resolving_the_real_paths_is_allowed():
    assert get_paths().ipc_socket


def test_a_real_file_cannot_be_written():
    for effect in (
        lambda: _probe().write_text("x"),
        lambda: _probe().parent.mkdir(),
        lambda: sqlite3.connect(_probe()),
    ):
        with pytest.raises(PermissionError, match=REFUSED):
            effect()
    GUARD.drain()


def test_removing_what_is_not_there_is_left_to_the_os():
    with pytest.raises(FileNotFoundError):
        os.unlink(_probe())
    _probe().unlink(missing_ok=True)


def test_a_temporary_file_is_not_judged(tmp_path):
    assert GUARD.protected(tmp_path / "daemon.sock") is None


@pytest.mark.skipif(sys.platform == "win32", reason="AF_UNIX transports are POSIX's")
def test_a_socket_beside_the_real_daemons_cannot_be_reached():
    path = str(Path(get_paths().state_dir) / "g.sock")
    assert GUARD.socket_target(path) == path
    with socket.socket(socket.AF_UNIX) as sock:
        with pytest.raises(PermissionError, match=REFUSED):
            sock.connect(str(_probe()))
    GUARD.drain()


@pytest.mark.parametrize("command", [["notify-send", "t"], ["xdotool", "type", "x"],
                                     ["wl-copy"], ["systemctl", "--user", "stop", "yazses"]])
def test_a_desktop_program_cannot_be_started(command):
    command = [os.path.join(os.sep, _NOWHERE, command[0]), *command[1:]]
    with pytest.raises(FileNotFoundError, match=REFUSED):
        subprocess.run(command, check=False)
    GUARD.drain()


@pytest.mark.skipif(sys.platform == "win32", reason="symlinks need a privilege there")
def test_a_final_symlink_is_followed_only_when_the_call_follows_it(tmp_path):
    guard = HostGuard()  # not installed: a stand-in root, judged and never touched
    guard.roots = frozenset({os.path.realpath(tmp_path / "real")})
    link = tmp_path / "link"
    link.symlink_to(tmp_path / "real" / "file")
    assert guard.protected(link) is None
    assert guard.protected(link, follow=True) == str(link)


@pytest.mark.parametrize("event", ["os.startfile", "webbrowser.open"])
def test_the_openers_that_start_no_listed_program_are_refused(event):
    with pytest.raises(FileNotFoundError, match=REFUSED):
        GUARD._hook(event, (_NOWHERE, "open"))
    GUARD.drain()


def test_queries_and_stubs_are_allowed(tmp_path):
    stub = tmp_path / "notify-send"
    stub.write_text("")
    assert GUARD.program(None, [str(stub), "title"]) is None
    assert GUARD.program(None, ["systemctl", "--user", "is-active", "yazses"]) is None
    assert GUARD.program(None, ["notify-send", "--help"]) is None
