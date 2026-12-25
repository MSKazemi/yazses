"""Key names the command tables use must reach the portal, not be skipped."""
from __future__ import annotations

import pytest

from yazses.commands.dispatch import DEFAULT_KEYMAP
from yazses.inject.keysyms import parse_combo


@pytest.mark.parametrize("action", sorted(DEFAULT_KEYMAP))
def test_every_default_command_key_resolves(action):
    for combo in DEFAULT_KEYMAP[action]:
        assert parse_combo(combo) is not None, combo


def test_comment_is_control_slash():
    assert parse_combo("ctrl+slash") == ([0xFFE3], ord("/"))
