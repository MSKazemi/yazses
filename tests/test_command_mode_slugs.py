"""`COMMAND_MODE_SLUGS` names every switch that only command mode can reach.

Read from the daemon's source, so a handler added to the command branch cannot be
left without the "command_key is not set" warning.
"""
from __future__ import annotations

import ast
import inspect
import textwrap

import pytest

from yazses.config import Config
from yazses.core.daemon import Daemon
from yazses.spokencmd import registry
from yazses.system.features import COMMAND_MODE_SLUGS, enable_caveat

#: Command-branch handler -> the `features enable` slugs that switch it on.
HANDLERS: dict[str, set[str]] = {
    "_try_deixis": set(),  # [gaze] deixis: no feature toggle writes it
    "_try_window_action": {"windowctl"},
    "_try_window_focus": {"windowctl"},
    "_try_spoken": {slug for slug, _on, _build in registry._specs(Config())},
    "_try_rewrite": {"rewrite"},
    "_try_scratch": set(),  # [recall] scratch: `enable recall` also turns on querying
    "_try_spoken_edit": {"spoken-edit"},
}


def _handlers_in_command_branch() -> set[str]:
    tree = ast.parse(textwrap.dedent(inspect.getsource(Daemon._on_hold_end)))
    found: set[str] = set()
    for node in ast.walk(tree):
        if not (isinstance(node, ast.If) and isinstance(node.test, ast.Name)
                and node.test.id == "command_mode"):
            continue
        for stmt in node.body:
            for sub in ast.walk(stmt):
                if isinstance(sub, ast.Attribute) and sub.attr.startswith("_try_"):
                    found.add(sub.attr)
    return found


def test_every_command_branch_handler_is_accounted_for():
    assert _handlers_in_command_branch() == set(HANDLERS)


def test_the_set_is_exactly_what_those_handlers_serve():
    assert COMMAND_MODE_SLUGS == set().union(*HANDLERS.values())


@pytest.mark.parametrize("slug", ["spoken-edit", "windowctl", "rewrite"])
def test_enabling_without_a_command_key_says_so(monkeypatch, slug):
    from yazses.platform import factory

    monkeypatch.setattr(factory, "get_selection_unavailable_reason", lambda: None)
    cfg = Config()
    assert "command_key is not set" in (enable_caveat(slug, cfg) or "")
    cfg.hotkey.command_key = "right_ctrl"
    assert enable_caveat(slug, cfg) is None
