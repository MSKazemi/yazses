"""Maintainer scripts must not report success, or lose output, after a failure."""
from __future__ import annotations

import importlib.util
import subprocess
import sys
import urllib.error
from datetime import date
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent


def _load(name: str):
    spec = importlib.util.spec_from_file_location(
        f"_{name.replace('-', '_')}_under_test", ROOT / "scripts" / f"{name}.py"
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_unresolved_feature_is_not_priced_as_zero(monkeypatch):
    sizes = _load("gen-feature-sizes")
    monkeypatch.setattr(
        sizes.subprocess, "run",
        lambda *a, **k: subprocess.CompletedProcess(a, 1, "", "no solution"),
    )
    with pytest.raises(SystemExit, match="no solution"):
        sizes._resolve(["torch"], Path("base"))


def test_unpriced_distribution_leaves_the_table_alone(monkeypatch, tmp_path):
    sizes = _load("gen-feature-sizes")
    out = tmp_path / "feature_sizes.json"
    out.write_text("old", encoding="utf-8")
    monkeypatch.setattr(sizes, "OUT", out)
    monkeypatch.setattr(sizes.subprocess, "run", lambda *a, **k: None)
    monkeypatch.setattr(sizes, "build", lambda base: {"features": {"x": {"unpriced": ["torch"]}}})
    monkeypatch.setattr(sys, "argv", ["gen-feature-sizes.py"])
    assert sizes.main() == 1
    assert out.read_text(encoding="utf-8") == "old"


def _watch(monkeypatch, tmp_path, fetch):
    watch = _load("research-watch")
    monkeypatch.setattr(watch, "ROOT", tmp_path)
    monkeypatch.setattr(watch, "WATCH_DIR", tmp_path)
    monkeypatch.setattr(watch, "SEEN_PATH", tmp_path / "seen.json")
    monkeypatch.setattr(watch, "_fetch", fetch)
    monkeypatch.setattr(watch.time, "sleep", lambda s: None)
    monkeypatch.setattr(sys, "argv", ["research-watch.py"])
    return watch


def test_unreachable_arxiv_writes_no_digest(monkeypatch, tmp_path):
    def down(query, limit):
        raise urllib.error.URLError("offline")

    assert _watch(monkeypatch, tmp_path, down).main() == 1
    assert list(tmp_path.iterdir()) == []


def test_second_run_keeps_the_first_digest(monkeypatch, tmp_path):
    watch = _watch(monkeypatch, tmp_path, lambda q, n: "<feed/>")
    first = tmp_path / f"{date.today().isoformat()}-digest.md"
    first.write_text("annotated", encoding="utf-8")
    assert watch.main() == 0
    assert first.read_text(encoding="utf-8") == "annotated"


def test_interrupted_sample_download_leaves_no_wav(monkeypatch, tmp_path):
    sample = _load("download-sample")

    def cut_off(url, target):
        Path(target).write_bytes(b"RIFF")
        raise OSError("connection reset")

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sample.urllib.request, "urlretrieve", cut_off)
    with pytest.raises(OSError):
        sample.main()
    assert not (tmp_path / "data/librispeech-sample/jfk.wav").exists()


def test_failed_discussions_query_is_not_an_empty_inbox(monkeypatch, capsys):
    inbox = _load("inbox")

    def fail(*args):
        raise RuntimeError("rate limited")

    monkeypatch.setattr(inbox, "me_and_repo", lambda: ("me", "o/r"))
    monkeypatch.setattr(inbox, "collect_issues_and_prs", lambda *a: [])
    monkeypatch.setattr(inbox, "collect_pr_reviews", lambda *a: [])
    monkeypatch.setattr(inbox, "gh", fail)
    monkeypatch.setattr(sys, "argv", ["inbox.py"])
    assert inbox.main() == 1
    captured = capsys.readouterr()
    assert "Nothing is waiting" not in captured.out
    assert "NOT checked" in captured.err


def test_deleted_account_in_a_discussion(monkeypatch):
    inbox = _load("inbox")
    node = {
        "number": 1, "title": "t", "author": None,
        "comments": {"nodes": [{"author": None, "createdAt": "2026-01-01T00:00:00Z",
                                "replies": {"nodes": []}}]},
    }
    monkeypatch.setattr(
        inbox, "gh", lambda *a: {"data": {"repository": {"discussions": {"nodes": [node]}}}}
    )
    assert [t.who for t in inbox.collect_discussions("o/r", "me", False)] == ["ghost"]
