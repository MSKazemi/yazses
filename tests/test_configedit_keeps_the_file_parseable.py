"""An edit must not leave config.toml unparseable: the loader then drops every setting."""
from __future__ import annotations

import tomllib

import pytest

from yazses.system.configedit import ConfigEditValidationError, set_config_key


@pytest.mark.parametrize(
    "header", ["[hotkey]  # my key", "  [hotkey]", "[ hotkey ]", '["hotkey"]']
)
def test_every_spelling_of_a_header_is_found(tmp_path, header):
    p = tmp_path / "config.toml"
    p.write_text(f'{header}\nkey = "ctrl_r"\n', encoding="utf-8")
    set_config_key(p, "hotkey", "key", "f9")
    text = p.read_text(encoding="utf-8")
    assert tomllib.loads(text) == {"hotkey": {"key": "f9"}}
    assert header in text


@pytest.mark.parametrize(
    "old",
    ['[\n  "um",  # ]\n  "uh",\n]', '[\n[1],\n]', '"""\nfirst\n[other]\n"""'],
)
def test_a_multi_line_value_is_replaced_whole(tmp_path, old):
    p = tmp_path / "config.toml"
    p.write_text(f"[s]\nk = {old}\nafter = 1\n", encoding="utf-8")
    set_config_key(p, "s", "k", "new")
    assert tomllib.loads(p.read_text(encoding="utf-8")) == {"s": {"k": "new", "after": 1}}


def test_a_key_after_a_nested_array_is_updated_not_duplicated(tmp_path):
    p = tmp_path / "config.toml"
    p.write_text("[s]\na = [\n[1],\n]\nk = 1\n", encoding="utf-8")
    set_config_key(p, "s", "k", 2)
    assert tomllib.loads(p.read_text(encoding="utf-8")) == {"s": {"a": [[1]], "k": 2}}


def test_an_edit_that_cannot_be_made_safely_is_refused(tmp_path):
    p = tmp_path / "config.toml"
    p.write_text("s.k = 1\n", encoding="utf-8")
    with pytest.raises(ConfigEditValidationError):
        set_config_key(p, "s", "k", 2)
    assert p.read_text(encoding="utf-8") == "s.k = 1\n"
