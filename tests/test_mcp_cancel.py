"""`notifications/cancelled` while a tool call is running or waiting its turn."""

from __future__ import annotations

import io
import json
import threading

from yazses.config import Config
from yazses.mcp import server as server_mod
from yazses.mcp.protocol import ToolSpec


def _call(rid: object, question: str) -> str:
    return json.dumps({
        "jsonrpc": "2.0", "id": rid, "method": "tools/call",
        "params": {"name": "ask_human", "arguments": {"question": question}},
    }) + "\n"


def _cancel(rid: object) -> str:
    return json.dumps({
        "jsonrpc": "2.0", "method": "notifications/cancelled",
        "params": {"requestId": rid},
    }) + "\n"


def _run(monkeypatch, lines: list[str]) -> tuple[list[str], list[object]]:
    """Serve *lines*; the first call runs while the other lines arrive."""
    started = threading.Event()
    drained = threading.Event()
    asked: list[str] = []

    def ask(question: str) -> str:
        asked.append(question)
        started.set()
        assert drained.wait(10)
        return "yes"

    def stdin():
        yield lines[0]
        assert started.wait(10)  # the first call is running from here on
        yield from lines[1:]
        drained.set()

    tool = ToolSpec(
        name="ask_human",
        description="fake",
        schema={"type": "object", "properties": {"question": {"type": "string"}}},
        run=ask,
    )
    monkeypatch.setattr(server_mod, "build_tools", lambda _config: (tool,))
    out = io.StringIO()
    assert server_mod.serve(Config(), stdin=stdin(), stdout=out) == 0
    return asked, [json.loads(line)["id"] for line in out.getvalue().splitlines()]


def test_a_cancelled_queued_question_is_never_asked(monkeypatch) -> None:
    asked, replied = _run(
        monkeypatch, [_call(1, "first"), _call(2, "second"), _cancel(2), _call(3, "third")]
    )
    assert asked == ["first", "third"]
    assert replied == [1, 3]


def test_a_cancelled_running_call_gets_no_reply(monkeypatch) -> None:
    asked, replied = _run(monkeypatch, [_call(1, "first"), _cancel(1)])
    assert asked == ["first"]
    assert replied == []


def test_a_cancellation_for_another_id_type_changes_nothing(monkeypatch) -> None:
    asked, replied = _run(monkeypatch, [_call(1, "first"), _cancel("1"), _cancel(99)])
    assert asked == ["first"]
    assert replied == [1]
