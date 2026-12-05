"""Pure checks for the hosted YazSes demo: upload validation, duration bounds,
transcript formatting and temp-file cleanup.

Standard library only at import time, so the Space's logic can be unit-tested on any
machine without gradio, faster-whisper or a GPU. The header probe and the bounded decode
measurement import PyAV (it ships with faster-whisper) lazily: without it the header probe
reports "length unknown" and the measurement refuses the file. `app.py` owns the model and
the UI.
"""

from __future__ import annotations

import math
import os
import wave
from pathlib import Path

#: Largest upload accepted, in bytes. 25 MB is about 13 minutes of 16 kHz mono 16-bit
#: WAV, or several times that as compressed audio, which is more than the duration cap
#: below will ever admit. It also bounds how much a single request can make the server
#: decode into memory.
MAX_FILE_BYTES = 25 * 1024 * 1024

#: Longest recording decoded, in seconds. The Space runs its decode inside a
#: `@spaces.GPU(duration=60)` slot, which includes the model load and the decode. The
#: project's own measurement of `base.en` on CPU int8 (docs/benchmarks.md, speed table)
#: is a real-time factor of about 0.28 at the median, so 60 s of audio decodes in about
#: 17 s there, leaving roughly 3.5x headroom for slower hardware inside the slot. Going
#: to 120 s would need the decode to be 2x faster than that measurement to stay safe,
#: and the Space's own hardware has not been measured, so the cap stays at 60 s.
MAX_DURATION_SECONDS = 60.0

#: A file whose container does not declare its length (a browser-recorded WebM often does
#: not) is accepted only if it is small. Like every upload, it is then measured by
#: `decoded_seconds_up_to_limit` before the model sees it, and that measurement, not this
#: size, is what holds the duration limit.
MAX_UNKNOWN_DURATION_BYTES = 512 * 1024

#: Container/codec extensions the decoder (PyAV via faster-whisper) is expected to read.
ALLOWED_EXTENSIONS = frozenset({".wav", ".flac", ".mp3", ".ogg", ".m4a", ".webm"})

#: Returned verbatim for an empty, silent or punctuation-only decode. Never replaced by
#: text the model did not produce.
NO_SPEECH_MESSAGE = "(no speech detected)"


def supported_types_text() -> str:
    """The accepted extensions as a short, user-facing list, e.g. ``FLAC, M4A, MP3``."""
    return ", ".join(sorted(ext.lstrip(".").upper() for ext in ALLOWED_EXTENSIONS))


def check_upload(path: str | os.PathLike[str] | None) -> tuple[bool, str]:
    """Decide whether *path* is a file this demo should try to decode.

    Returns ``(ok, message)``. ``message`` is empty when ``ok`` is true and a short,
    user-facing sentence otherwise. Only metadata is read; the audio is not opened.
    """
    if not path:
        return False, "Record or upload some audio first."
    file_path = Path(path)
    if not file_path.is_file():
        return False, "The upload could not be found. Please try again."
    suffix = file_path.suffix.lower()
    if suffix not in ALLOWED_EXTENSIONS:
        return False, f"That file type is not supported. Use one of: {supported_types_text()}."
    size = file_path.stat().st_size
    if size == 0:
        return False, "The uploaded file is empty."
    if size > MAX_FILE_BYTES:
        limit_mb = MAX_FILE_BYTES // (1024 * 1024)
        return False, f"That file is too large. The limit is {limit_mb} MB."
    return True, ""


def check_duration(seconds: float | None) -> tuple[bool, str]:
    """Decide whether a decoded recording is inside the duration bounds.

    Rejects missing, non-finite, non-positive and over-length values. A zero-length
    recording is treated the same as an empty upload.
    """
    if seconds is None or not isinstance(seconds, (int, float)) or not math.isfinite(seconds):
        return False, "Could not determine how long that recording is."
    if seconds <= 0:
        return False, "That recording is empty."
    if seconds > MAX_DURATION_SECONDS:
        return False, (
            f"That recording is {seconds:.0f} seconds long. This demo accepts up to "
            f"{MAX_DURATION_SECONDS:.0f} seconds; trim it and try again."
        )
    return True, ""


def wav_duration_seconds(path: str | os.PathLike[str]) -> float | None:
    """Duration of a PCM WAV file from its header, or ``None`` for any other format.

    Lets `app.py` reject an over-long WAV before the decoder touches it. Other
    containers return ``None``; `container_duration_seconds` reads their declared length
    instead, and every upload is then measured by decoding.
    """
    file_path = Path(path)
    if file_path.suffix.lower() != ".wav":
        return None
    try:
        with wave.open(str(file_path), "rb") as handle:
            rate = handle.getframerate()
            if rate <= 0:
                return None
            return handle.getnframes() / rate
    except (wave.Error, EOFError, OSError, RuntimeError):
        # A chunk claiming more bytes than the file holds makes the wave module's chunk seek
        # raise RuntimeError rather than wave.Error. Unreadable means unknown.
        return None


def container_duration_seconds(path: str | os.PathLike[str]) -> float | None:
    """The length a container *declares*, read from its header without decoding, or ``None``.

    This is the cheap first gate: it lets `app.py` refuse a FLAC, MP3, OGG, M4A or WebM
    that says it is too long without decoding any of it. The value is the file's own claim
    and may be false, so it never admits a file by itself; `check_decoded_duration` does
    that. ``None`` means the container does not say, or PyAV is not installed.
    """
    try:
        import av
    except ImportError:
        return None
    try:
        # As faster-whisper opens it: a tag that is not valid UTF-8 is not a bad recording.
        with av.open(str(path), metadata_errors="ignore") as container:
            microseconds = container.duration
    except Exception:  # noqa: BLE001 - an unreadable file is "unknown", decided by the caller
        return None
    if microseconds is None or microseconds <= 0:
        return None
    return microseconds / 1_000_000


def check_declared_duration(seconds: float | None, size_bytes: int) -> tuple[bool, str]:
    """Decide from the header alone, before any decode, whether a recording may be decoded.

    A declared length goes through `check_duration`. An undeclared one is allowed only for a
    file no larger than `MAX_UNKNOWN_DURATION_BYTES`; anything bigger is refused. Passing
    here is not enough: every file still has to pass `check_decoded_duration` before the
    model is given it.
    """
    if seconds is not None:
        return check_duration(seconds)
    if size_bytes > MAX_UNKNOWN_DURATION_BYTES:
        return False, (
            "Could not determine how long that recording is before decoding it, and the file is "
            f"too large to try. Trim it to under {MAX_DURATION_SECONDS:.0f} seconds and try again."
        )
    return True, ""


def decoded_seconds_up_to_limit(path: str | os.PathLike[str]) -> float | None:
    """Decode *path* only as far as the duration limit and return how much audio that was.

    Frames are decoded one at a time and counted, not kept, and decoding stops as soon as
    there is more than `MAX_DURATION_SECONDS` of audio. A returned value above the limit
    means "too long"; a value at or below it is all the audio the model would be given.

    The file is opened and read the way `faster_whisper.audio.decode_audio` does it:
    metadata that is not valid UTF-8 is ignored, and an invalid-data error from the decoder
    is not a failure. PyAV's frame iterator ends after raising it, for faster-whisper as
    here, so what was decoded before it is what gets measured and a damaged recording that
    faster-whisper accepts is not refused.
    Samples are counted as integers, so a clip of exactly the limit is not pushed past it
    by rounding.

    Returns ``None`` when the file cannot be read, when nothing but invalid data was found,
    when the sample rate changes part way (faster-whisper cannot decode that either), or
    when PyAV is not installed.
    """
    try:
        import av
    except ImportError:
        return None
    rate = 0
    samples = 0
    invalid = False
    try:
        with av.open(str(path), metadata_errors="ignore") as container:
            if not container.streams.audio:
                return None
            frames = iter(container.decode(audio=0))
            while True:
                try:
                    frame = next(frames)
                except StopIteration:
                    break
                except av.error.InvalidDataError:
                    invalid = True
                    continue
                if not frame.sample_rate:
                    continue
                if rate and frame.sample_rate != rate:
                    return None
                rate = frame.sample_rate
                samples += frame.samples
                if samples > MAX_DURATION_SECONDS * rate:
                    break
    except Exception:  # noqa: BLE001 - unreadable is "unknown", and the caller refuses it
        return None
    if samples:
        return samples / rate
    return None if invalid else 0.0


def check_decoded_duration(path: str | os.PathLike[str]) -> tuple[bool, str]:
    """Measure the audio in a file, without decoding past the limit, then judge it.

    Call this on every upload before the model is given the file, whatever length the header
    declares. An unreadable file is refused with the same shape of message the app uses for
    decode failures, but without the exception name.
    """
    seconds = decoded_seconds_up_to_limit(path)
    if seconds is None:
        return False, f"This file could not be read as audio. Try one of: {supported_types_text()}."
    if seconds > MAX_DURATION_SECONDS:
        # Decoding stopped here, so this is not the recording's length and is not quoted.
        return False, (
            f"That recording is longer than {MAX_DURATION_SECONDS:.0f} seconds, which is the "
            "most this demo accepts; trim it and try again."
        )
    return check_duration(seconds)


def format_transcript(segment_texts: list[str]) -> str:
    """Join decoded segment texts into the transcript shown to the user.

    Empty, whitespace-only and punctuation-only pieces (what a silent clip tends to
    yield) are dropped. If nothing remains, `NO_SPEECH_MESSAGE` is returned instead of
    an empty box, so the user can tell "nothing was heard" from "the page broke".
    """
    kept: list[str] = []
    for piece in segment_texts:
        text = (piece or "").strip()
        if any(ch.isalnum() for ch in text):
            kept.append(text)
    if not kept:
        return NO_SPEECH_MESSAGE
    return " ".join(kept)


def safe_cleanup(path: str | os.PathLike[str], temp_dir: str | os.PathLike[str]) -> bool:
    """Delete *path* only if it is a regular file strictly inside *temp_dir*.

    Both paths are resolved first, so `..` segments and symlinks that point outside the
    directory are refused. Returns ``True`` when a file was removed. The directory
    itself, anything outside it, directories and missing paths are never touched.
    """
    try:
        target = Path(path).resolve()
        root = Path(temp_dir).resolve()
    except (OSError, RuntimeError):
        return False
    if target == root or not target.is_relative_to(root):
        return False
    if not target.is_file():
        return False
    try:
        target.unlink()
    except OSError:
        return False
    return True
