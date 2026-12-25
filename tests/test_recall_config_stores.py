"""Config and dictionary writes, macros, recall and snippets. Synthetic data only."""
from __future__ import annotations

import os

import pytest

from yazses.commands.macros import load_macros
from yazses.recall.query import rank_events
from yazses.snippets.expand import expand_snippet
from yazses.system import configedit, vocabulary


def _no_replace(*_args):
    raise OSError(28, "No space left on device")


def test_a_failed_config_write_leaves_the_old_file(tmp_path, monkeypatch):
    p = tmp_path / "config.toml"
    p.write_text('[stt]\nmodel = "base.en"\n', encoding="utf-8")
    monkeypatch.setattr(configedit, "replace_file", _no_replace)
    with pytest.raises(OSError):
        configedit.set_config_key(p, "stt", "model", "small.en")
    assert p.read_text(encoding="utf-8") == '[stt]\nmodel = "base.en"\n'
    assert not list(tmp_path.glob("*.tmp"))


@pytest.mark.skipif(os.name != "posix", reason="symlinks need privileges on Windows")
def test_a_symlinked_config_stays_a_link(tmp_path):
    real = tmp_path / "dotfiles.toml"
    real.write_text('[stt]\nmodel = "base.en"\n', encoding="utf-8")
    link = tmp_path / "config.toml"
    link.symlink_to(real)
    configedit.set_config_key(link, "stt", "model", "small.en")
    configedit.set_config_keys_atomic(link, [configedit.ConfigChange("stt", "language", "de")])
    assert link.is_symlink()
    assert "small.en" in real.read_text(encoding="utf-8")
    assert 'language = "de"' in real.read_text(encoding="utf-8")


def test_a_failed_dictionary_write_keeps_the_words(tmp_path, monkeypatch):
    p = tmp_path / "vocabulary.txt"
    vocabulary.add_vocab(p, ["Kubernetes"])
    monkeypatch.setattr(configedit, "replace_file", _no_replace)
    with pytest.raises(OSError):
        vocabulary.add_vocab(p, ["kubectl"])
    assert vocabulary.load_vocab(p) == ["Kubernetes"]


def test_a_macros_file_that_is_not_utf8_is_ignored(tmp_path):
    p = tmp_path / "macros.toml"
    p.write_bytes(b'[[macro]]\ntrigger = "caf\xe9"\ntype = "text"\ntext = "x"\n')
    assert len(load_macros(p)) == 0


def test_a_macro_with_a_wrong_typed_body_is_skipped(tmp_path):
    p = tmp_path / "macros.toml"
    p.write_text(
        '[[macro]]\ntrigger = "one"\ntype = "text"\ntext = 5\n'
        '[[macro]]\ntrigger = "two"\ntype = "actions"\nactions = 5\n'
        '[[macro]]\ntrigger = "three"\ntype = "text"\ntext = "ok"\n',
        encoding="utf-8",
    )
    table = load_macros(p)
    assert len(table) == 1
    assert table.match("three") is not None


def test_recall_in_another_script_does_not_return_unrelated_dictations():
    records = [("گزارش هفتگی آماده است", 1.0), ("buy milk", 2.0)]
    assert [h.text for h in rank_events(records, "گزارش")] == ["گزارش هفتگی آماده است"]
    assert rank_events(records, "برنامه") == []


def test_snippet_triggers_in_another_script_stay_apart():
    entries = {"امضا 1": "signature", "آدرس 1": "address"}
    assert expand_snippet("آدرس 1", entries) == "address"
    assert expand_snippet("امضا 1", entries) == "signature"


def test_vowel_signs_keep_words_apart():
    assert expand_snippet("पति", {"पता": "address"}) is None
    assert rank_events([("पता लिखो", 1.0)], "पति") == []


def test_a_query_of_function_words_still_shows_recent():
    assert [h.text for h in rank_events([("buy milk", 1.0)], "the")] == ["buy milk"]


@pytest.mark.skipif(os.name != "posix", reason="POSIX modes")
@pytest.mark.skipif(getattr(os, "geteuid", lambda: 1)() == 0, reason="root ignores modes")
def test_a_read_only_file_is_not_replaced(tmp_path):
    config = tmp_path / "config.toml"
    config.write_text('[stt]\nmodel = "base.en"\n', encoding="utf-8")
    words = tmp_path / "vocabulary.txt"
    words.write_text("Kubernetes\n", encoding="utf-8")
    config.chmod(0o400)
    words.chmod(0o400)
    with pytest.raises(PermissionError):
        configedit.set_config_key(config, "stt", "model", "small.en")
    with pytest.raises(PermissionError):
        vocabulary.add_vocab(words, ["kubectl"])
    assert "base.en" in config.read_text(encoding="utf-8")
    assert not list(tmp_path.glob(".*.tmp"))
