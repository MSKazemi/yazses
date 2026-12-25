"""A refused keyboard tap keeps the daemon up to say why (#562)."""

from __future__ import annotations

import ast
import threading
import types
from pathlib import Path

from yazses.core.daemon import Daemon
from yazses.platform.base import HotkeyPermissionError, PermissionState, TrayState
from yazses.system import permission_alerts as pa

ROOT = Path(__file__).resolve().parents[1]


class _Perms:
    def __init__(self, keyboard: str) -> None:
        self.keyboard = keyboard

    def check_keyboard_capture(self) -> PermissionState:
        return PermissionState(self.keyboard)

    def check_input_monitoring(self) -> PermissionState:
        return PermissionState.OK


def _daemon(perms: object) -> types.SimpleNamespace:
    stop = threading.Event()
    stop.set()  # the wait returns at once
    return types.SimpleNamespace(
        _platform=types.SimpleNamespace(permissions=perms),
        _grants_at_start={"input_monitoring": "ok"},
        _state=types.SimpleNamespace(state=TrayState.IDLE, last_error=None),
        _lock=threading.Lock(),
        _stop_event=stop,
        _stale_checked_at=0.0,
        _stale_cached=[],
    )


def test_the_reason_is_published_and_a_later_grant_is_reported() -> None:
    perms = _Perms("denied")
    me = _daemon(perms)
    Daemon._await_shutdown_without_hotkey(me, HotkeyPermissionError("no tap"))
    assert me._state.state == TrayState.ERROR
    assert me._state.last_error == "no tap"
    assert Daemon._stale_permissions(me) == []
    perms.keyboard = "ok"
    me._stale_checked_at = 0.0
    assert Daemon._stale_permissions(me) == ["keyboard_capture"]
    assert "Accessibility" in pa.stale_grant_note(["keyboard_capture"])


def test_the_macos_backend_raises_the_permission_error() -> None:
    tree = ast.parse(
        (ROOT / "src/yazses/platform/macos/hotkey.py").read_text(encoding="utf-8")
    )
    raised = [
        ast.unparse(n.exc.func)
        for n in ast.walk(tree)
        if isinstance(n, ast.Raise) and isinstance(n.exc, ast.Call)
    ]
    assert "HotkeyPermissionError" in raised
