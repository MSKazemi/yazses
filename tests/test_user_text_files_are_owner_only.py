"""Further plain-text files that hold the user's words, or a token, are owner-only on POSIX."""

from __future__ import annotations

import os
import stat
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from yazses.core.daemon import Daemon
from yazses.inject import portal
from yazses.outline.store import load_outline, save_outline
from yazses.outline.tree import OutlineItem
from yazses.srscap.cards import Card
from yazses.srscap.store import add_card, load_cards

pytestmark = pytest.mark.skipif(
    sys.platform == "win32" or os.name != "posix",
    reason="POSIX permission bits; Windows uses ACLs, which these writers do not set",
)


def _mode(p: Path) -> int:
    return stat.S_IMODE(os.stat(p).st_mode)


@pytest.fixture(autouse=True)
def permissive_umask():
    old = os.umask(0o022)
    try:
        yield
    finally:
        os.umask(old)


def _loose(path: Path) -> Path:
    path.write_text("[]\n", encoding="utf-8")
    path.chmod(0o644)
    return path


def test_the_outline_is_owner_only_even_if_it_already_was_not(tmp_path):
    p = _loose(tmp_path / "outline.json")
    save_outline(p, {"items": [OutlineItem("synthetic", 0, False)], "cursor": 0})
    assert _mode(p) == 0o600
    assert load_outline(p)["items"][0].text == "synthetic"


def test_the_card_deck_is_owner_only(tmp_path):
    p = tmp_path / "cfg" / "srscap.json"
    add_card(p, Card(front="synthetic ___", back="words", cloze="words"))
    assert _mode(p) == 0o600
    assert load_cards(p)[0]["back"] == "words"


def test_the_portal_token_is_born_owner_only(tmp_path, monkeypatch):
    monkeypatch.setenv("YAZSES_DATA_DIR", str(tmp_path / "data"))
    # Owner-only must come from the way the file is created, not from a later chmod.
    monkeypatch.setattr(Path, "chmod", lambda *a, **k: None)
    portal.write_token("synthetic-token")
    assert _mode(portal.token_path()) == 0o600
    assert portal.read_token() == "synthetic-token"


def test_the_tray_error_log_is_owner_only(tmp_path):
    daemon = object.__new__(Daemon)
    daemon._platform = SimpleNamespace(paths=SimpleNamespace(data_dir=tmp_path))
    handle = daemon._open_tray_stderr()
    try:
        assert _mode(daemon._tray_stderr_path()) == 0o600
    finally:
        handle.close()
