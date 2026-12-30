"""The unicode backend must know the key names the command tables send."""
from __future__ import annotations

import pytest

from yazses.commands.dispatch import DEFAULT_KEYMAP
from yazses.inject.keycodes import KEYCODES
from yazses.inject.unicode import _keycode_for_name


@pytest.mark.parametrize(
    ("name", "key"),
    [("Page_Up", "KEY_PAGEUP"), ("Page_Down", "KEY_PAGEDOWN"), ("del", "KEY_DELETE")],
)
def test_underscored_and_short_names(name, key):
    assert _keycode_for_name(name) == KEYCODES[key]


@pytest.mark.parametrize("action", sorted(DEFAULT_KEYMAP))
def test_every_default_command_key_resolves(action):
    for combo in DEFAULT_KEYMAP[action]:
        for part in combo.split("+"):
            _keycode_for_name(part)
