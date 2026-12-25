"""Model revision pins: full commit ids, and no second download for a cached model (offline)."""
from __future__ import annotations

import re
import sys
import types

import pytest

from yazses.stt import download
from yazses.system import model_pins

PIN = "a" * 40
OLD = "b" * 40


def _complete(snapshot):
    return (snapshot / "model.bin").is_file()


def _cache(tmp_path, *, snapshots=(), main=None):
    repo = tmp_path / "models--org--repo"
    for rev in snapshots:
        (repo / "snapshots" / rev).mkdir(parents=True)
        (repo / "snapshots" / rev / "model.bin").write_bytes(b"x")
    if main:
        (repo / "refs").mkdir(parents=True, exist_ok=True)
        (repo / "refs" / "main").write_text(main, encoding="utf-8")
    return tmp_path


@pytest.mark.parametrize(
    ("snapshots", "main", "expected"),
    [
        ((), None, PIN),  # first download
        ((OLD,), OLD, None),  # cached before the pin: load it as it is
        ((OLD, PIN), OLD, PIN),
        ((PIN,), None, PIN),  # downloaded by commit: no refs/main is written
        ((), OLD, PIN),  # refs/main without the files
    ],
)
def test_revision_for(tmp_path, snapshots, main, expected):
    cache = _cache(tmp_path, snapshots=snapshots, main=main)
    assert model_pins.revision_for("org/repo", PIN, _complete, cache) == expected


FORMER = "c" * 40
OLDER = "d" * 40


@pytest.mark.parametrize(
    ("snapshots", "main", "expected"),
    [
        ((FORMER,), None, FORMER),  # pin moved, downloaded by commit: no refs/main
        ((FORMER, PIN), None, PIN),  # the current pin wins
        ((OLDER, FORMER), None, FORMER),  # newest former pin first
        ((OLD, FORMER), OLD, FORMER),  # a former pin before the default branch
        ((OLD,), None, PIN),  # a commit that was never a pin is not used
    ],
)
def test_revision_for_after_a_pin_change(tmp_path, monkeypatch, snapshots, main, expected):
    monkeypatch.setattr(model_pins, "FORMER_REVISIONS", {"org/repo": (FORMER, OLDER)})
    cache = _cache(tmp_path, snapshots=snapshots, main=main)
    assert model_pins.revision_for("org/repo", PIN, _complete, cache) == expected


def test_an_incomplete_former_snapshot_is_not_used(tmp_path, monkeypatch):
    monkeypatch.setattr(model_pins, "FORMER_REVISIONS", {"org/repo": (FORMER, OLDER)})
    cache = _cache(tmp_path, snapshots=(OLDER,))
    (cache / "models--org--repo" / "snapshots" / FORMER).mkdir()
    assert model_pins.revision_for("org/repo", PIN, _complete, cache) == OLDER


def test_every_whisper_model_is_pinned_to_a_full_commit_id():
    assert set(model_pins.WHISPER_REVISIONS) == set(download.WHISPER_MODELS.values())
    pins = [*model_pins.WHISPER_REVISIONS.values(),
            model_pins.MOONSHINE_REVISION, model_pins.ECAPA_REVISION]
    assert all(re.fullmatch(r"[0-9a-f]{40}", p) for p in pins)


def test_a_custom_whisper_repo_is_not_pinned():
    assert download.whisper_revision("someone/their-model") is None


def test_moonshine_hands_the_pinned_files_to_upstream(monkeypatch, tmp_path):
    from yazses.stt.moonshine import _pinned_files

    asked = []

    def hf_hub_download(repo, name, *, subfolder, revision):
        asked.append((repo, name, subfolder, revision))
        return str(tmp_path / name)

    hub = types.ModuleType("huggingface_hub")
    hub.hf_hub_download = hf_hub_download
    monkeypatch.setitem(sys.modules, "huggingface_hub", hub)
    monkeypatch.setattr(download, "hub_cache_dir", lambda: tmp_path / "empty")

    assert _pinned_files("moonshine/tiny") == {"models_dir": str(tmp_path)}
    assert [a[1] for a in asked] == ["encoder_model.onnx", "decoder_model_merged.onnx"]
    assert {(a[0], a[2], a[3]) for a in asked} == {
        ("UsefulSensors/moonshine", "onnx/merged/tiny/float", model_pins.MOONSHINE_REVISION)
    }
