"""Windows IPC — JSON-RPC over a per-user named pipe.

Reuses the protocol module (:mod:`yazses.ipc.protocol`) for framing; only
the transport differs from the POSIX Unix-socket implementation.

Pipe name is derived from the user's name to keep multi-user systems apart, but a name
is not a permission: any account can open or create any pipe name. So the server

* grants access to its own owner and nobody else (the Windows default also lets
  Everyone and anonymous logons read), and opens no pipe at all if it cannot;
* refuses clients from other machines (``PIPE_REJECT_REMOTE_CLIENTS``);
* refuses to start serving on a name somebody else already holds
  (``FILE_FLAG_FIRST_PIPE_INSTANCE``), and keeps an instance open so it stays ours;

and the client sends nothing to a pipe that this account does not own, and never lets
the other end act with its identity.

The :class:`Path` argument exists for API compatibility with the Unix server
factory; only the path's basename matters for naming.
"""

from __future__ import annotations

import getpass
import logging
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from yazses.ipc.client import IpcCallError
from yazses.ipc.client import IpcTimeoutError as _SharedIpcTimeoutError
from yazses.ipc.client import IpcUnreachableError as _SharedIpcUnreachableError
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
from yazses.platform.base import Paths

log = logging.getLogger(__name__)

# Win32 constants, spelled out because not every pywin32 build exports them.
_PIPE_REJECT_REMOTE_CLIENTS = 0x00000008
_FILE_FLAG_FIRST_PIPE_INSTANCE = 0x00080000
#: CreateFile flags: the server may identify this client but not impersonate it.
_SECURITY_SQOS_PRESENT = 0x00100000
_SECURITY_IDENTIFICATION = 0x00010000
_CLIENT_SQOS = _SECURITY_SQOS_PRESENT | _SECURITY_IDENTIFICATION
#: ConnectNamedPipe: the client got in between CreateNamedPipe and this call.
_ERROR_PIPE_CONNECTED = 535
#: CreateNamedPipe with FILE_FLAG_FIRST_PIPE_INSTANCE: the name is already in use.
_ERROR_ACCESS_DENIED = 5
#: Every instance is taken: CreateNamedPipe at the limit, or CreateFile after another
#: client got the listening instance first.
_ERROR_PIPE_BUSY = 231
#: The group that owns what an elevated process creates.
_ADMINISTRATORS_SID = "S-1-5-32-544"

#: Pipe names already reported as another account's, so a polling tray says it once.
_reported_foreign: set[str] = set()


def _pipe_sddl(owner_sid: str) -> str:
    """The pipe's DACL: full access for *owner_sid* and no entry for anyone else."""
    return f"D:P(A;;GA;;;{owner_sid})"


def _pipe_security_attributes():  # noqa: ANN202 - a pywin32 SECURITY_ATTRIBUTES
    """Security attributes for the server's pipe. Raises if they cannot be built."""
    import win32api  # type: ignore[import-not-found,import-untyped]
    import win32security  # type: ignore[import-not-found,import-untyped]

    token = win32security.OpenProcessToken(
        win32api.GetCurrentProcess(), win32security.TOKEN_QUERY
    )
    # TokenOwner, not TokenUser: it is the user for an ordinary process, and may be
    # Administrators for an elevated one. Naming the user there would let their
    # unelevated programs drive an elevated daemon.
    owner = win32security.GetTokenInformation(token, win32security.TokenOwner)
    descriptor = win32security.ConvertStringSecurityDescriptorToSecurityDescriptor(
        _pipe_sddl(win32security.ConvertSidToStringSid(owner)),
        win32security.SDDL_REVISION_1,
    )
    attributes = win32security.SECURITY_ATTRIBUTES()
    attributes.SECURITY_DESCRIPTOR = descriptor
    return attributes


def _server_is_trusted(handle) -> bool:  # noqa: ANN001 - a pywin32 handle
    """Whether the pipe open as *handle* belongs to this account. Never raises.

    Anyone can create a pipe under our name before the daemon does. Windows makes the
    creator's account its owner, and naming somebody else as owner needs a privilege
    ordinary accounts lack, so the owner says whose pipe it is. Accepted: this user,
    whoever owns what this process creates, and Administrators (an elevated daemon).
    The handle needs read access. Not knowing counts as no.
    """
    try:
        import win32api  # type: ignore[import-not-found,import-untyped]
        import win32security  # type: ignore[import-not-found,import-untyped]

        as_text = win32security.ConvertSidToStringSid
        descriptor = win32security.GetKernelObjectSecurity(
            handle, win32security.OWNER_SECURITY_INFORMATION
        )
        owner = as_text(descriptor.GetSecurityDescriptorOwner())
        token = win32security.OpenProcessToken(
            win32api.GetCurrentProcess(), win32security.TOKEN_QUERY
        )
        user = win32security.GetTokenInformation(token, win32security.TokenUser)[0]
        default_owner = win32security.GetTokenInformation(token, win32security.TokenOwner)
        return owner in {as_text(user), as_text(default_owner), _ADMINISTRATORS_SID}
    except Exception:  # noqa: BLE001 - an unreadable owner is not a trusted one
        log.debug("Could not read who owns the IPC pipe", exc_info=True)
        return False


def _report_foreign_pipe(pipe_name: str) -> None:
    level = logging.DEBUG if pipe_name in _reported_foreign else logging.WARNING
    _reported_foreign.add(pipe_name)
    log.log(
        level,
        "The pipe %s could not be confirmed as this account's, so nothing was sent to "
        "it. Another program or account may be holding the name.",
        pipe_name,
    )


def _pipe_name_from_path(path: Path) -> str:
    """Build a Windows pipe name from a stable path argument.

    Pipes share a flat namespace; we tag with the username so concurrent
    sessions for different users don't collide. The path's stem provides a
    further suffix in case multiple YazSes instances ever co-exist.
    """
    user = getpass.getuser() or "default"
    stem = path.stem or "daemon"
    return rf"\\.\pipe\yazses-{user}-{stem}"


def window_endpoint_name(paths: Paths, tag: str) -> str:
    """`Platform.local_endpoint` here: a bare pipe name, which Qt puts under ``\\\\.\\pipe\\``.

    Pipes are not files in the state directory, so *paths* is unused; *tag* already
    differs per user.
    """
    return f"yazses-ui-{tag}"


def _close_quietly(win32file, handle) -> None:  # noqa: ANN001
    """Close a pipe handle, swallowing errors. Used on cleanup paths."""
    try:
        win32file.CloseHandle(handle)
    except Exception:  # pragma: no cover - best effort cleanup
        log.debug("CloseHandle failed", exc_info=True)


class NamedPipeIpcServer:
    """JSON-RPC server bound to a Windows named pipe."""

    _PIPE_BUFFER = 65536
    #: As many connections at once as the Unix server allows.
    _MAX_INSTANCES = 64
    _ACCEPT_TIMEOUT_MS = 500
    #: How soon to try again when every instance is taken: one frees in milliseconds,
    #: and until a new one is listening no client can connect.
    _BUSY_RETRY_S = 0.005
    #: How long every instance may stay taken before that is worth a warning.
    _BUSY_REPORT_S = 2.0
    #: How long a connected client may take to send its request line. There are only
    #: ``_MAX_INSTANCES`` instances, so silent clients must not be able to keep them.
    _REQUEST_DEADLINE_S = 10.0
    #: How long a reply is held for a client that has not hung up yet.
    _REPLY_DEADLINE_S = 5.0
    _POLL_S = 0.005

    def __init__(self, socket_path: Path) -> None:
        self._pipe_name = _pipe_name_from_path(socket_path)
        self._handlers: dict[str, Callable[[Request], object]] = {}
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        #: Built before the first instance; there is never an instance without it.
        self._security = None
        #: Pipe instances of ours currently open: while above zero the name is ours.
        self._open_instances = 0
        self._instances_lock = threading.Lock()

    def register(self, method: str, handler: Callable[[Request], object]) -> None:
        self._handlers[method] = handler

    def serve_in_thread(self) -> None:
        self._thread = threading.Thread(target=self._accept_loop, name="ipc-server", daemon=True)
        self._thread.start()
        log.info("IPC server listening on %s", self._pipe_name)

    def shutdown(self) -> None:
        self._stop.set()
        # Open and close a client to unblock ConnectNamedPipe.
        try:
            import win32file  # type: ignore[import-not-found]

            handle = win32file.CreateFile(
                self._pipe_name, 0, 0, None, win32file.OPEN_EXISTING, _CLIENT_SQOS, None
            )
            win32file.CloseHandle(handle)
        except Exception:
            pass
        if self._thread is not None:
            self._thread.join(timeout=2.0)

    # ------------------------------------------------------------------

    def _create_instance(self):  # noqa: ANN202 - a pywin32 handle
        import win32pipe  # type: ignore[import-not-found]

        if self._security is None:
            # Raises rather than fall back to the default permissions.
            self._security = _pipe_security_attributes()
        # The count and the pipe change together under one lock, so nobody ever sees the
        # count disagree with the handles we hold. Read apart from the create, a count
        # that was stale by one could pass for "we hold the name" after the last instance
        # had gone, and the next instance would skip FILE_FLAG_FIRST_PIPE_INSTANCE and
        # join a pipe that another process had created in between.
        with self._instances_lock:
            open_mode = win32pipe.PIPE_ACCESS_DUPLEX
            if self._open_instances == 0:
                # Fails if the name already exists, rather than adding an instance to a
                # pipe that another process created and controls.
                open_mode |= _FILE_FLAG_FIRST_PIPE_INSTANCE
            handle = win32pipe.CreateNamedPipe(
                self._pipe_name,
                open_mode,
                win32pipe.PIPE_TYPE_BYTE
                | win32pipe.PIPE_READMODE_BYTE
                | win32pipe.PIPE_WAIT
                | _PIPE_REJECT_REMOTE_CLIENTS,
                self._MAX_INSTANCES,
                self._PIPE_BUFFER,
                self._PIPE_BUFFER,
                0,
                self._security,
            )
            self._open_instances += 1
        return handle

    def _instances_held(self) -> int:
        """How many instances of ours are open, never mid-way through a close or create."""
        with self._instances_lock:
            return self._open_instances

    def _close_instance(self, win32file, handle) -> None:  # noqa: ANN001
        # Closed and counted under one lock (see _create_instance). Whatever CloseHandle
        # does, the instance is no longer ours to count, so the count drops regardless.
        with self._instances_lock:
            try:
                _close_quietly(win32file, handle)
            finally:
                self._open_instances -= 1

    def _accept_loop(self) -> None:
        import pywintypes  # type: ignore[import-not-found]
        import win32file  # type: ignore[import-not-found]
        import win32pipe  # type: ignore[import-not-found]

        pending = None  # the next instance, created before the last one is handed off
        failing = False
        busy_since: float | None = None
        busy_reported = False  # apart from `failing`, so it cannot mute another error
        while not self._stop.is_set():
            if pending is None:
                # Read before the attempt: connections may close while it runs.
                held = self._instances_held()
                try:
                    pending = self._create_instance()
                except Exception as exc:  # noqa: BLE001 - returning would kill IPC for good
                    if self._stop.is_set():
                        break
                    # Busy is routine only while we hold instances. Holding none, the
                    # ones in use keep the name from us, perhaps another program's.
                    if held and getattr(exc, "winerror", None) == _ERROR_PIPE_BUSY:
                        now = time.monotonic()
                        busy_since = now if busy_since is None else busy_since
                        if now - busy_since >= self._BUSY_REPORT_S and not busy_reported:
                            self._report_create_failure(exc, repeated=False)
                            busy_reported = True
                        self._stop.wait(self._BUSY_RETRY_S)
                        continue
                    # The name is taken, or there is no security descriptor.
                    # Backing off beats spinning the CPU.
                    self._report_create_failure(exc, repeated=failing)
                    failing = True
                    self._stop.wait(0.5)
                    continue
                busy_since = None
                if failing or busy_reported:
                    log.info("IPC pipe %s is open", self._pipe_name)
                    failing = busy_reported = False
            handle, pending = pending, None

            try:
                win32pipe.ConnectNamedPipe(handle, None)
            except pywintypes.error as exc:
                if getattr(exc, "winerror", None) != _ERROR_PIPE_CONNECTED:
                    # The handle must be closed on this path. Leaking it consumed
                    # one of _MAX_INSTANCES permanently, so that many failed
                    # accepts — a client that connects and vanishes is enough —
                    # left CreateNamedPipe failing forever and the daemon
                    # unreachable until restarted.
                    try:
                        # Before closing, so that the name is never free in between.
                        pending = self._create_instance()
                    except pywintypes.error:
                        pending = None
                    self._close_instance(win32file, handle)
                    continue
            if self._stop.is_set():
                self._close_instance(win32file, handle)
                break

            try:
                pending = self._create_instance()
            except pywintypes.error:
                pending = None  # all in use; retried at the top of the loop

            try:
                threading.Thread(
                    target=self._handle_connection,
                    args=(handle,),
                    name="ipc-conn",
                    daemon=True,
                ).start()
            except RuntimeError as exc:  # "can't start new thread"
                log.warning("Could not serve an IPC connection: %s", exc)
                self._close_instance(win32file, handle)

        if pending is not None:
            self._close_instance(win32file, pending)

    def _report_create_failure(self, exc: Exception, *, repeated: bool) -> None:
        """Say why there is no pipe: loudly the first time, then only at DEBUG."""
        if self._security is None:
            level = logging.ERROR
            message = (
                "Cannot restrict the IPC pipe %s to this account (%s), so it is not "
                "being opened: `yazses` commands and the tray cannot reach this daemon. "
                "Reinstall YazSes."
            )
        elif self._instances_held() == 0 and getattr(exc, "winerror", None) == _ERROR_ACCESS_DENIED:
            level = logging.ERROR
            message = (
                "IPC pipe %s is already held by another process (%s): a YazSes daemon "
                "that is still stopping, or another program using the name. Not sharing "
                "it; retrying."
            )
        else:
            level = logging.WARNING
            message = "CreateNamedPipe for %s failed: %s; retrying"
        log.log(logging.DEBUG if repeated else level, message, self._pipe_name, exc)

    def _handle_connection(self, handle) -> None:  # noqa: ANN001
        import pywintypes  # type: ignore[import-not-found]
        import win32file  # type: ignore[import-not-found]
        import win32pipe  # type: ignore[import-not-found]

        try:
            buf = bytearray()
            deadline = time.monotonic() + self._REQUEST_DEADLINE_S
            while b"\n" not in buf:
                # A blocking ReadFile cannot be timed out, so wait for bytes first.
                _, available, _ = win32pipe.PeekNamedPipe(handle, 0)
                if time.monotonic() >= deadline:
                    log.info("IPC client took too long to send its request")
                    return
                if not available:
                    time.sleep(self._POLL_S)
                    continue
                hr, chunk = win32file.ReadFile(handle, 4096)
                if not chunk:
                    return
                buf.extend(chunk)
                if len(buf) > 1_000_000:
                    self._send_error(handle, None, INVALID_REQUEST, "Request too large")
                    return
            line, _, _ = bytes(buf).partition(b"\n")
            try:
                request = Request.from_json(line.decode("utf-8"))
            except (ValueError, UnicodeDecodeError) as exc:
                self._send_error(handle, None, PARSE_ERROR, f"Parse error: {exc}")
                return
            except RecursionError:
                self._send_error(handle, None, PARSE_ERROR, "Parse error: nesting too deep")
                return
            handler = self._handlers.get(request.method)
            if handler is None:
                self._send_error(handle, request.id, METHOD_NOT_FOUND, f"Unknown method: {request.method!r}")
                return
            try:
                result = handler(request)
            except Exception as exc:
                log.exception("Handler for %r raised", request.method)
                self._send_error(handle, request.id, HANDLER_FAILED, str(exc))
                return
            self._send(handle, Response(id=request.id, result=result))
        except pywintypes.error as exc:
            log.warning("Pipe IO failed: %s", exc)
        finally:
            try:
                win32pipe.DisconnectNamedPipe(handle)
            except Exception:
                pass
            self._close_instance(win32file, handle)

    @staticmethod
    def _send(handle, response: Response) -> None:  # noqa: ANN001
        try:
            import win32file  # type: ignore[import-not-found]

            try:
                payload = response.to_json().encode("utf-8")
            except (TypeError, ValueError, RecursionError):
                # Mirror of JsonRpcServer._send: an unserialisable handler result
                # becomes the existing HANDLER_FAILED reply with a fixed message.
                log.exception("Handler result for request id %r is not serialisable", response.id)
                payload = (
                    Response(
                        id=response.id,
                        error=RpcError(
                            code=HANDLER_FAILED, message="Handler result could not be serialised"
                        ),
                    )
                    .to_json()
                    .encode("utf-8")
                )
            win32file.WriteFile(handle, payload + b"\n")
            NamedPipeIpcServer._wait_for_the_client_to_leave(handle)
        except Exception:
            log.warning("Failed to write response", exc_info=True)

    @classmethod
    def _wait_for_the_client_to_leave(cls, handle) -> None:  # noqa: ANN001
        """Keep the pipe open until the client has read the reply and hung up.

        Disconnecting discards whatever the client has not read yet. ``FlushFileBuffers``
        would wait for it with no limit, so one client that never reads could keep an
        instance for good. Peeking fails once the client has closed its end; after
        ``_REPLY_DEADLINE_S`` the server hangs up regardless.
        """
        import pywintypes  # type: ignore[import-not-found]
        import win32pipe  # type: ignore[import-not-found]

        deadline = time.monotonic() + cls._REPLY_DEADLINE_S
        while time.monotonic() < deadline:
            try:
                win32pipe.PeekNamedPipe(handle, 0)
            except pywintypes.error:
                return
            time.sleep(cls._POLL_S)

    def _send_error(self, handle, request_id, code: int, message: str) -> None:  # noqa: ANN001
        self._send(handle, Response(id=request_id, error=RpcError(code=code, message=message)))


#: WaitNamedPipe's "timed out" (ERROR_SEM_TIMEOUT).
_ERROR_SEM_TIMEOUT = 121


class IpcUnreachableError(_SharedIpcUnreachableError):
    """The daemon's named pipe isn't answering.

    This subclasses :class:`yazses.ipc.client.IpcUnreachableError` rather than a
    second, identically-named class declared here, and that inheritance line is
    load-bearing. Every caller in the codebase — all fourteen ``except
    IpcUnreachableError:`` sites in ``cli.py``, plus ``tray/app.py``,
    ``mcp/server.py`` and ``platform/windows/lifecycle.py`` — imports the name
    from ``yazses.ipc.client``. While this module declared its own, those
    handlers could not catch what this transport raised: ``yazses start``
    reported ``IpcUnreachableError`` as an uncaught traceback while politely
    polling a daemon that was coming up fine, and ``status``, ``stop``,
    ``doctor`` and ``logs`` degraded gracefully on Linux and macOS and
    tracebacked on Windows. Reported as #330.

    ``pipe_name`` is kept alongside the inherited ``socket_path`` because the
    Windows transport's identifier is a pipe name, not a filesystem path, and
    an error message that says "socket" on Windows is the sort of small lie
    that costs somebody an afternoon.
    """

    def __init__(self, pipe_name: str, cause: Exception | None = None) -> None:
        super().__init__(pipe_name, cause=cause)
        self.pipe_name = pipe_name


class IpcTimeoutError(IpcUnreachableError, _SharedIpcTimeoutError):
    """The pipe was there but no answer came within the wait (see the shared class)."""


class NamedPipeIpcClient:
    """JSON-RPC client over a Windows named pipe."""

    #: How long ``is_reachable`` waits for a busy pipe, and the pause between tries.
    _REACHABLE_BUSY_S = 0.5
    _BUSY_RETRY_S = 0.005

    def __init__(self, socket_path: Path, timeout_s: float = 2.0) -> None:
        self._pipe_name = _pipe_name_from_path(socket_path)
        self._timeout_s = timeout_s

    def is_reachable(self) -> bool:
        """Whether a pipe of this account's is there. Sends nothing."""
        try:
            import win32file  # type: ignore[import-not-found]
        except Exception:
            return False
        deadline = time.monotonic() + self._REACHABLE_BUSY_S
        while True:
            try:
                handle = win32file.CreateFile(
                    self._pipe_name,
                    win32file.GENERIC_READ,  # enough to read who owns it
                    0,
                    None,
                    win32file.OPEN_EXISTING,
                    _CLIENT_SQOS,
                    None,
                )
                break
            except Exception as exc:  # noqa: BLE001 - any failure but "busy" is "not there"
                if getattr(exc, "winerror", None) != _ERROR_PIPE_BUSY:
                    return False
                if time.monotonic() >= deadline:
                    return False
                time.sleep(self._BUSY_RETRY_S)
        try:
            if _server_is_trusted(handle):
                return True
            _report_foreign_pipe(self._pipe_name)
            return False
        finally:
            _close_quietly(win32file, handle)

    def call(self, method: str, *, wait_s: float | None = None, **params: Any) -> Any:
        """Send one request and read one response, bounded by ``timeout_s``.

        ``wait_s`` overrides that bound for this call only (the same keyword as the
        Unix client; ``timeout_s`` stays free as a daemon-side parameter).

        The timeout is not decoration: the Unix client applies it with
        ``sock.settimeout`` (``ipc/client.py``), but this one merely *stored*
        it, so a blocking-mode named pipe left ``yazses status``/``stop``
        waiting forever on a daemon that was alive but wedged — the one
        situation where the user most needs the CLI to answer.

        A byte-mode pipe has no per-operation timeout, so the exchange runs on
        a worker thread and the handle is closed on expiry, which unblocks the
        pending ``ReadFile``.
        """
        import pywintypes  # type: ignore[import-not-found]
        import win32file  # type: ignore[import-not-found]
        import win32pipe  # type: ignore[import-not-found]

        request = Request(method=method, params=params, id=1)
        timeout_s = self._timeout_s if wait_s is None else wait_s
        # Bound the connect, too. WaitNamedPipe only says an instance was free: another
        # client can take it before CreateFile does, so "busy" there means wait again.
        deadline = time.monotonic() + timeout_s
        left_s = timeout_s
        while True:
            try:
                win32pipe.WaitNamedPipe(self._pipe_name, max(1, int(left_s * 1000)))
            except pywintypes.error as exc:
                if getattr(exc, "winerror", None) == _ERROR_SEM_TIMEOUT:
                    # Every instance busy for the whole wait: the daemon is there.
                    timeout_err = IpcTimeoutError(self._pipe_name, cause=exc)
                    timeout_err.timeout_s = timeout_s
                    raise timeout_err from exc
                raise IpcUnreachableError(self._pipe_name, cause=exc) from exc
            try:
                handle = win32file.CreateFile(
                    self._pipe_name,
                    win32file.GENERIC_READ | win32file.GENERIC_WRITE,
                    0,
                    None,
                    win32file.OPEN_EXISTING,
                    _CLIENT_SQOS,
                    None,
                )
                break
            except pywintypes.error as exc:
                if getattr(exc, "winerror", None) != _ERROR_PIPE_BUSY:
                    raise IpcUnreachableError(self._pipe_name, cause=exc) from exc
                if time.monotonic() >= deadline:
                    timeout_err = IpcTimeoutError(self._pipe_name, cause=exc)
                    timeout_err.timeout_s = timeout_s
                    raise timeout_err from exc
                time.sleep(self._BUSY_RETRY_S)
                left_s = deadline - time.monotonic()

        # Before the first byte: what is sent can hold the user's words.
        if not _server_is_trusted(handle):
            _close_quietly(win32file, handle)
            _report_foreign_pipe(self._pipe_name)
            raise IpcUnreachableError(
                self._pipe_name,
                cause=PermissionError("the pipe is not this account's; nothing was sent"),
            )

        outcome: dict[str, Any] = {}

        def _exchange() -> None:
            try:
                win32file.WriteFile(handle, request.to_json().encode("utf-8") + b"\n")
                buf = bytearray()
                while b"\n" not in buf:
                    _, chunk = win32file.ReadFile(handle, 4096)
                    if not chunk:
                        break
                    buf.extend(chunk)
                outcome["buf"] = bytes(buf)
            except BaseException as exc:  # noqa: BLE001 - relayed to the caller
                outcome["exc"] = exc

        worker = threading.Thread(target=_exchange, name="ipc-call", daemon=True)
        worker.start()
        worker.join(timeout_s)
        timed_out = worker.is_alive()
        _close_quietly(win32file, handle)
        if timed_out:
            timeout_err = IpcTimeoutError(
                self._pipe_name,
                cause=TimeoutError(f"no response within {timeout_s}s"),
            )
            timeout_err.timeout_s = timeout_s
            raise timeout_err
        if "exc" in outcome:
            raise IpcUnreachableError(self._pipe_name, cause=outcome["exc"])

        line, _, _ = bytes(outcome.get("buf", b"")).partition(b"\n")
        try:
            response = Response.from_json(line.decode("utf-8"))
        except ValueError as exc:  # JSONDecodeError and UnicodeDecodeError are ValueErrors
            # Mirror of the Unix client (ipc/client.py): a daemon that closed
            # without answering, or answered with something that is not a
            # JSON-RPC response, is one typed IpcCallError (-32603) that every
            # caller already catches, not a bare ValueError that tracebacks.
            raise IpcCallError(
                RpcError(code=INTERNAL_ERROR, message=f"Daemon sent a malformed reply to {method!r}")
            ) from exc
        if response.error is not None:
            raise IpcCallError(response.error)
        return response.result
