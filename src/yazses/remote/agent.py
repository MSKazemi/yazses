"""yazses-agent — lightweight remote text injection agent.

Listens on a local TCP port and accepts JSON-RPC inject(text) calls.
Has zero faster-whisper, sounddevice, or audio dependencies (ADR-001).

``yazses remote`` starts it, over SSH, as:

    yazses-agent --listen 9875 --token-stdin

It then requires the token it read from stdin on every request -- a loopback port is open
to every account on the host, and what arrives here is typed into the user's session --
and exits when stdin closes, which is when the SSH session ends.
"""
from __future__ import annotations

import asyncio
import hmac
import json
import logging
import os
import sys
import threading

from yazses.remote.forwarder import READY_MESSAGE

log = logging.getLogger(__name__)

#: How long a connection may take to send its request line.
_REQUEST_TIMEOUT_S = 10.0
_UNAUTHORIZED = -32001
#: The longest request line. asyncio's default of 64 KiB is about 11,000 characters of a
#: non-Latin script once JSON has escaped them (six bytes each), which a long take with a
#: raised ``max_record_seconds`` can exceed. Bounded, because the token is checked only
#: after the line has been read.
_MAX_REQUEST_BYTES = 1024 * 1024
#: The most connections held while their request line has not arrived. Above it the oldest
#: is dropped, so idle connections can use up neither the process's file descriptors nor
#: its memory, and a new client is still served.
_MAX_WAITING_CONNECTIONS = 32


def _authorised(request: dict, token: str) -> bool:
    given = request.get("auth")
    if not isinstance(given, str):
        return False
    return hmac.compare_digest(
        given.encode("utf-8", "surrogatepass"), token.encode("utf-8", "surrogatepass")
    )


async def _handle_client(
    reader: asyncio.StreamReader,
    writer: asyncio.StreamWriter,
    injector,
    token: str = "",
    waiting: dict[asyncio.StreamWriter, None] | None = None,
) -> None:
    if waiting is not None:
        waiting[writer] = None
        if len(waiting) > _MAX_WAITING_CONNECTIONS:
            oldest = next(iter(waiting))
            del waiting[oldest]
            oldest.transport.abort()
    try:
        try:
            data = await asyncio.wait_for(reader.readline(), timeout=_REQUEST_TIMEOUT_S)
        except asyncio.TimeoutError:
            return
        finally:
            # A dropped connection is no longer listed, and what it had sent is ignored.
            dropped = waiting is not None and waiting.pop(writer, False) is False
        if dropped or not data:
            return
        try:
            request = json.loads(data.decode())
        except json.JSONDecodeError as e:
            response = {"jsonrpc": "2.0", "error": {"code": -32700, "message": str(e)}, "id": None}
            writer.write((json.dumps(response) + "\n").encode())
            await writer.drain()
            return

        if not isinstance(request, dict) or (token and not _authorised(request, token)):
            # Nothing from the request is echoed, and nothing is injected.
            log.warning("rejected a request without this session's token")
            response = {
                "jsonrpc": "2.0",
                "error": {"code": _UNAUTHORIZED, "message": "Unauthorized"},
                "id": None,
            }
            writer.write((json.dumps(response) + "\n").encode())
            await writer.drain()
            return

        method = request.get("method", "")
        params = request.get("params", {})
        req_id = request.get("id")

        if method == "inject":
            text = params.get("text", "")
            try:
                injector.inject(text)
                response = {"jsonrpc": "2.0", "result": {"ok": True}, "id": req_id}
            except Exception as exc:
                response = {"jsonrpc": "2.0", "error": {"code": -32603, "message": str(exc)}, "id": req_id}
        elif method == "keys":
            # The remote injector has always implemented these; the protocol had no way
            # to ask for them, so every voice COMMAND ("save", "copy", "undo") was a
            # silent no-op in remote mode while dictation worked.
            keys = params.get("keys") or []
            try:
                injector.inject_key_sequence([str(k) for k in keys])
                response = {"jsonrpc": "2.0", "result": {"ok": True}, "id": req_id}
            except Exception as exc:
                response = {"jsonrpc": "2.0", "error": {"code": -32603, "message": str(exc)}, "id": req_id}
        elif method == "backspaces":
            try:
                injector.inject_backspaces(int(params.get("count") or 0))
                response = {"jsonrpc": "2.0", "result": {"ok": True}, "id": req_id}
            except Exception as exc:
                response = {"jsonrpc": "2.0", "error": {"code": -32603, "message": str(exc)}, "id": req_id}
        elif method == "ping":
            response = {"jsonrpc": "2.0", "result": {"pong": True}, "id": req_id}
        else:
            response = {
                "jsonrpc": "2.0",
                "error": {"code": -32601, "message": f"Method not found: {method}"},
                "id": req_id,
            }

        writer.write((json.dumps(response) + "\n").encode())
        await writer.drain()
    except Exception as exc:
        log.error("agent client handler error: %s", exc)
    finally:
        writer.close()


def _watch_session(fd: int, on_end) -> threading.Thread:
    """Call *on_end* once the descriptor *fd* reaches end of file.

    Reads the descriptor itself, not ``sys.stdin``: a thread blocked inside the buffered
    stream holds its lock, which can abort the interpreter at shutdown.
    """
    def _run() -> None:
        try:
            while os.read(fd, 4096):
                pass
        except OSError:
            log.debug("could not read the session input", exc_info=True)
        on_end()

    thread = threading.Thread(target=_run, name="agent-session", daemon=True)
    thread.start()
    return thread


async def _run_server(port: int, injector, token: str = "", session_fd: int | None = None) -> None:
    waiting: dict[asyncio.StreamWriter, None] = {}
    server = await asyncio.start_server(
        lambda r, w: _handle_client(r, w, injector, token, waiting),
        host="127.0.0.1",
        port=port,
        limit=_MAX_REQUEST_BYTES,
    )
    log.info(READY_MESSAGE, port)
    async with server:
        if session_fd is None:
            await server.serve_forever()
            return
        loop = asyncio.get_running_loop()
        ended = asyncio.Event()
        _watch_session(session_fd, lambda: loop.call_soon_threadsafe(ended.set))
        await ended.wait()
        log.info("SSH session ended; yazses-agent stopping")


def main() -> None:
    import argparse
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    parser = argparse.ArgumentParser(description="YazSes remote text injection agent")
    parser.add_argument(
        "--listen",
        type=int,
        default=9875,
        metavar="PORT",
        help="Local TCP port to listen on (default: 9875)",
    )
    parser.add_argument(
        "--token-stdin",
        action="store_true",
        help=(
            "Read a session token from the first line of stdin, require it on every "
            "request, and exit when stdin closes (how `yazses remote` starts the agent)"
        ),
    )
    args = parser.parse_args()

    token = ""
    session_fd = None
    if args.token_stdin:
        token = sys.stdin.readline().strip()
        if not token:
            parser.error("--token-stdin: no token on standard input")
        session_fd = sys.stdin.fileno()
    else:
        log.warning(
            "started without --token-stdin: any account on this host can send keystrokes "
            "to this agent. `yazses remote` starts its own agent; none is needed by hand."
        )

    from yazses.remote.inject import get_remote_injector
    injector = get_remote_injector()
    log.info("yazses-agent using injector: %s", type(injector).__name__)

    try:
        asyncio.run(_run_server(args.listen, injector, token, session_fd))
    except KeyboardInterrupt:
        log.info("yazses-agent stopped")


if __name__ == "__main__":
    main()
