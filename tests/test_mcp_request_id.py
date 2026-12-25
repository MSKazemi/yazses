"""A request id the server cannot put back on the wire must not reach the wire.

`mcp/protocol.py` echoes `id` into its reply. `1e400` is legal JSON and parses to
infinity, which was written back as the bare token `Infinity` (not JSON), and a
deeply nested array can parse and then be too deep to encode, which ended the session.
"""

from __future__ import annotations

import io
import json

import pytest

from yazses.config import Config
from yazses.mcp.server import serve

_AFTER = '{"jsonrpc":"2.0","id":"after","method":"ping"}'


def _reject(token: str) -> None:
    raise AssertionError(f"reply holds the non-JSON token {token}")


def _session(line: str) -> list[dict]:
    out = io.StringIO()
    assert serve(Config(), stdin=io.StringIO(f"{line}\n{_AFTER}\n"), stdout=out) == 0
    return [json.loads(x, parse_constant=_reject) for x in out.getvalue().splitlines()]


@pytest.mark.parametrize("method", ["ping", "tools/list", "nope"])
@pytest.mark.parametrize("rid", ["1e400", "NaN", "true", "[1]", '{"a":1}'])
def test_an_unusable_id_is_refused_with_a_null_id(method: str, rid: str) -> None:
    replies = _session(f'{{"jsonrpc":"2.0","id":{rid},"method":"{method}"}}')

    refused = [r for r in replies if r["id"] is None]
    assert [r["error"]["code"] for r in refused] == [-32600]
    assert any(r["id"] == "after" and r.get("result") == {} for r in replies)


@pytest.mark.parametrize("depth", [500, 900, 950, 970, 980, 990, 5000, 100_000])
@pytest.mark.parametrize("method", ["ping", "tools/list"])
def test_a_deeply_nested_id_does_not_end_the_session(method: str, depth: int) -> None:
    rid = "[" * depth + "]" * depth
    replies = _session(f'{{"jsonrpc":"2.0","id":{rid},"method":"{method}"}}')

    assert any(r["id"] == "after" for r in replies)
    assert all(r["id"] in (None, "after") for r in replies)


def test_a_batched_initialize_does_not_echo_an_unusable_id() -> None:
    init = (
        '{"jsonrpc":"2.0","id":0,"method":"initialize",'
        '"params":{"protocolVersion":"2025-03-26"}}'
    )
    batch = '[{"jsonrpc":"2.0","id":1e400,"method":"initialize"}]'
    replies = _session(f"{init}\n{batch}")

    refused = [r for r in replies if isinstance(r, list)]
    assert [m["id"] for m in refused[0]] == [None]
