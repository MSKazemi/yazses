"""JSON-RPC client for the daemon's Unix-domain socket."""

from __future__ import annotations

import itertools
import logging
import socket
from pathlib import Path
from typing import Any

from yazses.ipc.ownership import peer_problem, socket_dir_problem
from yazses.ipc.protocol import INTERNAL_ERROR, NOT_REACHABLE, Request, Response, RpcError

log = logging.getLogger(__name__)
# The tray polls every second or so; say each refusal once per process.
_warned: set[str] = set()


class IpcCallError(RuntimeError):
    """Raised when an RPC call returns a JSON-RPC error."""

    def __init__(self, error: RpcError) -> None:
        super().__init__(f"[{error.code}] {error.message}")
        self.error = error


class IpcUnreachableError(IpcCallError):
    """Raised when the daemon socket isn't listening.

    ``socket_path`` is typed ``Path | str`` because it is only ever formatted
    into the message, and the Windows transport's identifier is a named pipe
    (``\\\\.\\pipe\\yazses-…``) rather than a filesystem path.
    """

    def __init__(self, socket_path: Path | str, cause: Exception | None = None) -> None:
        super().__init__(RpcError(code=NOT_REACHABLE, message=f"Daemon not reachable at {socket_path}"))
        self.socket_path = socket_path
        self.cause = cause


class IpcTimeoutError(IpcUnreachableError):
    """The daemon accepted the connection but did not answer within the wait.

    A subclass of :class:`IpcUnreachableError`, so every existing handler still
    catches it; a caller that can say something more useful than "not running"
    catches this one first. The distinction matters when the call has side
    effects: a daemon that is *slow* (it asked the question aloud, opened the app)
    may well have acted, whereas one that is *absent* certainly has not.
    """

    #: Seconds the caller waited. Set by the client that raised it.
    timeout_s: float | None = None


class IpcUntrustedError(IpcUnreachableError):
    """The socket, or the directory it is in, could be another user's. Nothing was sent."""

    def __init__(self, socket_path: Path | str, reason: str) -> None:
        super().__init__(socket_path)
        message = f"Not connecting to {socket_path}: {reason}"
        self.error = RpcError(code=NOT_REACHABLE, message=message)
        self.args = (f"[{NOT_REACHABLE}] {message}",)


def _warn_once(exc: IpcUntrustedError) -> None:
    message = exc.error.message
    if message not in _warned:
        _warned.add(message)
        log.warning(message)


class JsonRpcClient:
    """Synchronous JSON-RPC client.

    Each call opens a fresh connection, sends one request line, reads one
    response line, closes. Cheap; latency is dominated by daemon handler work.
    """

    _DEFAULT_TIMEOUT_S = 2.0

    def __init__(self, socket_path: Path, timeout_s: float = _DEFAULT_TIMEOUT_S) -> None:
        self._socket_path = socket_path
        self._timeout_s = timeout_s
        self._id_seq = itertools.count(1)

    @classmethod
    def unix(cls, socket_path: Path, timeout_s: float = _DEFAULT_TIMEOUT_S) -> JsonRpcClient:
        return cls(socket_path, timeout_s=timeout_s)

    def is_reachable(self) -> bool:
        try:
            with self._connect():
                return True
        except IpcUntrustedError as exc:
            _warn_once(exc)  # swallowed here, so this is the only report
            return False
        except OSError:
            return False

    def call(self, method: str, *, wait_s: float | None = None, **params: Any) -> Any:
        """One request, one response.

        ``wait_s`` overrides, for this call only, how long to wait for the
        daemon (default: the client's own short timeout, 2 s). It is named
        ``wait_s`` rather than ``timeout_s`` because ``timeout_s`` is already a
        *daemon-side* parameter of ``ask_human``; everything else in ``params``
        is sent to the daemon verbatim.
        """
        request = Request(method=method, params=params, id=next(self._id_seq))
        timeout = self._timeout_s if wait_s is None else wait_s
        try:
            with self._connect(timeout) as conn:
                conn.sendall(request.to_json().encode("utf-8") + b"\n")
                line = self._recv_line(conn)
        except TimeoutError as exc:
            err = IpcTimeoutError(self._socket_path, cause=exc)
            err.timeout_s = timeout
            raise err from exc
        except IpcUntrustedError as exc:
            # A process with no log handlers (the CLI) prints the exception itself;
            # logging too would show the reason twice.
            if logging.getLogger().handlers:
                _warn_once(exc)
            raise
        except OSError as exc:
            raise IpcUnreachableError(self._socket_path, cause=exc) from exc
        try:
            response = Response.from_json(line.decode("utf-8"))
        except ValueError as exc:  # JSONDecodeError and UnicodeDecodeError are ValueErrors
            # The daemon closed without answering, or sent something that is not a
            # JSON-RPC response. One typed error instead of three untyped ones.
            raise IpcCallError(
                RpcError(code=INTERNAL_ERROR, message=f"Daemon sent a malformed reply to {method!r}")
            ) from exc
        if response.error is not None:
            raise IpcCallError(response.error)
        return response.result

    # ------------------------------------------------------------------

    def _connect(self, timeout_s: float | None = None) -> socket.socket:
        problem = socket_dir_problem(self._socket_path)
        if problem is not None:
            raise IpcUntrustedError(self._socket_path, problem)
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(self._timeout_s if timeout_s is None else timeout_s)
        try:
            sock.connect(str(self._socket_path))
        except BaseException:
            sock.close()
            raise
        problem = peer_problem(sock)
        if problem is not None:
            sock.close()
            raise IpcUntrustedError(self._socket_path, problem)
        return sock

    @staticmethod
    def _recv_line(conn: socket.socket) -> bytes:
        buf = bytearray()
        while b"\n" not in buf:
            chunk = conn.recv(4096)
            if not chunk:
                break
            buf.extend(chunk)
        line, _, _ = bytes(buf).partition(b"\n")
        return line
