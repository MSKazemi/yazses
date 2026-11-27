"""Who may use the Windows named pipe, and how long a silent client may keep it.

The first half fakes pywin32 and runs everywhere; the last tests use a real pipe and run
on Windows only.
"""

from __future__ import annotations

import sys
import time
import types
import uuid
from pathlib import Path

import pytest

from yazses.platform.windows import ipc as win_ipc

_FIRST = 0x00080000
_REJECT_REMOTE = 0x00000008


def test_the_dacl_names_no_one_but_system_administrators_and_the_owner():
    sddl = win_ipc._pipe_sddl("S-1-5-21-1-2-3-1001")
    assert sddl == "D:P(A;;GA;;;SY)(A;;GA;;;BA)(A;;GA;;;S-1-5-21-1-2-3-1001)"
    assert "WD" not in sddl and "AN" not in sddl  # Everyone, anonymous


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


def test_only_the_first_instance_claims_the_name_and_none_serve_remote_clients(monkeypatch):
    record = _fake_pywin32(monkeypatch)
    server = win_ipc.NamedPipeIpcServer(Path("daemon.sock"))
    server._security = "descriptor"  # type: ignore[assignment]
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
    server = win_ipc.NamedPipeIpcServer(Path("daemon.sock"))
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
    server = win_ipc.NamedPipeIpcServer(Path("daemon.sock"))
    monkeypatch.setattr(server, "_REQUEST_DEADLINE_S", 0.2)
    handle = server._create_instance()
    started = time.monotonic()
    server._handle_connection(handle)
    assert time.monotonic() - started < 5
    assert record["read"] == [], "ReadFile would have blocked on a silent client"
    assert record["closed"] == [handle]
    assert server._open_instances == 0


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
    deadline = time.monotonic() + 10
    while not client.is_reachable() and time.monotonic() < deadline:
        time.sleep(0.05)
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
    for _ in range(12):  # more than the instance limit: instances are recycled
        assert client.call("ping") == "pong"


@_windows_only
def test_real_pipe_grants_nothing_to_everyone_or_anonymous(real_server):
    import win32file  # type: ignore[import-not-found]
    import win32security  # type: ignore[import-not-found]

    server, _, _ = real_server
    assert server._security is not None, "fell back to the Windows default descriptor"
    handle = _open(server)
    try:
        descriptor = win32security.GetSecurityInfo(
            handle, win32security.SE_KERNEL_OBJECT, win32security.DACL_SECURITY_INFORMATION
        )
        dacl = descriptor.GetSecurityDescriptorDacl()
        sids = {
            win32security.ConvertSidToStringSid(dacl.GetAce(i)[-1])
            for i in range(dacl.GetAceCount())
        }
    finally:
        win32file.CloseHandle(handle)
    assert "S-1-1-0" not in sids and "S-1-5-7" not in sids
    assert {"S-1-5-18", "S-1-5-32-544"} <= sids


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
