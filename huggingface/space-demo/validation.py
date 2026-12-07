"""Checks for the hosted YazSes demo: upload validation, container identification,
duration bounds, decoding, transcript formatting and temp-file cleanup.

Standard library only at import time, so the Space's logic can be unit-tested on any
machine without gradio, faster-whisper or a GPU. The header probe, the bounded decode
measurement and the decode itself import PyAV and numpy (both ship with faster-whisper)
lazily: without PyAV the header probe reports "length unknown" and the measurement refuses
the file. `app.py` owns the model and the UI.

An upload is opened as media in one place only, `_open_upload`, and never with FFmpeg's
format guessing: some of the formats FFmpeg can guess are lists that name other files or
network addresses, whatever the upload is called. Two other places read an upload without
FFmpeg: `container_demuxer` reads its leading bytes to identify it, and the standard library
`wave` module reads the header of a `.wav` file (`wav_duration_seconds`). `container_demuxer` picks a demuxer for a
single-file audio container from the file's own bytes, and anything else is not opened.
"""

from __future__ import annotations

import gc
import math
import os
import wave
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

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

#: The only FFmpeg demuxers an upload is ever opened with, one per advertised container
#: (WAV, FLAC, MP3, OGG, M4A, WebM), each with the options it is opened with. A demuxer
#: belongs here only if it reads nothing but the file it is given. The MP4 family can point
#: a track at another file (a "data reference"); FFmpeg leaves that off by default, and it
#: is switched off here by name so a changed default cannot turn it on.
DEMUXER_OPTIONS: dict[str, dict[str, str]] = {
    "wav": {},
    "flac": {},
    "mp3": {},
    "ogg": {},
    "mov": {"enable_drefs": "0", "use_absolute_path": "0"},
    "matroska": {},
}

#: The sample rate the model takes, as `faster_whisper.audio.decode_audio` produces it.
MODEL_SAMPLE_RATE = 16000

#: How far into a file (or past its ID3 tag) MPEG audio frames are looked for.
_MPEG_SEARCH_BYTES = 64 * 1024

# MPEG audio bit rates in kbit/s for header indexes 1 to 14, by (is MPEG-1, layer).
_MPEG_BITRATES = {
    (True, 1): (32, 64, 96, 128, 160, 192, 224, 256, 288, 320, 352, 384, 416, 448),
    (True, 2): (32, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320, 384),
    (True, 3): (32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320),
    (False, 1): (32, 48, 56, 64, 80, 96, 112, 128, 144, 160, 176, 192, 224, 256),
    (False, 2): (8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160),
    (False, 3): (8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160),
}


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


def _mpeg_frame(header: bytes) -> tuple[int, tuple[int, int]] | None:
    """``(frame length, stream kind)`` for an MPEG audio frame header, else ``None``.

    The kind is the version, layer and sample rate, which stay the same from one frame of a
    stream to the next.
    """
    if len(header) < 4 or header[0] != 0xFF or header[1] & 0xE0 != 0xE0:
        return None
    version = header[1] >> 3 & 3  # 3: MPEG-1, 2: MPEG-2, 0: MPEG-2.5, 1: reserved
    layer = 4 - (header[1] >> 1 & 3)  # 4 here means the reserved value
    bitrate_index = header[2] >> 4
    rate_index = header[2] >> 2 & 3
    if version == 1 or layer == 4 or bitrate_index in (0, 15) or rate_index == 3:
        return None
    first = version == 3
    bitrate = _MPEG_BITRATES[(first, layer)][bitrate_index - 1] * 1000
    rate = (44100, 48000, 32000)[rate_index] >> {3: 0, 2: 1, 0: 2}[version]
    padding = header[2] >> 1 & 1
    if layer == 1:
        length = (12 * bitrate // rate + padding) * 4
    else:
        length = (72 if layer == 3 and not first else 144) * bitrate // rate + padding
    return length, (header[1] & 0xFE, rate_index)


def _has_mpeg_frames(data: bytes, *, anywhere: bool) -> bool:
    """Whether two MPEG audio frames of one stream follow each other in *data*.

    With ``anywhere`` false the first of them has to be at the very start.
    """
    start = 0 if data[:1] == b"\xff" else (data.find(b"\xff") if anywhere else -1)
    while start >= 0:
        frame = _mpeg_frame(data[start : start + 4])
        if frame is not None:
            after = start + frame[0]
            following = _mpeg_frame(data[after : after + 4])
            if following is not None and following[1] == frame[1]:
                return True
        start = data.find(b"\xff", start + 1) if anywhere else -1
    return False


def _is_wave(head: bytes) -> bool:
    return head[:4] in (b"RIFF", b"RIFX", b"RF64", b"BW64") and head[8:12] == b"WAVE"


def container_demuxer(path: str | os.PathLike[str]) -> str | None:
    """The key of `DEMUXER_OPTIONS` for what *path* contains, or ``None`` to refuse it.

    The file's own bytes decide, so a recording saved under the wrong one of the accepted
    extensions still works. Deny by default: only the signatures below are recognised. The
    one use of the name is that a file called ``.mp3`` may have other bytes in front of its
    first MPEG frame, as a recording cut out of a stream does.
    """
    try:
        with open(path, "rb") as handle:
            head = handle.read(_MPEG_SEARCH_BYTES)
            tagged = False
            offset = 0
            # ID3v2 tags (several may be stacked) sit in front of MP3 and some FLAC and OGG
            # files, and can be larger than what was read, so each is stepped over.
            for _ in range(8):
                if len(head) < 10 or head[:3] != b"ID3" or any(b & 0x80 for b in head[6:10]):
                    break
                size = head[6] << 21 | head[7] << 14 | head[8] << 7 | head[9]
                offset += 10 + size + (10 if head[5] & 0x10 else 0)
                handle.seek(offset)
                head = handle.read(_MPEG_SEARCH_BYTES)
                tagged = True
    except OSError:
        return None
    if head.startswith(b"fLaC"):
        return "flac"
    if head.startswith(b"OggS"):
        return "ogg"
    if _is_wave(head):
        return "wav"
    if head[4:8] == b"ftyp":
        return "mov"
    if head.startswith(b"\x1a\x45\xdf\xa3"):
        return "matroska"
    if _has_mpeg_frames(head, anywhere=tagged or Path(path).suffix.lower() == ".mp3"):
        return "mp3"
    return None


def _unreadable_message() -> str:
    return f"This file could not be read as audio. Try one of: {supported_types_text()}."


def check_container(path: str | os.PathLike[str]) -> tuple[bool, str]:
    """Refuse, before anything opens it as media, a file that is not an accepted container."""
    if container_demuxer(path) is None:
        return False, _unreadable_message()
    return True, ""


def _refuse_other_files(url: str, flags: int, options: dict[str, str]) -> Any:
    """What FFmpeg is given in place of its own file and network access."""
    raise PermissionError("an upload may not open anything else")


@contextmanager
def _open_upload(av: Any, path: str | os.PathLike[str]) -> Iterator[Any]:
    """Open an upload for decoding. The only place in this Space that does.

    The demuxer is named, so FFmpeg does not guess one; the file is handed over already
    open; and any attempt by the demuxer to open something else is refused.
    """
    demuxer = container_demuxer(path)
    if demuxer is None:
        raise ValueError("not an accepted audio container")
    with (
        open(path, "rb") as handle,
        av.open(
            handle,
            mode="r",
            format=demuxer,
            options=dict(DEMUXER_OPTIONS[demuxer]),
            io_open=_refuse_other_files,
            # As faster-whisper opens it: a tag that is not valid UTF-8 is not a bad recording.
            metadata_errors="ignore",
        ) as container,
    ):
        yield container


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
        with _open_upload(av, path) as container:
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

    The file is opened and read the way `decode_upload` does it, which follows
    `faster_whisper.audio.decode_audio`: metadata that is not valid UTF-8 is ignored, and an
    invalid-data error from the decoder is not a failure. PyAV's frame iterator ends after
    raising it, there as here, so what was decoded before it is what gets measured and a
    damaged recording that can be transcribed is not refused.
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
        with _open_upload(av, path) as container:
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
        return False, _unreadable_message()
    if seconds > MAX_DURATION_SECONDS:
        # Decoding stopped here, so this is not the recording's length and is not quoted.
        return False, (
            f"That recording is longer than {MAX_DURATION_SECONDS:.0f} seconds, which is the "
            "most this demo accepts; trim it and try again."
        )
    return check_duration(seconds)


def decode_upload(path: str | os.PathLike[str]) -> Any:
    """The waveform the model is given: mono float32 at `MODEL_SAMPLE_RATE`.

    This takes the place of handing faster-whisper the path, because it would open the file
    itself and let FFmpeg guess the format. The steps are those of
    `faster_whisper.audio.decode_audio` (1.2.1), so the samples are the same. Call it only
    after `check_decoded_duration` has accepted the file: it decodes all of it.
    """
    import av
    import numpy as np

    resampler = av.AudioResampler(format="s16", layout="mono", rate=MODEL_SAMPLE_RATE)
    fifo = av.AudioFifo()
    pieces: list[Any] = []

    def resample(frame: Any) -> None:
        pieces.extend(out.to_ndarray().reshape(-1) for out in resampler.resample(frame))

    with _open_upload(av, path) as container:
        frames = iter(container.decode(audio=0))
        while True:
            try:
                frame = next(frames)
            except StopIteration:
                break
            except av.error.InvalidDataError:
                continue
            frame.pts = None  # Ignore timestamp check.
            fifo.write(frame)
            if fifo.samples >= 500_000:
                resample(fifo.read())
        if fifo.samples > 0:
            resample(fifo.read())
        resample(None)  # flush
    resampler = None  # drops the last reference, as `del` did
    gc.collect()  # faster-whisper does this to free the resampler (its issue 390)
    if not pieces:
        return np.zeros(0, dtype=np.float32)
    return np.concatenate(pieces).astype(np.float32) / 32768.0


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
