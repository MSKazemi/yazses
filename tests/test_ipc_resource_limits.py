"""One local client cannot hold the Unix IPC server's threads, or take IPC away.

Real AF_UNIX sockets in a short /tmp directory; synthetic bytes only.
"""

from __future__ import annotations

import socket
import sys
import tempfile
import time
from collections.abc import Iterator
from pathlib import Path

import pytest

from yazses.ipc.client import IpcCallError, JsonRpcClient
from yazses.ipc.server import JsonRpcServer

pytestmark = pytest.mark.skipif(
    sys.platform not in ("linux", "darwin"),
    reason="Unix-domain sockets are POSIX-only",
)


@pytest.fixture
def sock_path() -> Iterator[Path]:
    # Short /tmp path: macOS AF_UNIX sun_path is only 104 bytes.
    with tempfile.TemporaryDirectory(prefix="il-", dir="/tmp") as d:
        yield Path(d) / "t.sock"


def _serve(path: Path) -> JsonRpcServer:
    server = JsonRpcServer.unix(path)
    server.register("ping", lambda req: "pong")
    server.serve_in_thread()
    return server


def _connect(path: Path) -> socket.socket:
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(10.0)
    s.connect(str(path))
    return s


def test_a_request_sent_a_byte_at_a_time_is_dropped_at_the_deadline(sock_path, monkeypatch):
    monkeypatch.setattr(JsonRpcServer, "_REQUEST_DEADLINE_S", 0.6)
    server = _serve(sock_path)
    try:
        with _connect(sock_path) as s:
            started = time.monotonic()
            closed = False
            while not closed and time.monotonic() - started < 8.0:
                try:
                    s.sendall(b" ")  # always inside the per-read timeout
                    s.settimeout(0.1)
                    closed = s.recv(1) == b""
                except TimeoutError:
                    continue
                except OSError:
                    closed = True
            assert closed, "the server kept reading past its deadline"
        assert JsonRpcClient.unix(sock_path).call("ping") == "pong"
    finally:
        server.shutdown()


def test_connections_beyond_the_limit_are_refused_and_slots_come_back(sock_path, monkeypatch):
    monkeypatch.setattr(JsonRpcServer, "_MAX_CONNECTIONS", 1)
    server = _serve(sock_path)
    try:
        client = JsonRpcClient.unix(sock_path)
        with _connect(sock_path):
            time.sleep(0.2)  # let the accept loop take the only slot
            with pytest.raises((IpcCallError, OSError)):
                client.call("ping")
        deadline = time.monotonic() + 8.0
        while True:
            try:
                assert client.call("ping") == "pong"
                break
            except (IpcCallError, OSError):
                assert time.monotonic() < deadline, "the slot was never released"
                time.sleep(0.05)
    finally:
        server.shutdown()


def test_a_failed_accept_does_not_end_ipc(sock_path, monkeypatch):
    real_socket = socket.socket
    failures: list[int] = []

    class _FlakyAccept(real_socket):
        def accept(self):
            if not failures:
                failures.append(1)
                raise OSError(24, "Too many open files")
            return super().accept()

    monkeypatch.setattr("yazses.ipc.server.socket.socket", _FlakyAccept)
    server = _serve(sock_path)
    monkeypatch.setattr("yazses.ipc.server.socket.socket", real_socket)
    try:
        assert JsonRpcClient.unix(sock_path, timeout_s=10.0).call("ping") == "pong"
        assert failures
    finally:
        server.shutdown()
