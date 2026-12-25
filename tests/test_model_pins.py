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


# Every commit each repository has been pinned to, newest (the current pin) first. It is
# the record that makes a pin change visible: add the new commit at the top of its entry
# and keep the lines below, which must then also be in FORMER_REVISIONS.
PIN_LEDGER: dict[str, tuple[str, ...]] = {
    "Systran/faster-whisper-base": (
        "ebe41f70d5b6dfa9166e2c581c45c9c0cfc57b66",
    ),
    "Systran/faster-whisper-base.en": (
        "3d3d5dee26484f91867d81cb899cfcf72b96be6c",
    ),
    "Systran/faster-distil-whisper-large-v2": (
        "fe9b404fc56de3f7c38606ef9ba6fd83526d05e4",
    ),
    "Systran/faster-distil-whisper-large-v3": (
        "c3058b475261292e64a0412df1d2681c06260fab",
    ),
    "distil-whisper/distil-large-v3.5-ct2": (
        "9793ccc07920e0f830e1dba0343efcdf0ef8c903",
    ),
    "Systran/faster-distil-whisper-medium.en": (
        "80ddfce281f77766d8943d63109199fc8145dfa5",
    ),
    "Systran/faster-distil-whisper-small.en": (
        "ef77d90526ccd62cde3808ee70626a01e5cf83e4",
    ),
    "Systran/faster-whisper-large-v3": (
        "edaa852ec7e145841d8ffdb056a99866b5f0a478",
    ),
    "Systran/faster-whisper-large-v1": (
        "b07c8d4be0be90092aa01a29c975077acb8d15c9",
    ),
    "Systran/faster-whisper-large-v2": (
        "f0fe81560cb8b68660e564f55dd99207059c092e",
    ),
    "mobiuslabsgmbh/faster-whisper-large-v3-turbo": (
        "0a363e9161cbc7ed1431c9597a8ceaf0c4f78fcf",
    ),
    "Systran/faster-whisper-medium": (
        "08e178d48790749d25932bbc082711ddcfdfbc4f",
    ),
    "Systran/faster-whisper-medium.en": (
        "a29b04bd15381511a9af671baec01072039215e3",
    ),
    "Systran/faster-whisper-small": (
        "536b0662742c02347bc0e980a01041f333bce120",
    ),
    "Systran/faster-whisper-small.en": (
        "d1d751a5f8271d482d14ca55d9e2deeebbae577f",
    ),
    "Systran/faster-whisper-tiny": (
        "d90ca5fe260221311c53c58e660288d3deb8d356",
    ),
    "Systran/faster-whisper-tiny.en": (
        "0d3d19a32d3338f10357c0889762bd8d64bbdeba",
    ),
    "UsefulSensors/moonshine": (
        "48b4e427b587bcf67797a5be706d6ddc4a298149",
    ),
    "speechbrain/spkrec-ecapa-voxceleb": (
        "0f99f2d0ebe89ac095bcc5903c4dd8f72b367286",
    ),
    "istupakov/parakeet-tdt-0.6b-v2-onnx": (
        "5ac8d5d6b28c87dea37b33896e08e89bf2d352cb",
    ),
    "istupakov/parakeet-tdt-0.6b-v3-onnx": (
        "676e7dfc730a954fba4463b3c03611ab513fa273",
    ),
}


def _current_pins():
    from yazses.stt import parakeet

    pins = {
        **model_pins.WHISPER_REVISIONS,
        model_pins.MOONSHINE_REPO: model_pins.MOONSHINE_REVISION,
        model_pins.ECAPA_REPO: model_pins.ECAPA_REVISION,
    }
    for name, revision in parakeet.PINNED_REVISIONS.items():
        # Both `[stt] model` spellings of a repository must carry the same pin.
        assert pins.setdefault(parakeet._repo_of(name), revision) == revision, name
    return pins


def test_a_pin_change_keeps_the_old_commit_in_former_revisions():
    pins = _current_pins()
    assert set(pins) == set(PIN_LEDGER), "add or remove the repository in PIN_LEDGER"
    assert set(model_pins.FORMER_REVISIONS) <= set(PIN_LEDGER)
    for repo, revision in pins.items():
        recorded = PIN_LEDGER[repo]
        assert revision == recorded[0], (
            f"{repo}: the pin changed. Add {revision} at the top of its PIN_LEDGER entry "
            f"(do not replace {recorded[0]}), and add {recorded[0]} to "
            "model_pins.FORMER_REVISIONS."
        )
        assert model_pins.FORMER_REVISIONS.get(repo, ()) == recorded[1:], (
            f"{repo}: model_pins.FORMER_REVISIONS must be {recorded[1:]}, or an install "
            "holding an older pin downloads the model again and fails offline."
        )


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
