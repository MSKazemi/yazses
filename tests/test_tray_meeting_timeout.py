"""A meeting call that outlasts the wait is not an unreachable daemon."""
from __future__ import annotations

from pathlib import Path

import pytest

from yazses.ipc.client import IpcTimeoutError
from yazses.tray.controller import TrayController
from yazses.tray.meeting import START, STILL_WORKING, STOP, call_meeting, describe


class _SlowClient:
    def call(self, method, **params):
        raise IpcTimeoutError(Path("daemon.sock"))


@pytest.mark.parametrize("action", [START, STOP])
def test_the_shared_bridge_says_the_daemon_has_not_answered_yet(action):
    result = call_meeting(action, client=_SlowClient())
    assert describe(action, result) == ("YazSes", STILL_WORKING)


@pytest.mark.parametrize("method", ["start_meeting", "stop_meeting"])
def test_the_controller_says_the_same(method):
    result = getattr(TrayController(_SlowClient()), method)()
    assert result == {"ok": False, "reason": STILL_WORKING}
