"""`corpus forget`/`destroy` must reach what was derived from the deleted events."""
from __future__ import annotations

import os
import time
from types import SimpleNamespace

from yazses.config import Config
from yazses.learning.analysis import analyze
from yazses.learning.store import (
    destroy_files,
    forget_generation,
    has_corpus,
)


def _event(raw: str, correction: str):
    return SimpleNamespace(
        raw_text=raw, correction_text=correction, retx_text="", retx_distance=None,
        cleaned_text="", filtered_text="", final_text=raw, wrong_flag=True,
        edit_signal=0, intent_type="dictate", discard_reason=None, level=0.0,
        injected=True, ts=0.0,
    )


def test_destroy_removes_few_shots_and_changes_the_generation(tmp_path):
    (tmp_path / "few_shots.toml").write_text("secret\n", encoding="utf-8")
    assert has_corpus(tmp_path)
    before = forget_generation(tmp_path)
    destroy_files(tmp_path)
    assert not (tmp_path / "few_shots.toml").exists()
    assert forget_generation(tmp_path) != before


def test_forget_removes_a_recent_few_shot_file_and_keeps_an_old_one(tmp_path):
    from yazses.learning.capture import open_store

    few_shots = tmp_path / "few_shots.toml"
    store = open_store(tmp_path)
    try:
        few_shots.write_text("old\n", encoding="utf-8")
        old = time.time() - 3600
        os.utime(few_shots, (old, old))
        before = forget_generation(tmp_path)
        store.forget(10)
        assert few_shots.exists()
        assert forget_generation(tmp_path) != before
        few_shots.write_text("recent\n", encoding="utf-8")
        store.forget(10)
        assert not few_shots.exists()
    finally:
        store.close()


def test_daemon_drops_mined_caches_after_destroy(tmp_path):
    from yazses.core.daemon import Daemon

    (tmp_path / "corpus.db").touch()
    fake = SimpleNamespace(
        _platform=SimpleNamespace(paths=SimpleNamespace(data_dir=tmp_path)),
        _corpus_generation=forget_generation(tmp_path),
        _personal_bias=["secret"],
        _correction_table_cache={"a": "b"},
    )
    Daemon._drop_forgotten_caches(fake)
    assert fake._personal_bias == ["secret"]
    destroy_files(tmp_path)
    Daemon._drop_forgotten_caches(fake)
    assert fake._personal_bias is None
    assert fake._correction_table_cache is None


def test_vocabulary_proposal_keeps_the_users_casing():
    events = [_event("cooper netties", "Kubernetes"), _event("cube ernetes", "Kubernetes")]
    props = {p.kind: p for p in analyze(events, Config())}
    assert "Kubernetes" in str(props["vocabulary"].value)


def test_no_few_shot_proposal_without_a_router_to_read_it():
    event = _event("save the world", "")
    event.intent_type = "edit"
    assert "few_shots" not in {p.kind for p in analyze([event], Config())}
