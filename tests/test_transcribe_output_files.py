"""`yazses transcribe` output: whole-file writes and subtitle captions."""
from __future__ import annotations

import errno
import os
import stat
from pathlib import Path
from types import SimpleNamespace

import pytest

from yazses.recimport import output
from yazses.recimport.render import render_transcript


def _result(assigned, *, diarized):
    return SimpleNamespace(
        assigned=assigned, diarized=diarized, speaker_names={"speaker_0": "Alice"},
    )


def test_failed_write_keeps_the_existing_transcript(tmp_path, monkeypatch):
    dest = tmp_path / "talk.txt"
    dest.write_text("corrected by hand\n", encoding="utf-8")

    def full_disk(_fd):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(output.os, "fsync", full_disk)
    with pytest.raises(OSError):
        output.write_transcript(dest, "new\n")
    assert dest.read_text(encoding="utf-8") == "corrected by hand\n"
    assert list(tmp_path.iterdir()) == [dest]


@pytest.mark.skipif(os.name != "posix", reason="POSIX permissions and symlinks")
def test_overwrite_keeps_mode_and_follows_a_symlink(tmp_path):
    real = tmp_path / "real.txt"
    real.write_text("old", encoding="utf-8")
    real.chmod(0o640)
    link = tmp_path / "talk.txt"
    link.symlink_to(real)

    output.write_transcript(link, "new")

    assert link.is_symlink()
    assert real.read_text(encoding="utf-8") == "new"
    assert stat.S_IMODE(real.stat().st_mode) == 0o640


@pytest.mark.skipif(not os.path.exists("/dev/null") or os.name != "posix", reason="POSIX")
def test_a_device_is_written_not_replaced():
    output.write_transcript("/dev/null", "text")
    assert not os.path.isfile("/dev/null")


def test_uncovered_word_stays_in_the_speakers_caption():
    assigned = [
        ("speaker_0", 0.0, 0.5, "I"),
        ("speaker_0", 0.5, 0.9, "saw"),
        (None, 1.0, 1.1, "a"),
        ("speaker_0", 1.2, 1.6, "bird"),
    ]
    srt = render_transcript(_result(assigned, diarized=True), "srt")
    assert "Alice: I saw a bird" in srt
    assert srt.count("-->") == 1


@pytest.mark.parametrize("noise", [".", "…", "[BLANK_AUDIO]"])
def test_noise_only_words_make_no_caption(noise):
    result = _result([("", 0.0, 1.0, noise)], diarized=False)
    assert render_transcript(result, "srt") == ""
    assert render_transcript(result, "vtt") == "WEBVTT\n"


def test_a_refused_rename_still_writes_the_transcript(tmp_path, monkeypatch):
    """Windows refuses to rename over a file another program holds open."""
    dest = tmp_path / "talk.srt"
    dest.write_text("old", encoding="utf-8")

    def held_open(_src, _dst):
        raise PermissionError(13, "Access is denied")

    monkeypatch.setattr(output.os, "replace", held_open)
    output.write_transcript(dest, "new")
    assert dest.read_text(encoding="utf-8") == "new"
    assert list(tmp_path.iterdir()) == [dest]


@pytest.mark.skipif(not os.path.exists("/dev/fd") or os.name != "posix", reason="POSIX")
def test_a_redirected_stream_is_written_not_replaced(tmp_path):
    real = tmp_path / "redirected.txt"
    with real.open("w", encoding="utf-8") as fh:
        inode = real.stat().st_ino
        output.write_transcript(f"/dev/fd/{fh.fileno()}", "text")
    assert real.stat().st_ino == inode
    assert real.read_text(encoding="utf-8") == "text"


@pytest.mark.skipif(not os.path.exists("/dev/fd") or os.name != "posix", reason="POSIX")
def test_a_dev_fd_target_the_system_will_not_reopen_is_written_through_the_descriptor(
    tmp_path, monkeypatch
):
    """FreeBSD's fdescfs answers the truncating open of /dev/fd/N with EOPNOTSUPP."""
    real_write_text = Path.write_text

    def refuse(self, *args, **kwargs):
        if str(self).startswith("/dev/fd/"):
            raise OSError(errno.EOPNOTSUPP, "Operation not supported", str(self))
        return real_write_text(self, *args, **kwargs)

    monkeypatch.setattr(Path, "write_text", refuse)
    real = tmp_path / "redirected.txt"
    with real.open("w", encoding="utf-8") as fh:
        output.write_transcript(f"/dev/fd/{fh.fileno()}", "text")
    assert real.read_text(encoding="utf-8") == "text"
