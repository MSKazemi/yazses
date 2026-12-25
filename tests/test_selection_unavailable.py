"""Where the selection cannot be read, a spoken rewrite must not type anything.

No real clipboard is touched: every read, write and injection is a fake.
"""
from __future__ import annotations

import sys

import pytest

from yazses.config import Config
from yazses.core.daemon import Daemon
from yazses.platform import factory, get_platform
from yazses.system import clipboard
from yazses.system.features import enable_caveat


@pytest.mark.parametrize(("name", "os_name"), [("win32", "Windows"), ("darwin", "macOS")])
def test_windows_and_macos_name_why_the_selection_is_unreadable(monkeypatch, name, os_name):
    monkeypatch.setattr(sys, "platform", name)
    assert os_name in factory.get_selection_unavailable_reason()


@pytest.mark.parametrize("name", ["linux", "freebsd14"])
def test_linux_and_bsd_read_the_selection(monkeypatch, name):
    monkeypatch.setattr(sys, "platform", name)
    assert factory.get_selection_unavailable_reason() is None


def test_a_rewrite_is_refused_without_typing_copying_or_calling_the_model(monkeypatch):
    cfg = Config()
    cfg.filters.disfluency.enabled = False
    cfg.commands.rewrite = True
    daemon = Daemon(config=cfg, platform=get_platform())
    daemon._ledger.record("the last thing that was dictated")

    class _MustNotRun:
        def cleanup(self, *args, **kwargs):
            pytest.fail("the model ran")

        def inject(self, text):
            pytest.fail("text was typed")

    daemon._cleaner = _MustNotRun()
    daemon._injector = _MustNotRun()
    monkeypatch.setattr(factory, "get_selection_unavailable_reason", lambda: "cannot read it")
    monkeypatch.setattr(clipboard, "read_selection", lambda **k: pytest.fail("read"))
    monkeypatch.setattr(clipboard, "set_clipboard", lambda *a, **k: pytest.fail("copied"))
    notices: list[tuple[str, str]] = []
    monkeypatch.setattr(daemon, "_notify_rewrite", lambda title, body: notices.append((title, body)))
    event: dict = {}

    # Consumed, so "make this shorter" is not typed into the document either.
    assert daemon._try_rewrite("make this shorter", event) is True
    assert event["rewrite_ok"] is False
    assert notices == [("Rewrite unavailable", "cannot read it, so nothing was changed.")]


@pytest.mark.parametrize("slug", ["rewrite", "context"])
def test_enabling_warns_only_where_the_selection_is_unreadable(monkeypatch, slug):
    monkeypatch.setattr(factory, "get_selection_unavailable_reason", lambda: "cannot read it")
    assert "cannot read it" in enable_caveat(slug, Config())
    monkeypatch.setattr(factory, "get_selection_unavailable_reason", lambda: None)
    cfg = Config()
    cfg.hotkey.command_key = "right_ctrl"  # past the command-key caveat on `rewrite`
    assert enable_caveat(slug, cfg) is None
