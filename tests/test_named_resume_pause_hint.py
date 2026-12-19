"""A named resume says so when the user's pause still holds for the rest (#1021).

`yazses headpointer resume` and `yazses gesture resume` re-arm one input only. After a
successful one the CLI reads the same hands-free status `yazses handsfree status` shows and,
only if the gate reports the user's pause still in force, prints one more line. A failed read
prints nothing and never changes the exit code.
"""
from __future__ import annotations

import types
from dataclasses import replace

import pytest
from typer.testing import CliRunner

from yazses import cli
from yazses.handsfree import panel_io
from yazses.handsfree.observability import HandsFreeFacts
from yazses.handsfree.panel import (
    PAUSE_STILL_HOLDS_HINT,
    PanelInputs,
    pause_still_holds_hint,
)
from yazses.handsfree.safety import SafetyState, SafetyStatus

runner = CliRunner()


def _status(state=SafetyState.PAUSED, *, user_paused=True, terminal=False) -> SafetyStatus:
    return SafetyStatus(
        state=state, reason="", terminal=terminal, user_paused=user_paused, epoch=1, sources=()
    )


def _inputs(safety, *, reachable=True) -> PanelInputs:
    return PanelInputs(daemon_reachable=reachable, facts=HandsFreeFacts(safety=safety))


def test_hint_names_the_command_that_lifts_the_pause():
    assert "`yazses handsfree resume`" in PAUSE_STILL_HOLDS_HINT
    assert pause_still_holds_hint(_inputs(_status())) == PAUSE_STILL_HOLDS_HINT


@pytest.mark.parametrize(
    "inputs",
    [
        _inputs(_status(SafetyState.ACTIVE, user_paused=False)),
        _inputs(_status(user_paused=False)),
        _inputs(_status(terminal=True)),
        _inputs(_status(SafetyState.ACTIVE)),
        _inputs(None),
        _inputs(_status(), reachable=False),
        PanelInputs(),
    ],
)
def test_no_hint_unless_a_live_user_pause_is_reported(inputs):
    assert pause_still_holds_hint(inputs) is None


class Daemon:
    def __init__(self, reply: dict) -> None:
        self.reply = reply

    def call(self, method: str, **params):
        return self.reply


@pytest.fixture
def wire(monkeypatch, tmp_path):
    def _wire(reply: dict, gathered):
        platform = types.SimpleNamespace(
            paths=types.SimpleNamespace(ipc_socket=tmp_path / "sock", config_file=tmp_path / "c.toml"),
            ipc_client_factory=lambda _s: Daemon(reply),
        )
        monkeypatch.setattr(cli, "get_platform", lambda: platform)
        if isinstance(gathered, Exception):
            def boom(*_a, **_k):
                raise gathered
            monkeypatch.setattr(panel_io, "gather_panel_inputs", boom)
        else:
            monkeypatch.setattr(panel_io, "gather_panel_inputs", lambda *_a, **_k: gathered)

    return _wire


COMMANDS = [
    (["headpointer", "resume"], "Head-Pointer resumed."),
    (["gesture", "resume"], "Gesture Chords resumed."),
]


@pytest.mark.parametrize(("args", "done"), COMMANDS)
def test_pause_held_prints_the_hint_after_the_confirmation(wire, args, done):
    wire({"ok": True}, _inputs(_status()))
    result = runner.invoke(cli.app, args)
    assert result.exit_code == 0, result.output
    assert result.output.splitlines() == [done, PAUSE_STILL_HOLDS_HINT]


@pytest.mark.parametrize(("args", "done"), COMMANDS)
def test_no_pause_prints_no_hint(wire, args, done):
    wire({"ok": True}, _inputs(_status(SafetyState.ACTIVE, user_paused=False)))
    result = runner.invoke(cli.app, args)
    assert result.exit_code == 0
    assert result.output.splitlines() == [done]


@pytest.mark.parametrize(("args", "done"), COMMANDS)
def test_a_failed_read_prints_nothing_extra_and_keeps_the_exit_code(wire, args, done):
    wire({"ok": True}, RuntimeError("socket gone"))
    result = runner.invoke(cli.app, args)
    assert result.exit_code == 0
    assert result.output.splitlines() == [done]


@pytest.mark.parametrize(("args", "done"), COMMANDS)
def test_an_unanswering_daemon_prints_nothing_extra(wire, args, done):
    wire({"ok": True}, replace(_inputs(_status()), daemon_reachable=False))
    result = runner.invoke(cli.app, args)
    assert result.exit_code == 0
    assert result.output.splitlines() == [done]


@pytest.mark.parametrize(("args", "done"), COMMANDS)
def test_a_failed_resume_prints_no_hint(wire, args, done):
    wire({"ok": False, "reason": "no signal yet"}, _inputs(_status()))
    result = runner.invoke(cli.app, args)
    assert result.exit_code == 1
    assert PAUSE_STILL_HOLDS_HINT not in result.output
