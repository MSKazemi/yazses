"""Local TCP proxy — bridges the daemon's InjectorBackend to the SSH-tunnelled agent.

The daemon (local machine) sends inject(text) JSON-RPC calls to localhost:9875.
SSH forwards port 9875 to the remote machine where yazses-agent is listening.
This means text flows: daemon → local_proxy → SSH tunnel → remote agent → remote injector.
"""
from __future__ import annotations

import json
import logging
from collections.abc import Callable
from typing import Any

log = logging.getLogger(__name__)

# `asyncio` is imported inside each method rather than here: the daemon imports this
# module on every start, remote mode is off by default, and asyncio costs ~11 ms of
# cold start that a local-only user would pay for nothing.

#: Extra time to wait for the answer, per character or backspace and per key press. The
#: agent answers only after it has typed, so a long take must not read as a failure.
_SECONDS_PER_CHAR = 0.02
_SECONDS_PER_KEY = 0.05

#: Errors the agent returns before it touches the keyboard: bad JSON, unknown method,
#: wrong token.
_NOTHING_TYPED_CODES = frozenset({-32700, -32601, -32001})


class RemoteInjectionError(RuntimeError):
    """The remote agent did not confirm a keyboard call.

    ``maybe_typed`` is True when the request may have reached the agent, so some or all
    of it may be on the remote screen; such a call must not be sent again. The message
    never carries the text that was sent.
    """

    def __init__(self, message: str, *, maybe_typed: bool) -> None:
        super().__init__(message)
        self.maybe_typed = maybe_typed


def _failed(message: str, *, maybe_typed: bool) -> RemoteInjectionError:
    log.warning("%s", message)
    return RemoteInjectionError(message, maybe_typed=maybe_typed)


def _answer_budget(params: dict[str, Any]) -> float:
    """Seconds the agent may need to carry out *params*, on top of the base timeout."""
    chars = len(params.get("text", "")) + int(params.get("count", 0))
    return chars * _SECONDS_PER_CHAR + len(params.get("keys", ())) * _SECONDS_PER_KEY


class RemoteInjectorProxy:
    """InjectorBackend-compatible class that forwards calls over TCP to the agent.

    Used by the daemon when in REMOTE_ACTIVE mode instead of the local injector.
    """

    def __init__(
        self,
        host: str = "127.0.0.1",
        port: int = 9875,
        timeout: float = 5.0,
        *,
        token: str = "",
        is_alive: Callable[[], bool] | None = None,
        on_uncertain: Callable[[], None] | None = None,
    ) -> None:
        self._host = host
        self._port = port
        self._timeout = timeout
        #: The session secret the agent requires (``RemoteForwarder.token``).
        self._token = token
        #: Whether our tunnel is still up (``RemoteForwarder.is_connected``). Once it is
        #: gone, any local program can take the port, so nothing may be sent to it.
        self._is_alive = is_alive
        #: Called when a request may have typed but was not confirmed. The daemon drops
        #: its "scratch that" and undo history there, whichever feature sent the call.
        self._on_uncertain = on_uncertain

    def inject(self, text: str) -> None:
        if not text:
            return
        self._call("inject", {"text": text})

    def inject_backspaces(self, count: int) -> None:
        """Forward a backspace run to the agent.

        These two were `pass  # Not forwarded in v0.3.0`, which made every voice COMMAND
        a silent no-op in remote mode: `commands/dispatch.py` routes everything that is
        not DICTATE through `inject_key_sequence`, so "save", "copy" and "undo" reached
        this method and stopped. Dictation worked, so nothing looked broken -- the user
        says "save", is watching the *remote* screen, and nothing happens or is said.

        The remote injector on the other end has implemented both all along
        (`remote/inject.py`); only the protocol had no way to ask.
        """
        if count <= 0:
            return
        self._call("backspaces", {"count": int(count)})

    def inject_key_sequence(self, keys: list[str]) -> None:
        """Forward a key sequence to the agent. See :meth:`inject_backspaces`.

        An older agent answers "Method not found", which raises
        :class:`RemoteInjectionError` like any other call that typed nothing.
        """
        if not keys:
            return
        self._call("keys", {"keys": [str(k) for k in keys]})

    def _call(self, method: str, params: dict[str, Any]) -> None:
        import asyncio

        try:
            asyncio.run(self._send_rpc(method, params))
        except RemoteInjectionError as exc:
            if exc.maybe_typed and self._on_uncertain is not None:
                self._on_uncertain()
            raise

    async def _send_rpc(self, method: str, params: dict[str, Any]) -> Any:
        """Send one request and return its result. It is sent once and never retried.

        Raises :class:`RemoteInjectionError` unless the agent confirms the call.
        """
        import asyncio

        if self._is_alive is not None and not self._is_alive():
            raise _failed(
                "remote tunnel is down; nothing was sent. Run `yazses remote --stop`, "
                "then connect again.",
                maybe_typed=False,
            )
        try:
            reader, writer = await asyncio.wait_for(
                asyncio.open_connection(self._host, self._port),
                timeout=self._timeout,
            )
        except (asyncio.TimeoutError, OSError) as exc:
            raise _failed(
                f"remote agent unreachable: {type(exc).__name__}", maybe_typed=False
            ) from exc

        body: dict[str, Any] = {"jsonrpc": "2.0", "method": method, "params": params, "id": 1}
        if self._token:
            body["auth"] = self._token
        budget = self._timeout + _answer_budget(params)
        # From the first byte written, a failure cannot tell whether the agent typed.
        try:
            writer.write((json.dumps(body) + "\n").encode())
            await writer.drain()
            data = await asyncio.wait_for(reader.readline(), timeout=budget)
            response = json.loads(data.decode()) if data else None
        except asyncio.TimeoutError as exc:
            raise _failed(f"remote agent timeout after {budget:.1f}s", maybe_typed=True) from exc
        except (OSError, ValueError) as exc:
            raise _failed(
                f"remote connection failed: {type(exc).__name__}", maybe_typed=True
            ) from exc
        finally:
            writer.close()
        try:
            await writer.wait_closed()
        except Exception:
            pass  # the connection is being dropped anyway; the original error stands

        if response is None:
            raise _failed(
                "remote agent closed the connection without answering; "
                "nothing may have been typed",
                maybe_typed=True,
            )
        if not isinstance(response, dict) or "result" not in response:
            error = response.get("error") if isinstance(response, dict) else None
            code = error.get("code") if isinstance(error, dict) else None
            # The code only: the agent's message can quote the command line, text included.
            raise _failed(
                f"remote agent error {code} for {method!r}",
                maybe_typed=code not in _NOTHING_TYPED_CODES,
            )
        return response["result"]

    def is_reachable(self) -> bool:
        """Check if the remote agent is reachable."""
        import socket
        try:
            with socket.create_connection((self._host, self._port), timeout=2.0):
                return True
        except (OSError, ConnectionRefusedError):
            return False
