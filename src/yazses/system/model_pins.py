"""Which Hugging Face revision to ask for when a model is loaded by name. No network code.

A pin fixes what a *new* download takes. It must never cost an existing install a second
download or its offline start, so it is decided from what the cache already holds.
The revisions were read from ``huggingface.co/api/models/<repo>`` on 2026-12-25.
"""
from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

#: The Whisper repos of ``stt.download.WHISPER_MODELS``.
WHISPER_REVISIONS: dict[str, str] = {
    "Systran/faster-whisper-base": "ebe41f70d5b6dfa9166e2c581c45c9c0cfc57b66",
    "Systran/faster-whisper-base.en": "3d3d5dee26484f91867d81cb899cfcf72b96be6c",
    "Systran/faster-distil-whisper-large-v2": "fe9b404fc56de3f7c38606ef9ba6fd83526d05e4",
    "Systran/faster-distil-whisper-large-v3": "c3058b475261292e64a0412df1d2681c06260fab",
    "distil-whisper/distil-large-v3.5-ct2": "9793ccc07920e0f830e1dba0343efcdf0ef8c903",
    "Systran/faster-distil-whisper-medium.en": "80ddfce281f77766d8943d63109199fc8145dfa5",
    "Systran/faster-distil-whisper-small.en": "ef77d90526ccd62cde3808ee70626a01e5cf83e4",
    "Systran/faster-whisper-large-v3": "edaa852ec7e145841d8ffdb056a99866b5f0a478",
    "Systran/faster-whisper-large-v1": "b07c8d4be0be90092aa01a29c975077acb8d15c9",
    "Systran/faster-whisper-large-v2": "f0fe81560cb8b68660e564f55dd99207059c092e",
    "mobiuslabsgmbh/faster-whisper-large-v3-turbo": "0a363e9161cbc7ed1431c9597a8ceaf0c4f78fcf",
    "Systran/faster-whisper-medium": "08e178d48790749d25932bbc082711ddcfdfbc4f",
    "Systran/faster-whisper-medium.en": "a29b04bd15381511a9af671baec01072039215e3",
    "Systran/faster-whisper-small": "536b0662742c02347bc0e980a01041f333bce120",
    "Systran/faster-whisper-small.en": "d1d751a5f8271d482d14ca55d9e2deeebbae577f",
    "Systran/faster-whisper-tiny": "d90ca5fe260221311c53c58e660288d3deb8d356",
    "Systran/faster-whisper-tiny.en": "0d3d19a32d3338f10357c0889762bd8d64bbdeba",
}

MOONSHINE_REPO = "UsefulSensors/moonshine"
MOONSHINE_REVISION = "48b4e427b587bcf67797a5be706d6ddc4a298149"

ECAPA_REPO = "speechbrain/spkrec-ecapa-voxceleb"
ECAPA_REVISION = "0f99f2d0ebe89ac095bcc5903c4dd8f72b367286"
#: What ``EncoderClassifier.from_hparams`` reads from that repository.
ECAPA_FILES = (
    "hyperparams.yaml",
    "embedding_model.ckpt",
    "mean_var_norm_emb.ckpt",
    "classifier.ckpt",
    "label_encoder.txt",
)

#: Pins this project shipped before the current one, by repository, newest first. A model
#: downloaded by commit has no ``refs/main``, so this list is the only way to find it
#: again. **When a pin changes (here or in ``stt/parakeet.py``), add the old one.**
#: ``PIN_LEDGER`` in ``tests/test_model_pins.py`` fails the suite until you do.
FORMER_REVISIONS: dict[str, tuple[str, ...]] = {}


def revision_for(
    repo: str,
    revision: str,
    complete: Callable[[Path], bool],
    cache_dir: Path | None = None,
) -> str | None:
    """The commit to load, or None when only a download of the default branch is usable.

    The first complete copy in the cache wins: the pin *revision*, then each of
    :data:`FORMER_REVISIONS`, then the cached ``main`` (None, "name no revision"). With
    none, *revision*, which is what gets downloaded. *complete* says whether one
    ``snapshots/<commit>/`` directory holds the model.
    """
    from yazses.stt.download import hub_cache_dir

    folder = (hub_cache_dir() if cache_dir is None else cache_dir) / (
        "models--" + repo.replace("/", "--")
    )
    for commit in (revision, *FORMER_REVISIONS.get(repo, ())):
        if complete(folder / "snapshots" / commit):
            return commit
    try:
        main = (folder / "refs" / "main").read_text(encoding="utf-8").strip()
    except OSError:
        return revision
    if main and complete(folder / "snapshots" / main):
        return None
    return revision
