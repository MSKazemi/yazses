"""``yazses corpus forget`` while ``yazses tune --apply`` waits at its prompt.

The proposals were mined before the delete and still hold the utterances. ``forget``
removes ``few_shots.toml`` for that reason, so answering "yes" afterwards must not
write them back.
"""
from __future__ import annotations

from yazses.config import Config
from yazses.learning.crypto import Cipher, load_or_create_key
from yazses.learning.store import CorpusStore, destroy_files
from yazses.learning.tuner import run_tune

SECRET = "open the private folder"


def _run(tmp_path, meanwhile):
    store = CorpusStore(tmp_path, Cipher(load_or_create_key(tmp_path)))
    store.add_event({"raw_text": SECRET, "final_text": SECRET, "intent_type": "command"})
    store.mark_wrong(None, "")
    config = Config()
    config.commands.slm_model_path = "model.gguf"
    asked: list[str] = []

    def confirm(question: str) -> bool:
        asked.append(question)
        meanwhile(store)
        return True

    applied = run_tune(
        store, config, tmp_path / "config.toml", tmp_path / "few_shots.toml",
        do_apply=True, do_retranscribe=False, transcribe_fn=None,
        echo=lambda _s: None, confirm=confirm,
    )
    assert asked, "the run never proposed anything"
    return applied


def _few_shots(tmp_path) -> str:
    path = tmp_path / "few_shots.toml"
    return path.read_text(encoding="utf-8") if path.exists() else ""


def test_apply_writes_the_example_when_nothing_was_deleted(tmp_path):
    assert _run(tmp_path, lambda _store: None)
    assert SECRET in _few_shots(tmp_path)


def test_forget_at_the_prompt_is_not_undone(tmp_path):
    assert _run(tmp_path, lambda store: store.forget(60)) == []
    assert SECRET not in _few_shots(tmp_path)


def test_destroy_at_the_prompt_is_not_undone(tmp_path):
    def destroy(store):
        store.close()
        destroy_files(tmp_path)

    assert _run(tmp_path, destroy) == []
    assert SECRET not in _few_shots(tmp_path)
