"""A RemoteDesktop session the desktop closes is noticed, dropped and not re-opened."""

from __future__ import annotations

from collections import deque
from types import SimpleNamespace
from typing import Any

import pytest

from yazses.inject import portal
from yazses.platform.linux.injector import LinuxInjector
from yazses.pointer.base import PointerBackendError

# The signal match rule is built with jeepney, which is only a Linux/BSD dependency.
pytest.importorskip("jeepney", reason="the D-Bus client is a Linux/BSD dependency")


class _Connection:
    """Delivers `Session.Closed` once `close_after` events have been sent."""

    def __init__(self, session: _Session) -> None:
        self.session = session
        self.queue: deque = deque()

    def filter(self, rule: Any, *, queue: deque) -> SimpleNamespace:
        self.queue = queue
        return SimpleNamespace(queue=queue)

    def recv_messages(self, *, timeout: float | None = None) -> None:
        after = self.session.close_after
        if after is None or len(self.session.sent) < after:
            raise TimeoutError
        self.queue.append(object())

    def send_and_get_reply(self, message: Any, *, timeout: float | None = None) -> Any:
        raise OSError("no bus: AddMatch is allowed to fail")

    def close(self) -> None:
        pass


class _Session(portal._PortalSession):
    def __init__(self) -> None:
        super().__init__()
        self.sent: list[str] = []
        self.close_after: int | None = None
        self.negotiations = 0
        self.announced = 0

    def _open_connection(self) -> Any:
        self.negotiations += 1
        return _Connection(self)

    def _call_with_response(
        self, member: str, signature: str, body: tuple, timeout: float
    ) -> dict:
        if member == "CreateSession":
            return {"session_handle": ("o", "/org/freedesktop/portal/desktop/session/1")}
        if member == "Start":
            return {"devices": ("u", 3), "restore_token": ("s", "token")}
        return {}

    def _send_notify(self, member: str, signature: str, body: tuple) -> None:
        self.sent.append(member)

    def _announce_closed(self) -> None:
        self.announced += 1


@pytest.fixture(autouse=True)
def sandbox(tmp_path, monkeypatch):
    monkeypatch.setenv("YAZSES_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("YAZSES_PORTAL_KEY_DELAY", "0")


class _Fallback:
    def __init__(self) -> None:
        self.texts: list[str] = []

    def inject(self, text: str) -> None:
        self.texts.append(text)


def _linux(session: _Session) -> tuple[LinuxInjector, _Fallback]:
    injector = LinuxInjector.__new__(LinuxInjector)
    fallback = _Fallback()
    injector._primary = portal.PortalInjector(session)
    injector._fallback = fallback  # type: ignore[assignment]
    return injector, fallback


def test_closed_between_bursts_falls_back_and_never_reopens() -> None:
    session = _Session()
    injector, fallback = _linux(session)
    injector.inject("a")
    session.close_after = len(session.sent)

    injector.inject("bc")
    injector.inject("d")

    assert fallback.texts == ["bc", "d"]
    assert len(session.sent) == 2  # only the press and release of "a"
    assert session.negotiations == 1
    assert session.announced == 1
    assert not session.started


def test_closed_part_way_is_not_replayed() -> None:
    session = _Session()
    injector, fallback = _linux(session)
    session.close_after = 2

    with pytest.raises(portal.PortalSessionInterrupted):
        injector.inject("abc")

    assert fallback.texts == []
    assert len(session.sent) == 2


def test_closed_during_the_last_key_is_reported() -> None:
    session = _Session()
    injector, fallback = _linux(session)
    session.close_after = 2

    with pytest.raises(portal.PortalSessionInterrupted):
        injector.inject("a")

    assert fallback.texts == []


def test_the_idle_tick_notices_a_closure() -> None:
    session = _Session()
    session.ensure_started(1.0)
    session.close_after = 0

    assert session.release_if_idle(0) is False
    assert session.announced == 1
    assert not session.started


def test_the_pointer_sink_says_the_session_was_closed() -> None:
    session = _Session()
    sink = portal.open_pointer_sink(session, start_timeout=1.0)
    session.close_after = 0

    with pytest.raises(PointerBackendError, match="desktop closed"):
        sink.move_relative(1, 1)

    assert session.sent == []
