"""Refuse to write a command's output over YazSes's own files.

``-o``/``--out`` overwrites whatever file it names, which is what a shell redirect does
and is left alone. The exception is a destination that holds YazSes's settings or data:
losing those to a mistyped path is not something the user asked for.

Only files YazSes itself writes are refused. Another file the user keeps inside the config
or data directory is theirs, and a report or result written there stays writable.
"""

from __future__ import annotations

import os
from collections.abc import Iterable
from pathlib import Path

#: Names YazSes writes in its config or data directory, at any depth.
_STORE_NAMES = frozenset({
    "acronyms.json", "biosignal_calibration.json", "biosignal_ledger.json",
    "cliphistory.json", "config.toml", "corpus.db", "corpus.db-shm", "corpus.db-wal",
    "corpus.lock",    "corpus.key", "daemon_replacements.json", "facegesture_baseline.json",
    "facegesture_levels.json", "few_shots.toml", "gaze_calibration.json",
    "gaze_calibration.previous.json", "live.jsonl", "live-transcript.md", "macros.toml",
    "meeting.json", "outline.json", "portal_remote_desktop_token", "scratch.jsonl",
    "shown_notices.json", "srscap.json", "style-rules.toml", "transcript.json",
    "transcript.md", "transcript.txt","vocabulary.txt", "voiceprint.enc", "wordgoal.json",
})

#: Data-directory folders whose every existing file belongs to YazSes. ``meetings`` is not
#: one: transcribing a meeting's audio writes a new sidecar beside it.
_STORE_DIRS = ("clips", "diarization", "packs", "participants", "tts")


def _same(a: Path, b: Path) -> bool:
    """Whether two paths name one file, existing or not."""
    try:
        return os.path.samefile(a, b)
    except OSError:
        return os.path.normcase(os.path.realpath(a)) == os.path.normcase(os.path.realpath(b))


def _inside(target: Path, root: Path) -> bool:
    return any(_same(parent, root) for parent in target.parents)


def refusal(
    target: Path | str,
    *,
    config_file: Path,
    data_dir: Path,
    inputs: Iterable[Path | str] = (),
) -> str | None:
    """Why *target* must not be written, as a sentence for the user, or ``None``."""
    target = Path(target)
    for source in inputs:
        if _same(target, Path(source)):
            return f"Refusing to write the output over the input file {source}."

    real = Path(os.path.realpath(target))
    config_dir = Path(config_file).parent
    data_dir = Path(data_dir)
    own = _same(real, Path(config_file)) or (
        real.name.lower() in _STORE_NAMES
        and (_inside(real, config_dir) or _inside(real, data_dir))
    ) or (
        # os.path, not Path.is_file: that raises on an unsearchable folder before 3.14,
        # and the caller's own write reports that as a message.
        os.path.isfile(real) and any(_inside(real, data_dir / name) for name in _STORE_DIRS)
    )
    if own:
        return f"Refusing to write over {target}: YazSes keeps its settings or data there."
    return None
