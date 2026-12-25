"""In remote mode every voice *command* was a silent no-op.

`RemoteInjectorProxy` is the InjectorBackend the daemon uses while forwarding to an SSH
host. Two of its three methods were stubs:

    def inject_backspaces(self, count): pass  # Not forwarded in v0.3.0
    def inject_key_sequence(self, keys): pass  # Not forwarded in v0.3.0

`commands/dispatch.py` routes everything that is **not** DICTATE through
`inject_key_sequence`. So in remote mode "save", "copy", "paste" and "undo" reached that
`pass` and stopped — while dictation kept working, which is what made it invisible. The
user says "save", is watching the *remote* screen, and nothing happens and nothing is said.

It was never a missing capability. `remote/inject.py` — the injector running on the remote
host — has implemented `inject_backspaces` and `inject_key_sequence` all along. The agent's
JSON-RPC dispatch simply had no method for them, so there was no way to ask.

## Version skew

An older agent answers ``Method not found`` to the new methods, which the proxy raises as
an injection failure that typed nothing. No protocol version is needed for that.
"""

from __future__ import annotations

import asyncio
import threading
import time

import pytest

from yazses.remote.agent import _handle_client
from yazses.remote.local_proxy import RemoteInjectionError, RemoteInjectorProxy


class _Injector:
    """Stands in for the remote host's real injector."""

    def __init__(self) -> None:
        self.calls: list[tuple] = []

    def inject(self, text: str) -> None:
        self.calls.append(("inject", text))

    def inject_backspaces(self, count: int) -> None:
        self.calls.append(("backspaces", count))

    def inject_key_sequence(self, keys) -> None:
        self.calls.append(("keys", list(keys)))


def _serve_in_thread(handler):
    """Run `handler` as a loopback server on an EPHEMERAL port; return that port.

    Port 0, not a fixed number: a fixed one collided between tests here as soon as there
    was more than one, and would also collide with whatever the developer happens to be
    running.
    """
    ready: list = []
    started = threading.Event()

    async def _serve():
        server = await asyncio.start_server(handler, host="127.0.0.1", port=0)
        ready.append(server.sockets[0].getsockname()[1])
        started.set()
        async with server:
            await asyncio.sleep(5)

    threading.Thread(target=lambda: asyncio.run(_serve()), daemon=True).start()
    assert started.wait(3), "the test server never started"
    time.sleep(0.05)
    return ready[0]


@pytest.fixture
def agent():
    """A real agent on a real loopback socket, with a fake injector behind it."""
    injector = _Injector()
    port = _serve_in_thread(lambda r, w: _handle_client(r, w, injector))
    yield injector, RemoteInjectorProxy(port=port)


def test_dictation_still_crosses_the_tunnel(agent) -> None:
    """It always did; a regression here would be worse than the bug."""
    injector, proxy = agent
    proxy.inject("hello world")
    time.sleep(0.2)
    assert ("inject", "hello world") in injector.calls


def test_a_voice_command_reaches_the_remote_host(agent) -> None:
    """The defect: this used to stop at a `pass`."""
    injector, proxy = agent
    proxy.inject_key_sequence(["ctrl+s"])
    time.sleep(0.2)
    assert ("keys", ["ctrl+s"]) in injector.calls, (
        "a voice command was silently dropped in remote mode"
    )


def test_backspaces_reach_the_remote_host(agent) -> None:
    injector, proxy = agent
    proxy.inject_backspaces(3)
    time.sleep(0.2)
    assert ("backspaces", 3) in injector.calls


@pytest.mark.parametrize("call,arg", [("inject_key_sequence", []), ("inject_backspaces", 0)])
def test_an_empty_request_never_reaches_the_wire(agent, call, arg) -> None:
    """A round trip per empty command would be latency on the dictation hot path."""
    injector, proxy = agent
    getattr(proxy, call)(arg)
    time.sleep(0.2)
    assert injector.calls == []


def test_an_old_agent_is_reported_as_nothing_typed() -> None:
    """Version skew: the remote may predate these methods.

    It answers "Method not found", so the daemon must hear that nothing was typed.
    """
    async def _old_handle(reader, writer):
        import json

        await reader.readline()
        writer.write(
            (json.dumps({"jsonrpc": "2.0",
                         "error": {"code": -32601, "message": "Method not found: keys"},
                         "id": 1}) + "\n").encode()
        )
        await writer.drain()
        writer.close()

    port = _serve_in_thread(_old_handle)
    with pytest.raises(RemoteInjectionError) as caught:
        RemoteInjectorProxy(port=port).inject_key_sequence(["ctrl+s"])
    assert caught.value.maybe_typed is False


def test_an_unreachable_agent_raises_nothing_typed() -> None:
    """Nothing is listening: the daemon must not count the words as typed."""
    import socket

    with socket.socket() as spare:
        spare.bind(("127.0.0.1", 0))
        port = spare.getsockname()[1]
    proxy = RemoteInjectorProxy(port=port, timeout=0.5)
    for call, arg in (
        (proxy.inject_key_sequence, ["ctrl+s"]),
        (proxy.inject_backspaces, 2),
        (proxy.inject, "text"),
    ):
        with pytest.raises(RemoteInjectionError) as caught:
            call(arg)
        assert caught.value.maybe_typed is False


@pytest.mark.parametrize(
    "reply,maybe_typed",
    [
        (b"", True),
        (b"not json\n", True),
        (b'{"error": {"code": -32603, "message": "SECRET words"}}\n', True),
        (b'{"error": {"code": -32001, "message": "Unauthorized"}}\n', False),
    ],
)
def test_an_unconfirmed_call_raises_and_is_sent_once(reply, maybe_typed, caplog) -> None:
    requests: list[bytes] = []

    async def _handle(reader, writer):
        requests.append(await reader.readline())
        writer.write(reply)
        await writer.drain()
        writer.close()

    port = _serve_in_thread(_handle)
    with pytest.raises(RemoteInjectionError) as caught:
        RemoteInjectorProxy(port=port).inject("SECRET words")
    assert caught.value.maybe_typed is maybe_typed
    assert len(requests) == 1
    assert "SECRET" not in caplog.text + str(caught.value)


def test_no_answer_in_time_may_have_typed() -> None:
    async def _silent(reader, writer):
        await reader.readline()
        await asyncio.sleep(2)
        writer.close()

    port = _serve_in_thread(_silent)
    with pytest.raises(RemoteInjectionError) as caught:
        RemoteInjectorProxy(port=port, timeout=0.2).inject("x")
    assert caught.value.maybe_typed is True


@pytest.mark.parametrize("action", ["copy", "go_to_line"])
def test_a_failed_remote_command_does_not_type_its_own_words(action) -> None:
    from unittest.mock import MagicMock

    from yazses.commands.dispatch import dispatch
    from yazses.commands.grammar import CommandIntent, IntentType

    injector = MagicMock()
    injector.inject_key_sequence.side_effect = RemoteInjectionError("x", maybe_typed=True)
    intent = CommandIntent(
        intent=IntentType.EDIT, action=action, args={"n": "5"}, raw_text="spoken words"
    )
    with pytest.raises(RemoteInjectionError):
        dispatch(intent, injector)
    injector.inject.assert_not_called()


def test_the_remote_failure_is_diagnosed_as_remote() -> None:
    from yazses.system.diagnosis import INJECT, diagnose

    error = RemoteInjectionError("remote agent error from xdotool", maybe_typed=True)
    assert diagnose(error, where=INJECT).slug == "remote-not-typed"


@pytest.mark.parametrize(
    "reply,dropped",
    [
        (b"", 1),
        (b'{"error": {"code": -32001, "message": "Unauthorized"}}\n', 0),
    ],
)
def test_only_a_call_that_may_have_typed_drops_the_undo_history(reply, dropped) -> None:
    """"scratch that" repeated after a lost answer would delete the user's own text."""

    async def _handle(reader, writer):
        await reader.readline()
        writer.write(reply)
        await writer.drain()
        writer.close()

    calls: list[None] = []
    proxy = RemoteInjectorProxy(
        port=_serve_in_thread(_handle), on_uncertain=lambda: calls.append(None)
    )
    with pytest.raises(RemoteInjectionError):
        proxy.inject_key_sequence(["BackSpace"] * 3)
    assert len(calls) == dropped
