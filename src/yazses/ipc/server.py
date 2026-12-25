"""JSON-RPC server bound to a Unix-domain socket.

Each connection is short-lived: client connects, sends one request line,
reads one response line, disconnects. The server runs on a background thread
inside the daemon. macOS reuses this transport; Windows does not -- it has its
own `NamedPipeIpcServer`, which mirrors the request handling here rather than
subclassing it, so a change to either belongs in both. The parsing itself is
shared: both call `Request.from_json` and catch the same exceptions.
"""

from __future__ import annotations

import logging
import os
import socket
import threading
import time
from collections.abc import Callable
from pathlib import Path

from yazses.ipc.ownership import socket_dir_problem
from yazses.ipc.protocol import (
    HANDLER_FAILED,
    INTERNAL_ERROR,
    INVALID_REQUEST,
    METHOD_NOT_FOUND,
    PARSE_ERROR,
    Request,
    Response,
    RpcError,
)

log = logging.getLogger(__name__)

Handler = Callable[[Request], object]

_UNSERIALISABLE_MESSAGE = "Handler result could not be serialised"


class JsonRpcServer:
    """Threaded JSON-RPC server.

    Construct via :meth:`unix` for a Unix-domain socket. Register handlers
    with :meth:`register`, then call :meth:`serve_in_thread` to run.
    """

    _BACKLOG = 8
    _ACCEPT_TIMEOUT_S = 0.5
    #: Longest silence tolerated from a client, and longest time for its whole request
    #: line. Without the second, a client sending a byte at a time held a thread for ever.
    _RECV_TIMEOUT_S = 2.0
    _REQUEST_DEADLINE_S = 10.0
    #: Connections handled at once, one thread each. Far above what the tray, overlay and
    #: CLI open together; `ask_human` holds one for as long as a spoken answer takes.
    _MAX_CONNECTIONS = 64

    def __init__(self, socket_path: Path) -> None:
        self._socket_path = socket_path
        self._sock: socket.socket | None = None
        self._handlers: dict[str, Handler] = {}
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._slots = threading.BoundedSemaphore(self._MAX_CONNECTIONS)
        # Identity of the socket file this server bound, so `shutdown` unlinks only that
        # file -- never a successor's, bound at the same path after takeover.
        self._bound_id: tuple[int, int] | None = None

    @classmethod
    def unix(cls, socket_path: Path) -> JsonRpcServer:
        return cls(socket_path)

    def register(self, method: str, handler: Handler) -> None:
        self._handlers[method] = handler

    def serve_in_thread(self) -> None:
        # Judged before creating anything, so nothing is made through another user's
        # symlink, and again after, for a level someone else created in between.
        self._refuse_untrusted_dirs()
        self._make_private_dirs(self._socket_path.parent)
        self._refuse_untrusted_dirs()
        # Stale socket from a crashed daemon would block bind; remove it.
        if self._socket_path.exists():
            try:
                self._socket_path.unlink()
            except OSError as exc:
                log.warning("Could not remove stale socket %s: %s", self._socket_path, exc)
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        # Bind under a 0o177 umask so the socket file is born owner-only (0o600); the
        # chmod below is then only defence in depth, with no window at 0o755. umask is
        # process-wide, so hold it for the bind alone and always restore it.
        old_umask = os.umask(0o177) if os.name != "nt" else None
        try:
            sock.bind(str(self._socket_path))
        except BaseException:
            sock.close()
            raise
        finally:
            if old_umask is not None:
                os.umask(old_umask)
        try:
            os.chmod(self._socket_path, 0o600)
        except OSError:
            pass
        try:
            st = os.stat(self._socket_path)
            self._bound_id = (st.st_dev, st.st_ino)
        except OSError:
            self._bound_id = None
        sock.listen(self._BACKLOG)
        sock.settimeout(self._ACCEPT_TIMEOUT_S)
        self._sock = sock
        self._thread = threading.Thread(target=self._accept_loop, name="ipc-server", daemon=True)
        self._thread.start()
        log.info("IPC server listening on %s", self._socket_path)

    def _refuse_untrusted_dirs(self) -> None:
        problem = socket_dir_problem(self._socket_path, repair=True)
        if problem is None:
            return
        message = (
            f"Not opening the IPC socket {self._socket_path}: {problem}. "
            "Remove that directory, or set XDG_RUNTIME_DIR to one only you can use."
        )
        log.error(message)
        raise PermissionError(message)

    @staticmethod
    def _make_private_dirs(directory: Path) -> None:
        """Create *directory*, giving every level that is missing mode 0o700.

        ``mkdir(parents=True)`` leaves the levels above the last one to the umask. With
        no ``XDG_RUNTIME_DIR`` one of those is ``/tmp/runtime-<uid>``: under a loose
        umask other accounts could replace the socket in it, and ``platformdirs``
        then refused it, so no later command could find the daemon. A directory that
        already exists is left to :func:`~yazses.ipc.ownership.socket_dir_problem`.
        """
        missing: list[Path] = []
        while not directory.exists() and directory != directory.parent:
            missing.append(directory)
            directory = directory.parent
        for level in reversed(missing):
            level.mkdir(mode=0o700, exist_ok=True)

    def shutdown(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=2.0)
        if self._sock is not None:
            try:
                self._sock.close()
            except OSError:
                pass
            self._sock = None
        if not self._socket_is_ours():
            log.info("Leaving %s alone: another process has bound it since.", self._socket_path)
            return
        try:
            self._socket_path.unlink()
        except FileNotFoundError:
            pass
        except OSError as exc:
            log.warning("Could not remove socket %s: %s", self._socket_path, exc)

    def _socket_is_ours(self) -> bool:
        """False only when the path now holds a *different* file than the one we bound.

        If the identity could not be taken (no ``os.stat`` result at bind time, or the
        file is gone or unreadable now) the old behaviour stands: try to unlink.
        """
        if self._bound_id is None:
            return True
        try:
            st = os.stat(self._socket_path)
        except OSError:
            return True
        return (st.st_dev, st.st_ino) == self._bound_id

    # ------------------------------------------------------------------

    def _accept_loop(self) -> None:
        assert self._sock is not None
        while not self._stop.is_set():
            try:
                conn, _ = self._sock.accept()
            except socket.timeout:
                continue
            except OSError as exc:
                if self._stop.is_set() or self._sock.fileno() < 0:
                    break
                # E.g. the process briefly out of file descriptors. Leaving the loop
                # would take IPC away until the daemon is restarted.
                log.warning("IPC accept failed: %s; retrying", exc)
                self._stop.wait(self._ACCEPT_TIMEOUT_S)
                continue
            if not self._slots.acquire(blocking=False):
                log.warning("Too many IPC connections at once; refusing one")
                conn.close()
                continue
            try:
                threading.Thread(
                    target=self._serve_connection,
                    args=(conn,),
                    name="ipc-conn",
                    daemon=True,
                ).start()
            except RuntimeError as exc:  # "can't start new thread"
                log.warning("Could not serve an IPC connection: %s", exc)
                self._slots.release()
                conn.close()

    def _serve_connection(self, conn: socket.socket) -> None:
        try:
            self._handle_connection(conn)
        finally:
            self._slots.release()

    def _handle_connection(self, conn: socket.socket) -> None:
        try:
            deadline = time.monotonic() + self._REQUEST_DEADLINE_S
            buf = bytearray()
            while b"\n" not in buf:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    log.info("IPC client took too long to send its request")
                    return
                try:
                    conn.settimeout(min(self._RECV_TIMEOUT_S, remaining))
                    chunk = conn.recv(4096)
                except OSError as exc:
                    # A client that stalls before finishing its line (TimeoutError)
                    # or resets the connection. Uncaught, this escaped the thread and
                    # printed a traceback into the daemon log that reads like a crash.
                    log.info("IPC client gave up before sending a full request: %r", exc)
                    return
                if not chunk:
                    break
                buf.extend(chunk)
                if len(buf) > 1_000_000:
                    self._send_error(conn, None, INVALID_REQUEST, "Request too large")
                    return
            line, _, _ = bytes(buf).partition(b"\n")
            if not line:
                return
            # The reply gets the full timeout, not what was left of the read deadline.
            conn.settimeout(self._RECV_TIMEOUT_S)
            try:
                request = Request.from_json(line.decode("utf-8"))
            except (ValueError, UnicodeDecodeError) as exc:
                self._send_error(conn, None, PARSE_ERROR, f"Parse error: {exc}")
                return
            except RecursionError:
                # Absurdly deep nesting is valid-looking JSON that blows the
                # parser's stack; answer it like any other unparseable frame.
                self._send_error(conn, None, PARSE_ERROR, "Parse error: nesting too deep")
                return
            handler = self._handlers.get(request.method)
            if handler is None:
                self._send_error(
                    conn, request.id, METHOD_NOT_FOUND, f"Unknown method: {request.method!r}"
                )
                return
            try:
                result = handler(request)
            except Exception as exc:
                log.exception("Handler for %r raised", request.method)
                self._send_error(conn, request.id, HANDLER_FAILED, str(exc))
                return
            self._send(conn, Response(id=request.id, result=result))
        finally:
            try:
                conn.close()
            except OSError:
                pass

    @staticmethod
    def _send(conn: socket.socket, response: Response) -> None:
        try:
            try:
                payload = response.to_json().encode("utf-8")
            except (TypeError, ValueError, RecursionError):
                # A handler returned something JSON cannot carry (set, bytes, a
                # cycle). Answer with the existing handler-failed error instead of
                # closing the connection with no reply; the message is fixed so the
                # offending content is never echoed to the caller.
                log.exception("Handler result for request id %r is not serialisable", response.id)
                payload = (
                    Response(
                        id=response.id,
                        error=RpcError(code=HANDLER_FAILED, message=_UNSERIALISABLE_MESSAGE),
                    )
                    .to_json()
                    .encode("utf-8")
                )
            conn.sendall(payload + b"\n")
        except OSError as exc:
            log.warning("Failed to send response: %s", exc)

    def _send_error(
        self,
        conn: socket.socket,
        request_id: int | str | None,
        code: int,
        message: str,
    ) -> None:
        if code == 0:
            code = INTERNAL_ERROR
        self._send(conn, Response(id=request_id, error=RpcError(code=code, message=message)))
