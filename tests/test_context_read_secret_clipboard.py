"""A clipboard copy marked secret by a password manager is never read."""

import pytest

from yazses.system import context_read


@pytest.mark.parametrize("tool", ["wl-paste", "xclip"])
@pytest.mark.parametrize("marked", [True, False])
def test_marked_copy_is_not_requested(monkeypatch, tool, marked):
    calls = []

    def run(cmd):
        calls.append(cmd)
        if "--list-types" in cmd or "TARGETS" in cmd:
            return "text/plain\nx-kde-passwordManagerHint" if marked else "text/plain"
        return "made-up-value"

    monkeypatch.setattr(context_read.shutil, "which", lambda name: name == tool or None)
    monkeypatch.setattr(context_read, "_run", run)
    assert context_read.clipboard_text() == ("" if marked else "made-up-value")
    assert len(calls) == (1 if marked else 2)
