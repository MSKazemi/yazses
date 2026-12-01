"""The speech model has to arrive on the machine once — issue #310.

A personal firewall blocked that download and the daemon died with a raw
huggingface_hub traceback, rendered by the Windows bundle as "Failed to execute
script". These cover the two halves of the fix: the model can be fetched
deliberately, and when it cannot be fetched at all the user is told the three
ways to get it instead of being shown a stack trace.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from tests.decoder_stack import needs_faster_whisper, needs_huggingface_hub
from yazses.stt import download
from yazses.stt.errors import (
    ModelUnavailableError,
    looks_like_a_blocked_network,
    model_unavailable_message,
)

# The exact error from the issue.
_WINERROR_10013 = (
    "Got: ConnectError: [WinError 10013] An attempt was made to access a socket "
    "in a way forbidden by its access permissions\nAn error happened while trying "
    "to locate the files on the Hub, and we cannot find the appropriate snapshot "
    "folder for the specified revision on the local disk. Please check your "
    "internet connection and try again."
)


# ---- the repo mapping --------------------------------------------------


@needs_faster_whisper
def test_mirror_matches_faster_whisper_exactly():
    """WHISPER_MODELS is a hand-mirrored copy of a private upstream dict. If
    upstream adds or repoints a model, the mirror sends users to a 404 — so the
    drift has to fail here rather than in someone's download."""
    from faster_whisper.utils import _MODELS

    assert download.WHISPER_MODELS == dict(_MODELS)


@pytest.mark.parametrize(
    ("name", "repo"),
    [
        ("base.en", "Systran/faster-whisper-base.en"),
        # The irregular ones -- a URL template would send these to a 404.
        ("large", "Systran/faster-whisper-large-v3"),
        ("turbo", "mobiuslabsgmbh/faster-whisper-large-v3-turbo"),
        ("distil-large-v3.5", "distil-whisper/distil-large-v3.5-ct2"),
    ],
)
def test_repo_id_is_looked_up_not_guessed(name, repo):
    assert download.whisper_repo_id(name) == repo
    assert download.whisper_model_url(name) == f"https://huggingface.co/{repo}"


def test_explicit_hub_id_passes_through():
    assert download.whisper_repo_id("someorg/some-ct2-model") == "someorg/some-ct2-model"


def test_local_path_has_no_remote(tmp_path):
    local = tmp_path / "my-model"
    local.mkdir()
    assert download.whisper_repo_id(str(local)) is None
    assert download.whisper_model_url(str(local)) is None


def test_is_whisper_model_only_accepts_short_names():
    assert download.is_whisper_model("small.en")
    assert not download.is_whisper_model("someorg/some-model")
    assert not download.is_whisper_model("")


# ---- the cache ---------------------------------------------------------


def _make_snapshot(cache: Path, repo: str, files=("model.bin", "vocabulary.json")) -> Path:
    """A finished download, laid out as huggingface_hub does it: the bytes in ``blobs/``
    and each file in ``snapshots/<revision>/`` a symbolic link to its blob."""
    folder = cache / ("models--" + repo.replace("/", "--"))
    rev = folder / "snapshots" / "0123abcd"
    rev.mkdir(parents=True)
    (folder / "blobs").mkdir()
    for name in files:
        blob = folder / "blobs" / f"hash-{name.replace('/', '_')}"
        blob.write_bytes(b"x")
        (rev / name).parent.mkdir(parents=True, exist_ok=True)
        _link_or_copy(blob, rev / name)
    return folder


def _link_or_copy(blob: Path, link: Path) -> None:
    try:
        link.symlink_to(os.path.relpath(blob, link.parent))
    except (OSError, NotImplementedError):  # Windows without the privilege: the hub copies
        link.write_bytes(blob.read_bytes())


def test_is_cached_finds_a_downloaded_model(tmp_path):
    _make_snapshot(tmp_path, "Systran/faster-whisper-base.en")
    assert download.is_cached("base.en", tmp_path)


def test_is_cached_is_false_for_a_missing_model(tmp_path):
    assert not download.is_cached("base.en", tmp_path)


@pytest.mark.parametrize(
    ("asked", "cached_repo"),
    [
        ("small.en", "Systran/faster-distil-whisper-small.en"),
        ("medium.en", "Systran/faster-distil-whisper-medium.en"),
        ("large-v3", "Systran/faster-distil-whisper-large-v3"),
        ("someorg/small.en", "Systran/faster-whisper-small.en"),
    ],
)
def test_another_repo_with_the_same_suffix_is_not_a_cache_hit(tmp_path, asked, cached_repo):
    """A false "cached" silences the first-run download notice, and would let a
    never-download policy promise a model the decoder then cannot find."""
    _make_snapshot(tmp_path, cached_repo)
    assert not download.is_cached(asked, tmp_path)


def test_a_bare_directory_without_snapshots_is_not_cached(tmp_path):
    """An interrupted download leaves the directory but no snapshots — treating
    that as present would send the daemon back into the failure it just had."""
    (tmp_path / "models--Systran--faster-whisper-base.en").mkdir(parents=True)
    assert not download.is_cached("base.en", tmp_path)


def test_an_empty_snapshot_folder_is_not_cached(tmp_path):
    """huggingface_hub makes snapshots/<revision>/ before it fetches a byte."""
    (tmp_path / "models--Systran--faster-whisper-base.en" / "snapshots" / "0123abcd").mkdir(
        parents=True
    )
    assert not download.is_cached("base.en", tmp_path)


def test_a_snapshots_folder_with_no_revision_is_not_cached(tmp_path):
    (tmp_path / "models--Systran--faster-whisper-base.en" / "snapshots").mkdir(parents=True)
    assert not download.is_cached("base.en", tmp_path)


@pytest.mark.parametrize(
    "files",
    [
        ("config.json",),
        ("config.json", "tokenizer.json", "vocabulary.json"),  # everything but the weights
        ("model.bin",),  # no vocabulary
    ],
)
def test_a_partial_snapshot_is_not_cached(tmp_path, files):
    _make_snapshot(tmp_path, "Systran/faster-whisper-base.en", files)
    assert not download.is_cached("base.en", tmp_path)


def test_a_complete_snapshot_is_cached(tmp_path):
    _make_snapshot(
        tmp_path,
        "Systran/faster-whisper-base.en",
        ("config.json", "model.bin", "tokenizer.json", "vocabulary.txt"),
    )
    assert download.is_cached("base.en", tmp_path)
    assert download.is_cached("Systran/faster-whisper-base.en", tmp_path)


def test_a_snapshot_link_whose_blob_is_gone_does_not_count(tmp_path):
    folder = _make_snapshot(tmp_path, "Systran/faster-whisper-base.en")
    (folder / "blobs" / "hash-model.bin").unlink()
    if (folder / "snapshots" / "0123abcd" / "model.bin").is_symlink():
        assert not download.is_cached("base.en", tmp_path)


def test_a_weights_file_still_downloading_is_not_cached(tmp_path):
    """The hub writes <hash>.incomplete and links it into the snapshot only once whole,
    so the weights are absent from the snapshot while the vocabulary is already there."""
    folder = _make_snapshot(tmp_path, "Systran/faster-whisper-base.en", ("vocabulary.json",))
    (folder / "blobs" / "9f8e.incomplete").write_bytes(b"half")
    assert not download.is_cached("base.en", tmp_path)


def test_a_stale_incomplete_blob_beside_a_finished_model_stays_cached(tmp_path):
    """Same answer as `model list` (test_model_registry): the model loads, so the guard
    must not fire on it."""
    folder = _make_snapshot(tmp_path, "Systran/faster-whisper-base.en")
    (folder / "blobs" / "9f8e.incomplete").write_bytes(b"old")
    assert download.is_cached("base.en", tmp_path)


def test_holds_a_speech_model_is_the_one_definition(tmp_path):
    """`model list` and `is_cached` ask the same question, so they cannot disagree."""
    complete = _make_snapshot(tmp_path, "Systran/faster-whisper-base.en")
    partial = _make_snapshot(tmp_path, "Systran/faster-whisper-tiny.en", ("config.json",))
    assert download.holds_a_speech_model(complete)
    assert not download.holds_a_speech_model(partial)
    assert not download.holds_a_speech_model(tmp_path / "models--nothing--here")


def test_a_custom_hub_id_needs_a_real_file_and_no_unfinished_download(tmp_path):
    """A repo outside WHISPER_MODELS has no file list we know, so any real file will do
    unless the download was cut short; an empty snapshot never does."""
    _make_snapshot(tmp_path, "someorg/custom-repo", ("config.json",))
    assert download.is_cached("someorg/custom-repo", tmp_path)

    (tmp_path / "models--other--empty" / "snapshots" / "rev").mkdir(parents=True)
    assert not download.is_cached("other/empty", tmp_path)

    folder = _make_snapshot(tmp_path, "other/cut-short", ("config.json",))
    (folder / "blobs" / "abc.incomplete").write_bytes(b"")
    assert not download.is_cached("other/cut-short", tmp_path)


def test_a_custom_hub_id_with_only_an_unfinished_weights_blob_is_not_cached(tmp_path):
    """The tokenizer has arrived, the weights are still <hash>.incomplete."""
    folder = _make_snapshot(tmp_path, "deepdml/custom-ct2", ("config.json", "vocabulary.json"))
    (folder / "blobs" / "9f8e.incomplete").write_bytes(b"half")
    assert not download.is_cached("deepdml/custom-ct2", tmp_path)


def test_a_stale_incomplete_blob_beside_a_custom_hub_id_with_weights_stays_cached(tmp_path):
    """A revision that moved after an abandoned download leaves an old .incomplete; the
    model loads, so the guard must not fire (the language change would be refused)."""
    folder = _make_snapshot(
        tmp_path, "deepdml/custom-ct2", ("config.json", "model.bin", "vocabulary.json")
    )
    (folder / "blobs" / "9f8e.incomplete").write_bytes(b"old")
    assert download.is_cached("deepdml/custom-ct2", tmp_path)


def test_a_custom_hub_id_with_its_files_in_a_subfolder_is_cached(tmp_path):
    _make_snapshot(tmp_path, "someorg/custom-onnx", ("config.json", "onnx/model.onnx"))
    assert download.is_cached("someorg/custom-onnx", tmp_path)
    folder = _make_snapshot(tmp_path, "someorg/only-subfolder", ("sub/readme.txt",))
    assert download.is_cached("someorg/only-subfolder", tmp_path)
    (folder / "blobs" / "x.incomplete").write_bytes(b"")
    assert not download.is_cached("someorg/only-subfolder", tmp_path)


def test_a_bare_name_with_no_repo_keeps_the_trailing_segment_match(tmp_path):
    _make_snapshot(tmp_path, "someorg/custom-ct2", ("config.json",))
    assert download.is_cached("custom-ct2", tmp_path)
    (tmp_path / "models--someorg--other").mkdir()
    assert not download.is_cached("other", tmp_path)


def test_a_local_model_directory_counts_as_cached(tmp_path):
    local = tmp_path / "ct2-model"
    local.mkdir()
    assert download.is_cached(str(local), tmp_path)


def test_missing_cache_dir_is_not_an_error(tmp_path):
    assert not download.is_cached("base.en", tmp_path / "nope")


@needs_huggingface_hub
def test_hub_cache_dir_is_the_platform_default():
    """The docs claimed %LOCALAPPDATA%\\huggingface on Windows; huggingface_hub
    actually uses ~/.cache/huggingface/hub everywhere. Ask the library."""
    from huggingface_hub import constants

    assert download.hub_cache_dir() == Path(constants.HF_HUB_CACHE)


# ---- the message -------------------------------------------------------


def test_blocked_network_is_recognised():
    assert looks_like_a_blocked_network(_WINERROR_10013)


def test_an_unrelated_failure_is_not_called_a_network_problem():
    assert not looks_like_a_blocked_network(ValueError("corrupt weights file"))


def test_message_names_all_three_routes():
    msg = model_unavailable_message("base.en", _WINERROR_10013)
    assert "yazses model download base.en" in msg          # 1. do it deliberately
    assert "firewall" in msg.lower()                        # 2. unblock it
    assert "https://huggingface.co/Systran/faster-whisper-base.en" in msg  # 3. by hand
    assert str(download.hub_cache_dir()) in msg             # ...and where it goes


def test_message_carries_the_original_cause():
    """Losing the cause would make the report unactionable for anything that is
    not a firewall."""
    msg = model_unavailable_message("base.en", _WINERROR_10013)
    assert "WinError 10013" in msg


def test_message_adds_the_firewall_hint_only_when_it_fits():
    blocked = model_unavailable_message("base.en", _WINERROR_10013)
    other = model_unavailable_message("base.en", ValueError("disk full"))
    assert "blocked connection" in blocked
    assert "blocked connection" not in other
    # but the three routes are offered either way
    assert "yazses model download base.en" in other


def test_error_str_is_the_guidance():
    """`log.error("%s", exc)` has to print the advice, not a class name."""
    exc = ModelUnavailableError("base.en", _WINERROR_10013)
    assert "yazses model download base.en" in str(exc)
    assert exc.model == "base.en"


# ---- the load path -----------------------------------------------------


@needs_faster_whisper
def test_load_model_converts_a_failed_download(mocker):
    """The conversion point. _load_model tries the cache, then the network; a
    network failure has to leave as ModelUnavailableError or the daemon gets a
    huggingface_hub traceback it cannot explain."""
    from yazses.stt import faster_whisper as fw

    mocker.patch.object(
        fw, "WhisperModel", side_effect=OSError(_WINERROR_10013)
    )
    with pytest.raises(ModelUnavailableError) as caught:
        fw._load_model("base.en", "cpu", "int8")

    assert caught.value.model == "base.en"
    assert "yazses model download base.en" in str(caught.value)
    # the original is preserved for anyone debugging a non-firewall cause
    assert isinstance(caught.value.__cause__, OSError)


@needs_faster_whisper
def test_load_model_still_prefers_the_cache(mocker):
    """The cache-first behaviour must survive: a cached model loads with no
    second (network) call at all."""
    from yazses.stt import faster_whisper as fw

    sentinel = object()
    ctor = mocker.patch.object(fw, "WhisperModel", return_value=sentinel)

    assert fw._load_model("base.en", "cpu", "int8") is sentinel
    assert ctor.call_count == 1
    assert ctor.call_args.kwargs["local_files_only"] is True


@needs_faster_whisper
def test_load_model_falls_back_to_downloading(mocker):
    """A cache miss still downloads — the guard must not turn a first run into
    an error."""
    from yazses.stt import faster_whisper as fw

    sentinel = object()
    ctor = mocker.patch.object(
        fw, "WhisperModel", side_effect=[FileNotFoundError("not cached"), sentinel]
    )

    assert fw._load_model("base.en", "cpu", "int8") is sentinel
    assert ctor.call_count == 2
    assert "local_files_only" not in ctor.call_args.kwargs


def test_model_name_with_no_resolvable_url_still_gets_advice(tmp_path):
    """An unresolvable name must not drop the user off a cliff — routes 1 and 2
    still apply even when we cannot name a download URL."""
    msg = model_unavailable_message(str(tmp_path / "gone"), "boom")
    assert "yazses model download" in msg
    assert "firewall" in msg.lower()
