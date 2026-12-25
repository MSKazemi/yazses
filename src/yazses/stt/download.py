"""Fetch the speech-to-text model deliberately, and say where it lands.

YazSes transcribes entirely offline, but the Whisper checkpoint still has to
reach the machine once. Until now that happened implicitly, inside
``WhisperModel(...)`` on the daemon's startup path — which is fine on an open
network and a crash on a locked-down one (issue #310: a personal firewall
blocked the socket and the daemon died with a raw traceback before it could say
what it wanted or why).

This module makes that step nameable:

* :func:`download_stt_model` — fetch it on purpose, with progress, from the CLI.
* :func:`whisper_model_url` — where it comes from, so a user on an air-gapped or
  firewalled box can fetch it by hand.
* :func:`hub_cache_dir` — where to put it if they do.

Nothing here downloads at import time, and the lookup helpers never import
``faster_whisper``: they have to work on the error path, where the whole problem
may be that the heavy runtime could not get what it needed.
"""

from __future__ import annotations

import os
from pathlib import Path

__all__ = [
    "WHISPER_MODELS",
    "whisper_repo_id",
    "whisper_model_url",
    "is_whisper_model",
    "is_english_only",
    "language_model_problem",
    "hub_cache_dir",
    "holds_a_speech_model",
    "is_cached",
    "whisper_revision",
    "download_stt_model",
]

# Short name → Hugging Face repo, mirroring ``faster_whisper.utils._MODELS``.
#
# Mirrored rather than imported for two reasons: this must be usable without
# loading CTranslate2, and it is a private name upstream. The mapping is NOT
# derivable from a template — `large` resolves to large-v3, the distil models
# use a different prefix, and `turbo` comes from another org entirely — so
# guessing the URL would send a user to a 404. `tests/test_stt_download.py`
# asserts this stays identical to upstream's, so drift fails the suite rather
# than the user's download.
WHISPER_MODELS: dict[str, str] = {
    "base": "Systran/faster-whisper-base",
    "base.en": "Systran/faster-whisper-base.en",
    "distil-large-v2": "Systran/faster-distil-whisper-large-v2",
    "distil-large-v3": "Systran/faster-distil-whisper-large-v3",
    "distil-large-v3.5": "distil-whisper/distil-large-v3.5-ct2",
    "distil-medium.en": "Systran/faster-distil-whisper-medium.en",
    "distil-small.en": "Systran/faster-distil-whisper-small.en",
    "large": "Systran/faster-whisper-large-v3",
    "large-v1": "Systran/faster-whisper-large-v1",
    "large-v2": "Systran/faster-whisper-large-v2",
    "large-v3": "Systran/faster-whisper-large-v3",
    "large-v3-turbo": "mobiuslabsgmbh/faster-whisper-large-v3-turbo",
    "medium": "Systran/faster-whisper-medium",
    "medium.en": "Systran/faster-whisper-medium.en",
    "small": "Systran/faster-whisper-small",
    "small.en": "Systran/faster-whisper-small.en",
    "tiny": "Systran/faster-whisper-tiny",
    "tiny.en": "Systran/faster-whisper-tiny.en",
    "turbo": "mobiuslabsgmbh/faster-whisper-large-v3-turbo",
}

_HUB = "https://huggingface.co"


def is_whisper_model(name: str) -> bool:
    """True for a name faster-whisper resolves itself (``base.en``, ``small``…).

    A hub id (``org/repo``) or a filesystem path is a valid model too, but it is
    not a *short name*, so it answers False — the caller already knows where
    those come from.
    """
    return (name or "").strip() in WHISPER_MODELS


def is_english_only(name: str) -> bool:
    """True for a faster-whisper checkpoint that can transcribe only English.

    Not a preference — such a model *cannot* decode another language. Whisper
    transliterates rather than failing, so the user gets fluent-looking nonsense
    instead of an error, which is why every surface that lets someone choose a
    language has to check this before the choice reaches the daemon.

    Answered from the cited capability table (`language/capability.py`, #515), so
    the Distil-Whisper ``large`` checkpoints — English-only by their model cards
    but named without ``.en`` — count too. A name the table does not know falls
    back to Whisper's ``.en`` naming convention.
    """
    from yazses.language.capability import find_capability

    cleaned = (name or "").strip()
    cap = find_capability("faster-whisper", cleaned)
    if cap is not None:
        return not cap.multilingual
    return cleaned.lower().endswith(".en")


def language_model_problem(model: str, language: str, engine: str = "") -> str | None:
    """Why *language* cannot work with *model* on *engine*, or None if it can.

    One implementation, deliberately: this rule started as an inline condition on
    the daemon's startup path, where it could only ever be a log line nobody was
    watching. The settings window needs the same answer *before* writing, and a
    second copy of the condition is how the two drift. It now delegates to
    `language/capability.py::check`, the cited per-engine table (#515).

    *engine* defaults to faster-whisper. Only a *cited* incompatibility is a
    problem; a custom checkpoint the table does not know is reported elsewhere as
    unverified, never refused here.

    An empty language means auto-detect, which is valid on a multilingual model
    and merely redundant on an English-only one — not a problem either way.
    """
    from yazses.language.capability import check

    support = check(engine, model, language)
    return support.reason if support.verdict == "unsupported" else None


def whisper_repo_id(name: str) -> str | None:
    """The Hugging Face repo backing *name*, or None if it can't be resolved.

    Accepts a short name or a hub id; returns None for a local path, which has
    no remote to point at.
    """
    name = (name or "").strip()
    if not name:
        return None
    if name in WHISPER_MODELS:
        return WHISPER_MODELS[name]
    # An explicit hub id passes through: exactly one "/", no path separators.
    if name.count("/") == 1 and "\\" not in name and not Path(name).exists():
        return name
    return None


def whisper_revision(name: str) -> str | None:
    """The ``revision=`` to load *name* with, or None to name none.

    None for a model with no pin, and for one already cached from the default branch
    (see :func:`yazses.system.model_pins.revision_for`).
    """
    from yazses.system.model_pins import WHISPER_REVISIONS, revision_for

    repo = whisper_repo_id(name)
    pin = WHISPER_REVISIONS.get(repo) if repo else None
    if not repo or not pin:
        return None
    return revision_for(repo, pin, _is_speech_snapshot)


def whisper_model_url(name: str) -> str | None:
    """Browser URL for *name*, for someone fetching it by hand."""
    repo = whisper_repo_id(name)
    return f"{_HUB}/{repo}" if repo else None


def hub_cache_dir() -> Path:
    """Where huggingface_hub keeps downloaded snapshots.

    Asks huggingface_hub when it is importable, so ``HF_HOME``,
    ``HF_HUB_CACHE`` and ``XDG_CACHE_HOME`` are all honoured rather than
    re-derived (and re-derived wrongly — the docs claimed
    ``%LOCALAPPDATA%\\huggingface`` on Windows, but the default is
    ``~/.cache/huggingface/hub`` on every platform).
    """
    try:
        from huggingface_hub import constants

        return Path(constants.HF_HUB_CACHE)
    except Exception:  # noqa: BLE001 — fall back to the documented default
        base = os.environ.get("HF_HOME") or os.path.join(
            os.environ.get("XDG_CACHE_HOME") or os.path.join(Path.home(), ".cache"),
            "huggingface",
        )
        return Path(base) / "hub"


def _snapshot_files(folder: Path, *, recursive: bool = False) -> list[list[Path]]:
    """The files that really exist in each ``snapshots/<revision>/`` of a hub-cache *folder*.

    ``Path.is_file`` follows the link the hub cache makes from a snapshot into
    ``blobs/``, so a link whose blob is gone is left out rather than counted.
    *recursive* also looks in subfolders, for a repo that keeps its files in one.
    """
    try:
        revisions = [r for r in (folder / "snapshots").iterdir() if r.is_dir()]
    except OSError:
        return []
    out: list[list[Path]] = []
    for revision in revisions:
        try:
            found = revision.rglob("*") if recursive else revision.iterdir()
            out.append([f for f in found if f.is_file()])
        except OSError:
            continue
    return out


def _has_unfinished_blob(folder: Path) -> bool:
    """True when huggingface_hub left a ``blobs/*.incomplete`` file in *folder*.

    The hub writes a file's bytes to ``<hash>.incomplete`` and renames it into place
    only once it is whole, so one still there is a download that stopped part-way.
    """
    try:
        return any(b.name.endswith(".incomplete") for b in (folder / "blobs").iterdir())
    except OSError:  # no blobs/ at all: nothing is in flight (Windows copies, no blobs)
        return False


def holds_a_speech_model(folder: Path) -> bool:
    """True when a snapshot in the hub-cache *folder* holds what CTranslate2 loads.

    That is the weights and the vocabulary. ``huggingface_hub`` creates
    ``snapshots/<commit>/`` before it fetches a file's bytes, so the folder being there
    says nothing about the download having finished. This is the one definition of
    "a complete Whisper download": ``is_cached``, `doctor` and `model list` all use it.
    A half-fetched file is still ``blobs/<hash>.incomplete`` and has no link in the
    snapshot, so it never counts as the weights; a stale one beside a finished model
    (left by an earlier, abandoned revision) does not unmake it.
    """
    return any(_is_speech_model({f.name for f in files}) for files in _snapshot_files(folder))


def _is_speech_model(names: set[str]) -> bool:
    return "model.bin" in names and any(n.startswith("vocabulary.") for n in names)


def _is_speech_snapshot(snapshot: Path) -> bool:
    try:
        return _is_speech_model({f.name for f in snapshot.iterdir() if f.is_file()})
    except OSError:
        return False


#: What a weights file is called, for a repo whose layout we do not know.
_WEIGHT_SUFFIXES = (".bin", ".onnx", ".safetensors", ".gguf", ".pt", ".pth", ".ckpt")


def _holds_a_usable_snapshot(folder: Path, *, whisper: bool) -> bool:
    """Whether the hub-cache *folder* holds a finished download.

    A Whisper repo must hold :func:`holds_a_speech_model`. Any other repo (a custom
    hub id) has no file list we know, so a snapshot holding a weights file counts,
    like the Whisper rule, whatever stale ``blobs/*.incomplete`` file sits beside it
    (an abandoned download of an earlier revision). Without one, the snapshot needs
    at least one real file and no ``*.incomplete`` file, the only sign left that the
    download was cut short.
    """
    if whisper:
        return holds_a_speech_model(folder)
    snapshots = _snapshot_files(folder, recursive=True)
    if any(f.name.endswith(_WEIGHT_SUFFIXES) for files in snapshots for f in files):
        return True
    return any(snapshots) and not _has_unfinished_blob(folder)


def is_cached(name: str, cache_dir: Path | None = None) -> bool:
    """True when *name* is already on disk and needs no network.

    Matches on the hub cache's ``models--org--repo`` directory name rather than
    importing faster_whisper, so `doctor` and `model list` stay fast and work
    even when the heavy runtime is unavailable. A local path is checked directly.

    A matching directory is not enough: an interrupted download leaves the directory,
    an empty ``snapshots/<revision>/`` and ``blobs/*.incomplete`` behind. For a
    Whisper repo the snapshot must hold the weights and vocabulary (see
    :func:`holds_a_speech_model`); any other repo, a weights file, or else a file and
    no unfinished blob.
    """
    name = (name or "").strip()
    if not name:
        return False
    local = Path(name).expanduser()
    if local.exists():
        return True
    cache = hub_cache_dir() if cache_dir is None else cache_dir
    if not cache.exists():
        return False
    # When the repo resolves, only that repo counts: a suffix match reported
    # `small.en` (and `large-v3`, `medium.en`...) as cached when only the
    # `distil-` checkpoint of the same suffix was. The trailing-segment match is
    # kept for a name that resolves to no repo at all.
    repo = whisper_repo_id(name)
    exact = "models--" + repo.replace("/", "--") if repo else None
    whisper = repo in WHISPER_MODELS.values()
    token = name.split("/")[-1]
    for entry in cache.iterdir():
        if exact is not None:
            matches = entry.name == exact
        else:
            matches = entry.name.startswith("models--") and entry.name.endswith(token)
        if matches and _holds_a_usable_snapshot(entry, whisper=whisper):
            return True
    return False


def download_stt_model(name: str, *, echo=print) -> Path:
    """Download the Whisper checkpoint *name* and return its local directory.

    A no-op beyond a cache check when it is already present. Raises whatever
    huggingface_hub raises on a network failure — the caller decides how to
    present that, since the CLI and the daemon want very different wording.
    """
    from faster_whisper.utils import download_model

    from yazses.system.model_pins import WHISPER_REVISIONS

    repo = whisper_repo_id(name) or name
    revision = whisper_revision(name)
    echo(f"Downloading STT model {name!r} from {_HUB}/{repo} ...")
    if revision and revision == WHISPER_REVISIONS.get(repo):
        path = Path(download_model(name, revision=revision))
    elif revision:
        # A former pin is complete in the cache: no network needed.
        path = Path(download_model(name, revision=revision, local_files_only=True))
    else:
        # A pinned repo with no revision to name is already cached from `main`:
        # asking the hub again could fetch newer files.
        path = Path(download_model(name, local_files_only=repo in WHISPER_REVISIONS))
    echo(f"Done: {path}")
    return path
