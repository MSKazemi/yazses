"""JSON-RPC batches (2025-03-26) and `ping` while a tool call runs."""

from __future__ import annotations

import io
import json
import threading

from yazses.config import Config
from yazses.mcp import server as server_mod
from yazses.mcp.protocol import ToolSpec


def _req(method: str, rid: object = None, **params: object) -> dict:
    message: dict = {"jsonrpc": "2.0", "method": method, "params": params}
    if rid is not None:
        message["id"] = rid
    return message


def _serve(version: str, *messages: object) -> list:
    init = _req("initialize", 0, protocolVersion=version)
    stdin = io.StringIO("".join(json.dumps(m) + "\n" for m in (init, *messages)))
    out = io.StringIO()
    assert server_mod.serve(Config(), stdin=stdin, stdout=out) == 0
    return [json.loads(line) for line in out.getvalue().splitlines()][1:]


def test_a_batch_is_answered_with_one_array() -> None:
    note = _req("notifications/initialized")
    replies = _serve("2025-03-26", [_req("ping", 1), note, _req("tools/list", 2), 5])
    assert len(replies) == 1
    assert [r["id"] for r in replies[0]] == [1, 2, None]
    assert replies[0][2]["error"]["code"] == -32600


def test_a_batch_of_notifications_is_not_answered() -> None:
    assert _serve("2025-03-26", [_req("notifications/initialized")]) == []


def test_an_empty_batch_and_a_batched_initialize_are_invalid() -> None:
    empty, batched = _serve("2025-03-26", [], [_req("initialize", 9)])
    assert empty["error"]["code"] == -32600
    assert batched[0]["id"] == 9 and batched[0]["error"]["code"] == -32600


def test_a_later_revision_has_no_batches() -> None:
    (reply,) = _serve("2025-06-18", [_req("tools/list", 1)])
    assert reply["error"]["code"] == -32600


def test_ping_is_answered_while_a_tool_runs(monkeypatch) -> None:
    started = threading.Event()
    ponged = threading.Event()
    lines: list[str] = []

    class Sink:
        def write(self, text: str) -> None:
            lines.append(text)
            if json.loads(text)["id"] == 2:
                ponged.set()

        def flush(self) -> None:
            pass

    def slow() -> str:
        started.set()
        return "in time" if ponged.wait(10) else "no pong"

    def stdin():
        yield json.dumps(_req("tools/call", 1, name="slow")) + "\n"
        assert started.wait(10)
        yield json.dumps(_req("ping", 2)) + "\n"

    tool = ToolSpec(name="slow", description="fake", schema={"type": "object"}, run=slow)
    monkeypatch.setattr(server_mod, "build_tools", lambda _config: (tool,))
    assert server_mod.serve(Config(), stdin=stdin(), stdout=Sink()) == 0
    replies = [json.loads(line) for line in lines]
    assert [r["id"] for r in replies] == [2, 1]
    assert replies[1]["result"]["content"][0]["text"] == "in time"
