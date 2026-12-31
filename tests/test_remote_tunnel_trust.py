"""The two ends of the `yazses remote` tunnel are loopback ports, which anyone can open.

Three properties keep dictated text, and the remote keyboard, with their owner:

* the forward is *local* (`ssh -L`), so what listens where the proxy connects is ssh;
* every request carries a per-session token that reaches the agent on stdin, never in an
  argument list;
* nothing is sent before the agent says it is listening, or after the tunnel is gone.

No ssh and no network beyond loopback: the ssh process is a stand-in.
"""

from __future__ import annotations

import asyncio
import io
import json
import os
import threading
import types
from unittest.mock import MagicMock

import pytest

from yazses.core.daemon import Daemon, TrayState
from yazses.ipc.protocol import Request
from yazses.remote import forwarder as forwarder_mod
from yazses.remote.agent import _handle_client, _run_server
from yazses.remote.forwarder import READY_MESSAGE, RemoteForwarder, host_problem
from yazses.remote.local_proxy import RemoteInjectionError, RemoteInjectorProxy

_READY = ("INFO " + READY_MESSAGE % 9875 + "\n").encode()


class _Process:
    def __init__(self, stderr: bytes, exit_code: int | None = None) -> None:
        self.stdin = io.BytesIO()
        self.stderr = io.BytesIO(stderr)
        self.pid = 4242
        self.returncode = exit_code
        self.terminated = False

    def poll(self):
        return self.returncode

    def terminate(self) -> None:
        self.terminated = True
        self.returncode = -15

    def wait(self, timeout=None):
        return self.returncode

    def kill(self) -> None:
        self.returncode = -9


def _spawn(monkeypatch, process: _Process) -> list:
    seen: list = []

    def _popen(cmd, **kwargs):
        seen.append((cmd, kwargs))
        return process

    monkeypatch.setattr(forwarder_mod.shutil, "which", lambda name: "/usr/bin/ssh")
    monkeypatch.setattr(forwarder_mod.subprocess, "Popen", _popen)
    return seen


# --- the forwarder -------------------------------------------------------------------


def test_the_tunnel_listens_here_and_connects_there(monkeypatch):
    process = _Process(_READY)
    seen = _spawn(monkeypatch, process)
    fwd = RemoteForwarder()
    fwd.connect("user@example.invalid")
    try:
        cmd = seen[0][0]
        assert "-R" not in cmd
        assert cmd[cmd.index("-L") + 1] == "127.0.0.1:9875:127.0.0.1:9875"
        assert "-T" in cmd
        assert cmd[-1] == "--token-stdin"
        assert fwd.is_connected()
    finally:
        fwd.disconnect()


def test_the_token_travels_on_stdin_only(monkeypatch):
    process = _Process(_READY)
    seen = _spawn(monkeypatch, process)
    fwd = RemoteForwarder()
    fwd.connect("example.invalid")
    try:
        assert len(fwd.token) >= 32
        assert process.stdin.getvalue() == (fwd.token + "\n").encode()
        assert all(fwd.token not in arg for arg in seen[0][0])
    finally:
        fwd.disconnect()


def test_each_session_has_its_own_token(monkeypatch):
    tokens = set()
    for _ in range(2):
        _spawn(monkeypatch, _Process(_READY))
        fwd = RemoteForwarder()
        fwd.connect("example.invalid")
        tokens.add(fwd.token)
        fwd.disconnect()
    assert len(tokens) == 2


def test_an_agent_that_never_listens_is_a_failure(monkeypatch):
    process = _Process(b"")
    _spawn(monkeypatch, process)
    fwd = RemoteForwarder()
    with pytest.raises(RuntimeError, match="did not report"):
        fwd.connect("example.invalid", ready_timeout_s=0.3)
    assert process.terminated
    assert not fwd.is_connected()


def test_an_older_remote_agent_is_named_in_the_error(monkeypatch):
    said = b"yazses-agent: error: unrecognized arguments: --token-stdin\n"
    _spawn(monkeypatch, _Process(said, exit_code=2))
    with pytest.raises(RuntimeError, match="Upgrade YazSes on the remote host"):
        RemoteForwarder().connect("example.invalid")


@pytest.mark.parametrize("host", ["", "-oSomething=1", "a b", "host\nname", "host\x00"])
def test_a_destination_ssh_would_misread_is_refused(monkeypatch, host):
    seen = _spawn(monkeypatch, _Process(_READY))
    assert host_problem(host)
    with pytest.raises(RuntimeError):
        RemoteForwarder().connect(host)
    assert seen == []


@pytest.mark.parametrize(
    "host", ["example.invalid", "user@example.invalid", "ssh://user@example.invalid:2222", "my-box"]
)
def test_ordinary_destinations_are_accepted(host):
    assert host_problem(host) == ""


# --- the agent -----------------------------------------------------------------------


def _ask(request: object, token: str) -> tuple[MagicMock, dict]:
    injector = MagicMock()
    out = bytearray()

    async def _run() -> None:
        reader = asyncio.StreamReader()
        reader.feed_data((json.dumps(request) + "\n").encode())
        reader.feed_eof()
        writer = MagicMock()
        writer.write = out.extend

        async def _drain() -> None:
            pass

        writer.drain = _drain
        await _handle_client(reader, writer, injector, token)

    asyncio.run(_run())
    return injector, json.loads(out.decode())


@pytest.mark.parametrize("auth", [None, "", "wrong", 7, ["secret"]])
@pytest.mark.parametrize(
    "method, params",
    [("inject", {"text": "hi"}), ("keys", {"keys": ["ctrl+s"]}), ("backspaces", {"count": 2})],
)
def test_a_request_without_the_token_does_nothing(auth, method, params):
    request = {"jsonrpc": "2.0", "method": method, "params": params, "id": 1}
    if auth is not None:
        request["auth"] = auth
    injector, reply = _ask(request, "secret")
    assert reply["error"]["code"] == -32001
    assert injector.method_calls == []


def test_a_request_with_the_token_is_served():
    request = {"method": "inject", "params": {"text": "hi"}, "id": 1, "auth": "secret"}
    injector, reply = _ask(request, "secret")
    assert reply["result"] == {"ok": True}
    injector.inject.assert_called_once_with("hi")


def test_a_non_object_request_is_refused():
    injector, reply = _ask([1, 2], "")
    assert "error" in reply
    assert injector.method_calls == []


def test_the_session_agent_stops_when_its_input_closes():
    read_fd, write_fd = os.pipe()

    async def _run() -> None:
        task = asyncio.create_task(_run_server(0, MagicMock(), "secret", read_fd))
        await asyncio.sleep(0.2)
        assert not task.done()
        os.close(write_fd)
        await asyncio.wait_for(task, timeout=10)

    try:
        asyncio.run(_run())
    finally:
        os.close(read_fd)


# --- the proxy -----------------------------------------------------------------------


def _serve(handler):
    """A loopback server on an ephemeral port, in its own thread; returns (port, stop)."""
    started = threading.Event()
    box: dict = {}

    async def _main() -> None:
        stop = asyncio.Event()
        server = await asyncio.start_server(handler, host="127.0.0.1", port=0)
        box["port"] = server.sockets[0].getsockname()[1]
        box["stop"] = (asyncio.get_running_loop(), stop)
        started.set()
        async with server:
            await stop.wait()

    thread = threading.Thread(target=lambda: asyncio.run(_main()), daemon=True)
    thread.start()
    assert started.wait(5)

    def _stop() -> None:
        loop, event = box["stop"]
        loop.call_soon_threadsafe(event.set)
        thread.join(5)

    return box["port"], _stop


def test_the_proxy_and_agent_agree_on_the_token():
    injector = MagicMock()
    port, stop = _serve(lambda r, w: _handle_client(r, w, injector, "secret"))
    try:
        with pytest.raises(RemoteInjectionError):
            RemoteInjectorProxy(port=port, token="other").inject("no")
        assert injector.method_calls == []
        RemoteInjectorProxy(port=port, token="secret").inject("yes")
        injector.inject.assert_called_once_with("yes")
    finally:
        stop()


def test_nothing_is_sent_once_the_tunnel_is_down():
    connections: list = []

    async def _whoever_took_the_port(reader, writer) -> None:
        connections.append(await reader.readline())
        writer.close()

    port, stop = _serve(_whoever_took_the_port)
    try:
        proxy = RemoteInjectorProxy(port=port, token="secret", is_alive=lambda: False)
        for call, arg in (
            (proxy.inject, "words"),
            (proxy.inject_key_sequence, ["ctrl+s"]),
            (proxy.inject_backspaces, 1),
        ):
            with pytest.raises(RemoteInjectionError):
                call(arg)
        assert connections == []
    finally:
        stop()


# --- the daemon ----------------------------------------------------------------------


class _Pending:
    """Holds the connect thread's body so a test can run it when it chooses."""

    def __init__(self) -> None:
        self.bodies: list = []

    def namespace(self):
        outer = self

        class _Thread:
            def __init__(self, target, **_kw) -> None:
                self._target = target

            def start(self) -> None:
                outer.bodies.append(self._target)

        return types.SimpleNamespace(Thread=_Thread)


def _daemon() -> Daemon:
    daemon = object.__new__(Daemon)
    daemon._lock = threading.RLock()
    daemon._state = types.SimpleNamespace(state=TrayState.IDLE, last_error=None)
    daemon._config = types.SimpleNamespace(
        remote=types.SimpleNamespace(ssh_port=22, key_file="", agent_port=9875)
    )
    daemon._remote_forwarder = None
    daemon._remote_injector = None
    daemon._remote_generation = 0
    daemon._resting_state = lambda: TrayState.IDLE
    return daemon


def _request(method: str, **params) -> Request:
    return Request(method=method, params=params, id=1)


def test_stop_cancels_a_connect_that_is_still_in_progress(mocker):
    pending = _Pending()
    fwd = MagicMock()
    mocker.patch("yazses.core.daemon.threading", pending.namespace())
    mocker.patch("yazses.core.daemon.RemoteForwarder", return_value=fwd)
    daemon = _daemon()

    daemon._handle_remote_start(_request("remote_start", host="example.invalid"))
    daemon._handle_remote_stop(_request("remote_stop"))
    pending.bodies[0]()  # ssh comes up only now

    assert daemon._remote_injector is None
    assert daemon._remote_forwarder is None
    assert daemon._state.state is TrayState.IDLE
    fwd.disconnect.assert_called_once_with()


def test_the_daemon_gives_the_proxy_the_session_token_and_liveness(mocker):
    pending = _Pending()
    fwd = MagicMock()
    fwd.token = "secret"
    proxy = mocker.patch("yazses.core.daemon.RemoteInjectorProxy")
    mocker.patch("yazses.core.daemon.threading", pending.namespace())
    mocker.patch("yazses.core.daemon.RemoteForwarder", return_value=fwd)
    daemon = _daemon()

    daemon._handle_remote_start(_request("remote_start", host="example.invalid"))
    pending.bodies[0]()

    assert daemon._state.state is TrayState.REMOTE_ACTIVE
    assert proxy.call_args.kwargs["token"] == "secret"
    assert proxy.call_args.kwargs["is_alive"] is fwd.is_connected


def test_a_second_start_does_not_orphan_a_live_session(mocker):
    pending = _Pending()
    mocker.patch("yazses.core.daemon.threading", pending.namespace())
    daemon = _daemon()
    live = MagicMock()
    live.is_connected.return_value = True
    daemon._remote_forwarder = live

    reply = daemon._handle_remote_start(_request("remote_start", host="example.invalid"))

    assert reply["ok"] is False
    assert "--stop" in str(reply["reason"])
    assert daemon._remote_forwarder is live
    assert pending.bodies == []
