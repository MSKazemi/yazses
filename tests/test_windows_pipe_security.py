"""Who may use the Windows named pipe, whom the client will talk to, and for how long.

The first part fakes pywin32 and runs everywhere; the last tests use a real pipe and run
on Windows only.
"""

from __future__ import annotations

import logging
import sys
import threading
import time
import types
import uuid
from pathlib import Path

import pytest

from yazses.ipc.client import IpcUnreachableError
from yazses.platform.windows import ipc as win_ipc

_FIRST = 0x00080000
_REJECT_REMOTE = 0x00000008
#: SECURITY_SQOS_PRESENT | SECURITY_IDENTIFICATION
_IDENTIFY_ONLY = 0x00110000


def test_the_dacl_has_one_entry_and_it_is_the_owner():
    sddl = win_ipc._pipe_sddl("S-1-5-21-1-2-3-1001")
    assert sddl == "D:P(A;;GA;;;S-1-5-21-1-2-3-1001)"


class _FakeError(Exception):
    def __init__(self, winerror: int = 1) -> None:
        super().__init__(winerror)
        self.winerror = winerror


def _fake_pywin32(monkeypatch, *, available: int = 0) -> dict[str, list]:
    record: dict[str, list] = {"created": [], "closed": [], "read": []}
    pywintypes = types.ModuleType("pywintypes")
    pywintypes.error = _FakeError  # type: ignore[attr-defined]

    win32pipe = types.ModuleType("win32pipe")
    win32pipe.PIPE_ACCESS_DUPLEX = 3  # type: ignore[attr-defined]
    win32pipe.PIPE_TYPE_BYTE = 0  # type: ignore[attr-defined]
    win32pipe.PIPE_READMODE_BYTE = 0  # type: ignore[attr-defined]
    win32pipe.PIPE_WAIT = 0  # type: ignore[attr-defined]

    def _create(name, open_mode, pipe_mode, instances, out, inp, timeout, security):  # noqa: ANN001, ANN202
        record["created"].append((open_mode, pipe_mode, security))
        return f"handle-{len(record['created'])}"

    win32pipe.CreateNamedPipe = _create  # type: ignore[attr-defined]
    win32pipe.PeekNamedPipe = lambda handle, size: (b"", available, 0)  # type: ignore[attr-defined]
    win32pipe.DisconnectNamedPipe = lambda handle: None  # type: ignore[attr-defined]

    win32file = types.ModuleType("win32file")
    win32file.CloseHandle = lambda handle: record["closed"].append(handle)  # type: ignore[attr-defined]

    def _read(handle, size):  # noqa: ANN001, ANN202
        record["read"].append(handle)
        return 0, b""

    win32file.ReadFile = _read  # type: ignore[attr-defined]

    for module in (pywintypes, win32pipe, win32file):
        monkeypatch.setitem(sys.modules, module.__name__, module)
    return record


def _server_with_descriptor() -> win_ipc.NamedPipeIpcServer:
    server = win_ipc.NamedPipeIpcServer(Path("daemon.sock"))
    server._security = "descriptor"  # type: ignore[assignment]
    return server


def test_only_the_first_instance_claims_the_name_and_none_serve_remote_clients(monkeypatch):
    record = _fake_pywin32(monkeypatch)
    server = _server_with_descriptor()
    first = server._create_instance()
    server._create_instance()
    modes = record["created"]
    assert modes[0][0] & _FIRST
    assert not modes[1][0] & _FIRST
    assert all(m[1] & _REJECT_REMOTE for m in modes)
    assert all(m[2] == "descriptor" for m in modes)
    assert first == "handle-1"


def test_the_next_instance_exists_before_a_connection_is_handed_off(monkeypatch):
    record = _fake_pywin32(monkeypatch)
    server = _server_with_descriptor()
    connects: list = []

    def _connect(handle, overlapped):  # noqa: ANN001, ANN202
        connects.append(handle)
        if len(connects) == 2:
            server._stop.set()

    sys.modules["win32pipe"].ConnectNamedPipe = _connect  # type: ignore[attr-defined]
    instances_at_handoff: list[int] = []

    def _handle(handle):  # noqa: ANN001, ANN202
        instances_at_handoff.append(len(record["created"]))
        server._close_instance(sys.modules["win32file"], handle)

    monkeypatch.setattr(server, "_handle_connection", _handle)
    server._accept_loop()
    deadline = time.monotonic() + 5
    while server._open_instances and time.monotonic() < deadline:
        time.sleep(0.01)
    assert instances_at_handoff == [2]
    assert [bool(m[0] & _FIRST) for m in record["created"]] == [True, False]
    assert server._open_instances == 0
    assert sorted(record["closed"]) == ["handle-1", "handle-2"]


def test_a_client_that_sends_nothing_is_dropped(monkeypatch):
    record = _fake_pywin32(monkeypatch, available=0)
    server = _server_with_descriptor()
    monkeypatch.setattr(server, "_REQUEST_DEADLINE_S", 0.2)
    handle = server._create_instance()
    started = time.monotonic()
    server._handle_connection(handle)
    assert time.monotonic() - started < 5
    assert record["read"] == [], "ReadFile would have blocked on a silent client"
    assert record["closed"] == [handle]
    assert server._open_instances == 0


def test_a_reply_is_held_until_the_client_has_left(monkeypatch):
    _fake_pywin32(monkeypatch)
    peeks: list[int] = []

    def _peek(handle, size):  # noqa: ANN001, ANN202
        peeks.append(1)
        if len(peeks) > 3:
            raise _FakeError(109)  # ERROR_BROKEN_PIPE: the client closed its end
        return b"", 0, 0

    sys.modules["win32pipe"].PeekNamedPipe = _peek  # type: ignore[attr-defined]
    started = time.monotonic()
    win_ipc.NamedPipeIpcServer._wait_for_the_client_to_leave("handle")
    assert len(peeks) == 4
    assert time.monotonic() - started < win_ipc.NamedPipeIpcServer._REPLY_DEADLINE_S


def test_a_client_that_never_reads_cannot_keep_the_instance(monkeypatch):
    _fake_pywin32(monkeypatch)
    monkeypatch.setattr(win_ipc.NamedPipeIpcServer, "_REPLY_DEADLINE_S", 0.2)
    started = time.monotonic()
    win_ipc.NamedPipeIpcServer._wait_for_the_client_to_leave("handle")
    assert 0.2 <= time.monotonic() - started < 5


def test_the_security_descriptor_uses_the_token_owner(monkeypatch):
    asked: dict[str, object] = {}
    win32api = types.ModuleType("win32api")
    win32api.GetCurrentProcess = lambda: "process"  # type: ignore[attr-defined]
    win32security = types.ModuleType("win32security")
    win32security.TOKEN_QUERY = 8  # type: ignore[attr-defined]
    win32security.TokenOwner = 4  # type: ignore[attr-defined]
    win32security.SDDL_REVISION_1 = 1  # type: ignore[attr-defined]
    win32security.OpenProcessToken = lambda process, access: "token"  # type: ignore[attr-defined]

    def _info(token, info_class):  # noqa: ANN001, ANN202
        asked["class"] = info_class
        return "sid-object"

    win32security.GetTokenInformation = _info  # type: ignore[attr-defined]
    win32security.ConvertSidToStringSid = lambda sid: "S-1-5-32-544"  # type: ignore[attr-defined]

    def _convert(sddl, revision):  # noqa: ANN001, ANN202
        asked["sddl"] = sddl
        return "descriptor"

    win32security.ConvertStringSecurityDescriptorToSecurityDescriptor = _convert  # type: ignore[attr-defined]
    win32security.SECURITY_ATTRIBUTES = types.SimpleNamespace  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "win32api", win32api)
    monkeypatch.setitem(sys.modules, "win32security", win32security)

    attributes = win_ipc._pipe_security_attributes()

    assert attributes.SECURITY_DESCRIPTOR == "descriptor"
    assert asked["class"] == 4
    assert asked["sddl"] == win_ipc._pipe_sddl("S-1-5-32-544")


def test_a_failed_connect_replaces_the_instance_before_closing_it(monkeypatch):
    record = _fake_pywin32(monkeypatch)
    server = _server_with_descriptor()
    created_at_close: list[int] = []
    close = sys.modules["win32file"].CloseHandle

    def _close(handle):  # noqa: ANN001, ANN202
        created_at_close.append(len(record["created"]))
        close(handle)

    sys.modules["win32file"].CloseHandle = _close  # type: ignore[attr-defined]
    connects: list = []

    def _connect(handle, overlapped):  # noqa: ANN001, ANN202
        connects.append(handle)
        if len(connects) == 1:
            raise _FakeError(232)  # the client left before we asked
        server._stop.set()

    sys.modules["win32pipe"].ConnectNamedPipe = _connect  # type: ignore[attr-defined]
    server._accept_loop()
    assert created_at_close[0] == 2, "the name was free for a moment"
    assert [bool(m[0] & _FIRST) for m in record["created"]] == [True, False]
    assert server._open_instances == 0


def _count_probe(server, live: set, seen: list) -> None:  # noqa: ANN001
    """Record what any other thread could read right now, if it could read it at all.

    Called from inside a create or close. The count is read under ``_instances_lock``, so
    if the lock is free here another thread could read the count mid-change: that is
    recorded as ``(count, real handles)``. If it is held, as it should be, nothing is.
    """
    if server._instances_lock.acquire(blocking=False):
        try:
            seen.append((server._open_instances, len(live)))
        finally:
            server._instances_lock.release()


def test_the_count_never_disagrees_with_the_open_handles_where_others_can_read_it(monkeypatch):
    record = _fake_pywin32(monkeypatch)
    server = _server_with_descriptor()
    live: set = set()
    seen: list[tuple[int, int]] = []
    create = sys.modules["win32pipe"].CreateNamedPipe
    first_flags: list[tuple[bool, int]] = []

    def _create(name, open_mode, *rest):  # noqa: ANN001, ANN002, ANN202
        _count_probe(server, live, seen)
        first_flags.append((bool(open_mode & _FIRST), len(live)))
        handle = create(name, open_mode, *rest)
        live.add(handle)
        return handle

    def _close(handle):  # noqa: ANN001, ANN202
        live.discard(handle)  # the handle is gone from this line on
        _count_probe(server, live, seen)
        record["closed"].append(handle)

    sys.modules["win32pipe"].CreateNamedPipe = _create  # type: ignore[attr-defined]
    sys.modules["win32file"].CloseHandle = _close  # type: ignore[attr-defined]
    win32file = sys.modules["win32file"]

    first = server._create_instance()
    second = server._create_instance()
    server._close_instance(win32file, first)
    server._close_instance(win32file, second)  # the last one: the name is free now
    third = server._create_instance()
    server._close_instance(win32file, third)

    # Every probe ran in the middle of a create or close. With the lock held across them
    # (the fix) none could take it, so `seen` is empty: another thread could not have
    # read the count at those moments. Any entry is a moment where it could, and the
    # count then could disagree with the handles (the old code recorded (1, 0)).
    assert seen == [], seen
    # The name is claimed whenever, and only when, no instance of ours is open. This is
    # the check that guards the regression itself.
    assert all(claimed == (handles == 0) for claimed, handles in first_flags), first_flags
    assert server._open_instances == 0


def test_a_new_instance_waits_for_a_close_that_is_still_under_way(monkeypatch):
    """The interleaving that used to join another process's pipe.

    One thread has closed the last instance but not yet counted it. If the accept thread
    reads the count now it sees one instance, claims nothing, and the instance it opens
    joins whatever pipe took the name in the gap.
    """
    record = _fake_pywin32(monkeypatch)
    server = _server_with_descriptor()
    win32file = sys.modules["win32file"]
    last = server._create_instance()
    modes_before = len(record["created"])

    closed = threading.Event()
    go_on = threading.Event()
    reader_tried = threading.Event()
    reader_was_blocked: list[bool] = []
    real_lock = server._instances_lock

    class _SpyLock:
        def __enter__(self) -> None:
            if threading.current_thread().name == "accept-thread":
                # Try without waiting: failing proves the close still holds the lock.
                free = real_lock.acquire(blocking=False)
                reader_was_blocked.append(not free)
                reader_tried.set()
                if free:
                    return
            real_lock.acquire()

        def __exit__(self, *exc) -> None:  # noqa: ANN002
            real_lock.release()

    server._instances_lock = _SpyLock()  # type: ignore[assignment]

    def _close(handle):  # noqa: ANN001, ANN202
        record["closed"].append(handle)
        closed.set()  # gone; the count is not yet down
        assert go_on.wait(5)

    win32file.CloseHandle = _close  # type: ignore[attr-defined]
    opened: list[int] = []

    def _accept() -> None:
        server._create_instance()
        opened.append(record["created"][-1][0])

    closer = threading.Thread(target=server._close_instance, args=(win32file, last))
    accepter = threading.Thread(target=_accept, name="accept-thread")
    closer.start()
    assert closed.wait(5)
    accepter.start()
    assert reader_tried.wait(5)  # it went for the count, with the close unfinished
    go_on.set()
    closer.join(5)
    accepter.join(5)

    assert reader_was_blocked == [True], "the count could be read during the close"
    assert len(record["created"]) == modes_before + 1
    assert opened[0] & _FIRST, "an instance opened without claiming a free name"
    assert server._open_instances == 1


class _Interrupt(BaseException):
    pass


def test_a_close_that_raises_still_leaves_the_count_right_and_the_lock_free(monkeypatch):
    _fake_pywin32(monkeypatch)
    server = _server_with_descriptor()
    handles = [server._create_instance(), server._create_instance()]

    def _bad_close(handle):  # noqa: ANN001, ANN202
        raise _FakeError(6)  # ERROR_INVALID_HANDLE

    win32file = sys.modules["win32file"]
    win32file.CloseHandle = _bad_close  # type: ignore[attr-defined]
    server._close_instance(win32file, handles[0])  # an Exception is swallowed, as before
    assert server._open_instances == 1

    def _interrupted(handle):  # noqa: ANN001, ANN202
        raise _Interrupt

    win32file.CloseHandle = _interrupted  # type: ignore[attr-defined]
    with pytest.raises(_Interrupt):
        server._close_instance(win32file, handles[1])
    assert server._open_instances == 0
    assert server._instances_lock.acquire(blocking=False), "the lock was left held"
    server._instances_lock.release()


def test_a_create_that_fails_leaves_the_count_and_the_lock_alone(monkeypatch):
    _fake_pywin32(monkeypatch)
    server = _server_with_descriptor()

    def _full(*args):  # noqa: ANN002, ANN202
        raise _FakeError(231)

    sys.modules["win32pipe"].CreateNamedPipe = _full  # type: ignore[attr-defined]
    with pytest.raises(_FakeError):
        server._create_instance()
    assert server._open_instances == 0
    assert server._instances_lock.acquire(blocking=False)
    server._instances_lock.release()


def test_no_pipe_is_opened_when_its_permissions_cannot_be_set(monkeypatch, caplog):
    record = _fake_pywin32(monkeypatch)
    server = win_ipc.NamedPipeIpcServer(Path("daemon.sock"))

    def _broken():  # noqa: ANN202
        raise ImportError("no win32security")

    monkeypatch.setattr(win_ipc, "_pipe_security_attributes", _broken)
    monkeypatch.setattr(server._stop, "wait", lambda timeout=None: server._stop.set())
    caplog.set_level(logging.DEBUG, logger="yazses.platform.windows.ipc")
    server._accept_loop()
    assert record["created"] == []
    errors = [r.getMessage() for r in caplog.records if r.levelno == logging.ERROR]
    assert len(errors) == 1 and "not being opened" in errors[0]


def test_a_name_somebody_else_holds_is_reported_and_never_joined(monkeypatch, caplog):
    _fake_pywin32(monkeypatch)
    attempts: list[int] = []

    def _taken(name, open_mode, *rest):  # noqa: ANN001, ANN202
        attempts.append(open_mode)
        raise _FakeError(5)  # ERROR_ACCESS_DENIED

    sys.modules["win32pipe"].CreateNamedPipe = _taken  # type: ignore[attr-defined]
    server = _server_with_descriptor()

    def _wait(timeout=None):  # noqa: ANN001, ANN202
        if len(attempts) >= 3:
            server._stop.set()

    monkeypatch.setattr(server._stop, "wait", _wait)
    caplog.set_level(logging.DEBUG, logger="yazses.platform.windows.ipc")
    server._accept_loop()
    assert all(mode & _FIRST for mode in attempts)
    errors = [r.getMessage() for r in caplog.records if r.levelno == logging.ERROR]
    assert len(errors) == 1 and "already held" in errors[0]
    assert server._open_instances == 0


# --- the client ----------------------------------------------------------------------

_ME = "S-1-5-21-1-2-3-1001"
_MY_DEFAULT_OWNER = "S-1-5-21-1-2-3-513"


def _fake_client_pywin32(monkeypatch, owner: str | None) -> dict[str, list]:
    """A pipe owned by *owner*; ``None`` means its owner cannot be read."""
    record: dict[str, list] = {"flags": [], "written": [], "closed": []}
    pywintypes = types.ModuleType("pywintypes")
    pywintypes.error = _FakeError  # type: ignore[attr-defined]
    win32pipe = types.ModuleType("win32pipe")
    win32pipe.WaitNamedPipe = lambda name, timeout_ms: None  # type: ignore[attr-defined]
    win32file = types.ModuleType("win32file")
    win32file.GENERIC_READ = 0x80000000  # type: ignore[attr-defined]
    win32file.GENERIC_WRITE = 0x40000000  # type: ignore[attr-defined]
    win32file.OPEN_EXISTING = 3  # type: ignore[attr-defined]

    def _open_file(name, access, share, security, disposition, flags, template):  # noqa: ANN001, ANN202
        record["flags"].append(flags)
        return "handle"

    win32file.CreateFile = _open_file  # type: ignore[attr-defined]
    win32file.WriteFile = lambda handle, data: record["written"].append(data)  # type: ignore[attr-defined]
    win32file.ReadFile = lambda handle, size: (  # type: ignore[attr-defined]
        0,
        b'{"jsonrpc": "2.0", "id": 1, "result": "pong"}\n',
    )
    win32file.CloseHandle = lambda handle: record["closed"].append(handle)  # type: ignore[attr-defined]

    win32api = types.ModuleType("win32api")
    win32api.GetCurrentProcess = lambda: "process"  # type: ignore[attr-defined]
    win32security = types.ModuleType("win32security")
    win32security.TOKEN_QUERY = 8  # type: ignore[attr-defined]
    win32security.TokenUser = 1  # type: ignore[attr-defined]
    win32security.TokenOwner = 4  # type: ignore[attr-defined]
    win32security.OWNER_SECURITY_INFORMATION = 1  # type: ignore[attr-defined]
    win32security.OpenProcessToken = lambda process, access: "token"  # type: ignore[attr-defined]
    win32security.GetTokenInformation = lambda token, cls: (  # type: ignore[attr-defined]
        (_ME, 0) if cls == 1 else _MY_DEFAULT_OWNER
    )
    win32security.ConvertSidToStringSid = lambda sid: sid  # type: ignore[attr-defined]

    def _security_of(handle, wanted):  # noqa: ANN001, ANN202
        if owner is None:
            raise _FakeError(5)
        return types.SimpleNamespace(GetSecurityDescriptorOwner=lambda: owner)

    win32security.GetKernelObjectSecurity = _security_of  # type: ignore[attr-defined]

    for module in (pywintypes, win32pipe, win32file, win32api, win32security):
        monkeypatch.setitem(sys.modules, module.__name__, module)
    return record


@pytest.mark.parametrize(
    "owner",
    [_ME, _MY_DEFAULT_OWNER, "S-1-5-32-544"],
    ids=["this-user", "default-owner", "administrators"],
)
def test_the_client_talks_to_a_pipe_of_this_account(monkeypatch, owner):
    record = _fake_client_pywin32(monkeypatch, owner)
    client = win_ipc.NamedPipeIpcClient(Path("daemon.sock"), timeout_s=10.0)
    assert client.is_reachable()
    assert client.call("ping") == "pong"
    assert record["written"]


@pytest.mark.parametrize(
    "owner",
    ["S-1-5-21-1-2-3-1002", "S-1-5-19", None],
    ids=["another-user", "a-service-account", "unreadable"],
)
def test_the_client_sends_nothing_to_anyone_elses_pipe(monkeypatch, owner):
    record = _fake_client_pywin32(monkeypatch, owner)
    client = win_ipc.NamedPipeIpcClient(Path("daemon.sock"), timeout_s=10.0)
    assert not client.is_reachable()
    with pytest.raises(IpcUnreachableError):
        client.call("inject", text="synthetic words")
    assert record["written"] == []
    assert record["closed"] == ["handle", "handle"]


def test_every_client_open_allows_identification_only(monkeypatch):
    record = _fake_client_pywin32(monkeypatch, _ME)
    client = win_ipc.NamedPipeIpcClient(Path("daemon.sock"), timeout_s=10.0)
    client.is_reachable()
    client.call("ping")
    server = win_ipc.NamedPipeIpcServer(Path("daemon.sock"))
    server.shutdown()  # its wake-up connection is a client open too
    assert record["flags"] == [_IDENTIFY_ONLY] * 3


def _busy_then_open(monkeypatch, busy: int) -> list[int]:
    """The client fakes, with the first *busy* opens refused as "all instances busy"."""
    _fake_client_pywin32(monkeypatch, _ME)
    win32file = sys.modules["win32file"]
    opens: list[int] = []
    real_open = win32file.CreateFile

    def _open_file(*args):  # noqa: ANN002, ANN202
        opens.append(1)
        if len(opens) <= busy:
            raise _FakeError(231)
        return real_open(*args)

    win32file.CreateFile = _open_file  # type: ignore[attr-defined]
    return opens


def test_the_client_waits_again_when_another_client_got_the_instance(monkeypatch):
    opens = _busy_then_open(monkeypatch, busy=3)
    client = win_ipc.NamedPipeIpcClient(Path("daemon.sock"), timeout_s=10.0)
    assert client.call("ping") == "pong"
    assert len(opens) == 4


def test_is_reachable_waits_out_a_busy_pipe(monkeypatch):
    opens = _busy_then_open(monkeypatch, busy=3)
    assert win_ipc.NamedPipeIpcClient(Path("daemon.sock")).is_reachable()
    assert len(opens) == 4


def test_a_pipe_that_stays_busy_is_a_timeout_not_an_absent_daemon(monkeypatch):
    _busy_then_open(monkeypatch, busy=10**9)
    client = win_ipc.NamedPipeIpcClient(Path("daemon.sock"), timeout_s=0.2)
    started = time.monotonic()
    with pytest.raises(win_ipc.IpcTimeoutError):
        client.call("ping")
    assert 0.2 <= time.monotonic() - started < 5
    monkeypatch.setattr(win_ipc.NamedPipeIpcClient, "_REACHABLE_BUSY_S", 0.1)
    assert not client.is_reachable()


def test_a_full_server_tries_again_at_once_and_stays_quiet(monkeypatch, caplog):
    _fake_pywin32(monkeypatch)
    waits: list[float] = []

    def _full(*args):  # noqa: ANN002, ANN202
        raise _FakeError(231)

    sys.modules["win32pipe"].CreateNamedPipe = _full  # type: ignore[attr-defined]
    server = _server_with_descriptor()
    server._open_instances = server._MAX_INSTANCES  # every one taken, and all ours

    def _wait(timeout=None):  # noqa: ANN001, ANN202
        waits.append(timeout)
        if len(waits) >= 3:
            server._stop.set()

    monkeypatch.setattr(server._stop, "wait", _wait)
    caplog.set_level(logging.DEBUG, logger="yazses.platform.windows.ipc")
    server._accept_loop()
    assert waits == [server._BUSY_RETRY_S] * 3
    assert not [r for r in caplog.records if r.levelno >= logging.WARNING]


def test_a_busy_name_while_we_hold_no_instance_is_reported_and_backed_off(monkeypatch, caplog):
    _fake_pywin32(monkeypatch)
    attempts: list[int] = []
    waits: list[float] = []

    def _full(name, open_mode, *rest):  # noqa: ANN001, ANN002, ANN202
        attempts.append(open_mode)
        raise _FakeError(231)  # somebody else's pipe, with every instance in use

    sys.modules["win32pipe"].CreateNamedPipe = _full  # type: ignore[attr-defined]
    server = _server_with_descriptor()

    def _wait(timeout=None):  # noqa: ANN001, ANN202
        waits.append(timeout)
        if len(waits) >= 3:
            server._stop.set()

    monkeypatch.setattr(server._stop, "wait", _wait)
    caplog.set_level(logging.DEBUG, logger="yazses.platform.windows.ipc")
    server._accept_loop()
    assert waits == [0.5] * 3
    assert all(mode & _FIRST for mode in attempts)
    levels = [r.levelno for r in caplog.records]
    assert levels == [logging.WARNING, logging.DEBUG, logging.DEBUG]
    assert server._open_instances == 0


def test_connections_closing_during_a_busy_attempt_do_not_slow_the_retry(monkeypatch):
    _fake_pywin32(monkeypatch)
    waits: list[float] = []
    server = _server_with_descriptor()
    server._open_instances = server._MAX_INSTANCES

    def _full(*args):  # noqa: ANN002, ANN202
        server._open_instances = 0  # they all closed while this attempt ran
        raise _FakeError(231)

    sys.modules["win32pipe"].CreateNamedPipe = _full  # type: ignore[attr-defined]

    def _wait(timeout=None):  # noqa: ANN001, ANN202
        waits.append(timeout)
        if len(waits) >= 2:
            server._stop.set()

    monkeypatch.setattr(server._stop, "wait", _wait)
    server._accept_loop()
    # The instances were ours when the first attempt began; by the second, none were.
    assert waits == [server._BUSY_RETRY_S, 0.5]


def _fake_server_clock(monkeypatch) -> list[float]:
    """Replace the module's clock; a test moves it by changing the one element."""
    now = [100.0]
    monkeypatch.setattr(win_ipc, "time", types.SimpleNamespace(monotonic=lambda: now[0]))
    return now


def test_a_server_full_for_too_long_warns_once_and_says_when_it_is_over(monkeypatch, caplog):
    _fake_pywin32(monkeypatch)
    now = _fake_server_clock(monkeypatch)
    win32pipe = sys.modules["win32pipe"]
    server = _server_with_descriptor()
    server._open_instances = server._MAX_INSTANCES
    create = win32pipe.CreateNamedPipe

    def _full_for_a_while(*args):  # noqa: ANN002, ANN202
        if now[0] - 100.0 < 3 * server._BUSY_REPORT_S:
            raise _FakeError(231)
        return create(*args)

    win32pipe.CreateNamedPipe = _full_for_a_while  # type: ignore[attr-defined]
    win32pipe.ConnectNamedPipe = lambda handle, overlapped: server._stop.set()  # type: ignore[attr-defined]
    warned_after: list[float] = []

    def _wait(timeout=None):  # noqa: ANN001, ANN202
        if not warned_after and any(r.levelno == logging.WARNING for r in caplog.records):
            warned_after.append(now[0] - 100.0)
        now[0] += timeout

    monkeypatch.setattr(server._stop, "wait", _wait)
    caplog.set_level(logging.DEBUG, logger="yazses.platform.windows.ipc")
    server._accept_loop()
    assert len(warned_after) == 1
    assert server._BUSY_REPORT_S <= warned_after[0] < server._BUSY_REPORT_S + 0.1
    warnings = [r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING]
    assert len(warnings) == 1 and "CreateNamedPipe" in warnings[0]
    assert "is open" in caplog.records[-1].getMessage()


def test_a_busy_warning_does_not_mute_a_later_different_error(monkeypatch, caplog):
    _fake_pywin32(monkeypatch)
    now = _fake_server_clock(monkeypatch)
    server = _server_with_descriptor()
    server._open_instances = server._MAX_INSTANCES
    errors = [231, 231, 5, 5]  # full, still full, then another process has the name

    def _fail(*args):  # noqa: ANN002, ANN202
        code = errors.pop(0)
        if code == 5:
            server._open_instances = 0
        raise _FakeError(code)

    sys.modules["win32pipe"].CreateNamedPipe = _fail  # type: ignore[attr-defined]

    def _wait(timeout=None):  # noqa: ANN001, ANN202
        now[0] += server._BUSY_REPORT_S
        if not errors:
            server._stop.set()

    monkeypatch.setattr(server._stop, "wait", _wait)
    caplog.set_level(logging.DEBUG, logger="yazses.platform.windows.ipc")
    server._accept_loop()
    levels = [r.levelno for r in caplog.records]
    assert levels == [logging.WARNING, logging.ERROR, logging.DEBUG]
    assert "already held" in caplog.records[1].getMessage()


# --- a real pipe ---------------------------------------------------------------------

_windows_only = pytest.mark.skipif(sys.platform != "win32", reason="needs a real named pipe")


@pytest.fixture
def real_server():
    path = Path(f"test-{uuid.uuid4().hex}.sock")
    server = win_ipc.NamedPipeIpcServer(path)
    server._REQUEST_DEADLINE_S = 1.0  # type: ignore[misc]
    server.register("ping", lambda req: "pong")
    server.serve_in_thread()
    client = win_ipc.NamedPipeIpcClient(path, timeout_s=10.0)
    # Retry the call itself until the accept thread has created the pipe.
    deadline = time.monotonic() + 10
    while True:
        try:
            assert client.call("ping") == "pong"
            break
        except IpcUnreachableError:
            if time.monotonic() > deadline:
                server.shutdown()
                raise
            time.sleep(0.02)
    try:
        yield server, client, path
    finally:
        server.shutdown()


def _open(server):
    import win32file  # type: ignore[import-not-found]
    import win32pipe  # type: ignore[import-not-found]

    win32pipe.WaitNamedPipe(server._pipe_name, 10_000)
    return win32file.CreateFile(
        server._pipe_name,
        win32file.GENERIC_READ | win32file.GENERIC_WRITE,
        0,
        None,
        win32file.OPEN_EXISTING,
        0,
        None,
    )


@_windows_only
def test_real_pipe_serves_its_owner(real_server):
    _, client, _ = real_server
    for _ in range(12):  # one after another: each instance is released
        assert client.call("ping") == "pong"


@_windows_only
def test_real_pipe_grants_its_owner_and_nobody_else(real_server):
    import win32api  # type: ignore[import-not-found]
    import win32file  # type: ignore[import-not-found]
    import win32security  # type: ignore[import-not-found]

    server, _, _ = real_server
    handle = _open(server)
    try:
        dacl = win32security.GetKernelObjectSecurity(
            handle, win32security.DACL_SECURITY_INFORMATION
        ).GetSecurityDescriptorDacl()
        sids = [
            win32security.ConvertSidToStringSid(dacl.GetAce(i)[2])
            for i in range(dacl.GetAceCount())
        ]
    finally:
        win32file.CloseHandle(handle)
    token = win32security.OpenProcessToken(
        win32api.GetCurrentProcess(), win32security.TOKEN_QUERY
    )
    owner = win32security.GetTokenInformation(token, win32security.TokenOwner)
    assert sids == [win32security.ConvertSidToStringSid(owner)]


@_windows_only
def test_real_pipe_answers_many_clients_at_once(real_server):
    _, client, _ = real_server
    failures: list[str] = []

    def _work() -> None:
        for _ in range(50):
            try:
                assert client.call("ping") == "pong"
            except Exception as exc:  # noqa: BLE001 - counted below
                failures.append(repr(getattr(exc, "cause", None) or exc))

    threads = [threading.Thread(target=_work, daemon=True) for _ in range(12)]
    for thread in threads:
        thread.start()
    # One deadline for all of them, so a slow run has most of the 300 s per-test timeout
    # and a hung client still fails here by name.
    deadline = time.monotonic() + 240
    for thread in threads:
        thread.join(max(0.0, deadline - time.monotonic()))
    hung = [thread.name for thread in threads if thread.is_alive()]
    assert (hung, failures) == ([], [])


@_windows_only
def test_real_pipe_keeps_the_reply_for_a_client_that_reads_late(real_server):
    import win32file  # type: ignore[import-not-found]

    server, _, _ = real_server
    handle = _open(server)
    try:
        win32file.WriteFile(handle, b'{"jsonrpc": "2.0", "id": 1, "method": "ping"}\n')
        time.sleep(0.5)  # the server has answered long before this
        _, data = win32file.ReadFile(handle, 4096)
    finally:
        win32file.CloseHandle(handle)
    assert b"pong" in data


@_windows_only
def test_real_client_finds_and_trusts_its_own_daemon(real_server):
    _, client, _ = real_server
    assert client.is_reachable()
    assert client.call("ping") == "pong"


@_windows_only
def test_real_pipe_drops_a_silent_client_and_stays_usable(real_server):
    import pywintypes  # type: ignore[import-not-found]
    import win32file  # type: ignore[import-not-found]

    server, client, _ = real_server
    handle = _open(server)
    try:
        started = time.monotonic()
        try:
            _, data = win32file.ReadFile(handle, 1)  # returns only when the server hangs up
        except pywintypes.error:
            data = b""
        assert not data
        assert time.monotonic() - started < 8
    finally:
        win32file.CloseHandle(handle)
    assert client.call("ping") == "pong"


@_windows_only
def test_real_pipe_name_cannot_be_claimed_twice(real_server):
    import pywintypes  # type: ignore[import-not-found]

    _, _, path = real_server
    with pytest.raises(pywintypes.error):
        win_ipc.NamedPipeIpcServer(path)._create_instance()


@_windows_only
def test_real_server_does_not_join_a_pipe_already_holding_the_name():
    import win32file  # type: ignore[import-not-found]
    import win32pipe  # type: ignore[import-not-found]

    path = Path(f"test-{uuid.uuid4().hex}.sock")
    other = win32pipe.CreateNamedPipe(
        win_ipc._pipe_name_from_path(path), win32pipe.PIPE_ACCESS_DUPLEX,
        win32pipe.PIPE_TYPE_BYTE, 8, 4096, 4096, 0, None,
    )
    server = win_ipc.NamedPipeIpcServer(path)
    server.serve_in_thread()
    try:
        time.sleep(0.5)
        assert server._open_instances == 0, "the server added an instance to another pipe"
    finally:
        server._stop.set()
        win32file.CloseHandle(other)
        server.shutdown()


@_windows_only
def test_real_client_lets_the_server_identify_it_and_no_more():
    import pywintypes  # type: ignore[import-not-found]
    import win32api  # type: ignore[import-not-found]
    import win32file  # type: ignore[import-not-found]
    import win32pipe  # type: ignore[import-not-found]
    import win32security  # type: ignore[import-not-found]

    path = Path(f"test-{uuid.uuid4().hex}.sock")
    pipe = win32pipe.CreateNamedPipe(
        win_ipc._pipe_name_from_path(path), win32pipe.PIPE_ACCESS_DUPLEX,
        win32pipe.PIPE_TYPE_BYTE | win32pipe.PIPE_READMODE_BYTE | win32pipe.PIPE_WAIT,
        1, 4096, 4096, 0, None,
    )
    levels: list[int] = []

    def _serve() -> None:
        try:
            win32pipe.ConnectNamedPipe(pipe, None)
        except pywintypes.error:
            pass
        win32file.ReadFile(pipe, 4096)  # impersonation is possible only after a read
        win32security.ImpersonateNamedPipeClient(pipe)
        try:
            token = win32security.OpenThreadToken(
                win32api.GetCurrentThread(), win32security.TOKEN_QUERY, True
            )
            levels.append(
                win32security.GetTokenInformation(
                    token, win32security.TokenImpersonationLevel
                )
            )
        finally:
            win32security.RevertToSelf()
            win32file.WriteFile(pipe, b'{"jsonrpc": "2.0", "id": 1, "result": "pong"}\n')

    thread = threading.Thread(target=_serve, daemon=True)
    thread.start()
    try:
        assert win_ipc.NamedPipeIpcClient(path, timeout_s=10.0).call("ping") == "pong"
        thread.join(10)
    finally:
        win32file.CloseHandle(pipe)
    assert levels == [1]  # SecurityIdentification
