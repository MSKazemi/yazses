"""Audio-file decoding to 16 kHz mono float32 (ADR-v2-125).

Primary path reuses ``faster_whisper.decode_audio`` (PyAV), which is already a
transitive dependency of the STT stack YazSes ships — so mp3/m4a/aac/opus/mp4/ogg/
flac/wav all decode and resample with **no new dependency** (research §3). A system
``ffmpeg`` subprocess is a fallback for the rare files where PyAV's decode loop stalls.
"""
from __future__ import annotations

import logging
import os
import shutil
import subprocess

import numpy as np

log = logging.getLogger(__name__)

# The demuxers a recording may be read with: formats that carry their own audio.
# libavformat picks a demuxer from the file's *contents*, and some of them (``hls``,
# ``concat``, ``dash``, ``imf``, ``sdp``) are lists of other places to read from, so a
# file that only names another file would have that file's speech transcribed.
# An allowlist, so that a demuxer nobody has looked at is refused rather than followed.
_SELF_CONTAINED_FORMATS = (
    "aa,aac,aax,ac3,aiff,amr,ape,asf,au,avi,caf,dsf,dss,dts,dtshd,eac3,flac,flv,gsm,"
    "latm,loas,matroska,webm,mlp,mov,mp4,m4a,mp3,mpc,mpc8,mpeg,mpegts,mxf,nut,ogg,oma,"
    "rm,tak,truehd,tta,voc,w64,wav,wv,xwma,"
    "act,dv,gxf,iff,lxf,nistsphere,qcp,shn,sox,swf,wtv"
)


def load_audio(path, sample_rate: int = 16000):
    """Decode any common audio file to ``(mono float32 ndarray, sample_rate)``.

    Raises ``FileNotFoundError`` if the path is missing and ``RuntimeError`` if no
    decoder can read it (neither PyAV nor a system ffmpeg).
    """
    path = str(path)
    # The docstring promised this and nothing checked, so a path that does not exist
    # fell through to the decode-failure branch and was reported as "probably not an
    # audio or video file, or it is truncated" -- every cause wrong, and each one
    # sends the reader to inspect the file's contents rather than its name. Only
    # reachable programmatically (the CLI rejects a missing path at argument
    # parsing); found through the MCP server, where an agent hits it directly.
    #
    # `is_file` rather than `exists`: a directory is present, and calling it missing
    # would just be a different wrong cause. It falls through to the decoder, which
    # reports that it cannot be read.
    if not os.path.exists(path):
        raise FileNotFoundError(f"No such file: {path}")
    try:
        audio = _decode_pyav(path, sample_rate)
        return np.asarray(audio, dtype="float32"), sample_rate
    except Exception as exc:
        if shutil.which("ffmpeg"):
            log.warning("PyAV decode failed for %s (%s); falling back to ffmpeg.", path, exc)
            try:
                return _decode_ffmpeg(path, sample_rate), sample_rate
            except Exception as ffmpeg_exc:
                # The fallback was unguarded, so the docstring's promise held only when
                # ffmpeg was *missing*. When both decoders failed -- the ordinary case
                # for a file that is not audio -- a raw CalledProcessError escaped and
                # the user was shown the whole ffmpeg argv:
                #
                #   Transcription failed: Command '['ffmpeg', '-nostdin', '-threads',
                #   '0', '-i', '/…/notes.docx', '-f', 'f32le', …]' returned non-zero
                #   exit status 183.
                #
                # which says nothing about what is wrong or what to do about it.
                raise RuntimeError(
                    f"Could not decode {path!r} as audio. Neither PyAV nor ffmpeg could "
                    "read it, so it is probably not an audio or video file, or it is "
                    "truncated. Any format ffmpeg reads works: wav, mp3, m4a, flac, ogg, "
                    "opus, mp4, mkv. Playlists (m3u8, ffconcat) are not followed."
                ) from ffmpeg_exc
        raise RuntimeError(
            f"Could not decode {path!r}: {exc}. Install ffmpeg for broader format support."
        ) from exc


def local_media_url(path) -> str:
    """``path`` as an explicit libavformat ``file:`` URL, so it is only ever a local file.

    Both decoders hand the name to libavformat (PyAV's ``av.open`` and the ``ffmpeg``
    CLI alike), and libavformat does not take a bare string as a filename: a prefix
    before the first ``:`` is looked up as a *protocol*. A relative name such as
    ``concat:a.wav|b.wav`` or ``subfile,,start,0,end,0,,:x`` is therefore read as an
    instruction -- it opens other files than the one named -- and a network protocol
    prefix would make a decoder of a "local file" open a connection, which the offline
    rule (AGENTS.md rule 1, ADR-019) forbids. An ordinary recording named
    ``Interview:1.mp3`` fails outright ("Protocol not found") for the same reason.

    ``load_audio`` has already checked that ``path`` exists on disk, so the bytes the
    user meant are always a local file; this makes libavformat agree. The ``file:``
    protocol strips exactly that prefix and treats the remainder literally. The path is
    made absolute so a bare ``-`` is never mistaken for standard input.
    Pure: no I/O.
    """
    return "file:" + os.path.abspath(os.fspath(path))


def _decode_pyav(path, sample_rate):
    """Decode via faster-whisper's bundled PyAV helper (import-location tolerant)."""
    try:
        from faster_whisper import decode_audio
    except ImportError:
        from faster_whisper.audio import decode_audio
    url = local_media_url(path)
    _require_self_contained(url)
    return decode_audio(url, sampling_rate=sample_rate)


def _require_self_contained(url):
    """Raise unless *url* is a recording itself, not a playlist naming other inputs.

    ``decode_audio`` takes no demuxer options, so the check is a separate open.
    """
    import av

    options = {"format_whitelist": _SELF_CONTAINED_FORMATS}
    with av.open(url, mode="r", metadata_errors="ignore", options=options):
        pass


def _decode_ffmpeg(path, sample_rate):
    """Decode via a system ffmpeg subprocess to raw f32le mono."""
    cmd = [
        "ffmpeg", "-nostdin", "-threads", "0",
        "-format_whitelist", _SELF_CONTAINED_FORMATS, "-i", local_media_url(path),
        "-f", "f32le", "-ac", "1", "-ar", str(sample_rate), "-",
    ]
    # stdin closed: `mcp-server` may have a thread blocked reading its own.
    proc = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, check=True)
    return np.frombuffer(proc.stdout, dtype="float32").copy()


# Peak amplitude below which a recording carries nothing a microphone produced.
# A muted input, a device that was never opened, or capture stolen by another
# application all write exact digital zero; a working microphone's noise floor is
# orders of magnitude above this even in a quiet room. Set low deliberately: this
# exists to catch "there is no audio here at all", not to judge quiet speech.
SIGNAL_FLOOR = 1e-4


def carries_no_signal(audio, floor: float = SIGNAL_FLOOR) -> bool:
    """True when *audio* holds no signal at all -- a failed capture, not quiet speech.

    Measured on the **peak**, not the mean. The daemon's silence gate averages,
    which is right for a hold-to-talk burst that is nearly all speech, and wrong
    for a file: an hour of interview with sparse talking averages to almost
    nothing, so a mean-based gate would call a real recording silent.

    This is a statement about the input, which is why it is worth making. Whisper
    answers silence with a confident hallucination -- two seconds of digital
    silence decodes to "You", with a start and an end time -- so the empty
    transcript check cannot see it, and no threshold on the *output* separates a
    hallucinated word from a real one.
    """
    import numpy as np

    if audio is None or getattr(audio, "size", 0) == 0:
        return True
    return float(np.abs(audio).max()) < floor


def holds_no_speech(
    audio, sample_rate: int = 16000, *, threshold: float | None = None
) -> bool | None:
    """True when a speech detector finds no speech anywhere. None when unavailable.

    The companion to :func:`carries_no_signal`, and the case that one deliberately
    cannot answer. A peak test asks *"was anything recorded at all"*, so it catches
    a muted input and nothing else -- a quiet room is thirty times its floor. But
    the hallucination it exists to flag does not need digital silence: four seconds
    of faint room hiss (peak 0.0036) decodes to the single confident word **"You"**,
    written to the sidecar with no warning attached. Measured here 2026-08-20.

    So this asks the other question -- *"is any of it speech"* -- with a detector
    rather than a threshold, because no amplitude separates a quiet talker from a
    noisy empty room. It is Silero, which ``faster-whisper`` already ships as a
    bundled 1.2 MB ONNX asset: nothing is downloaded and nothing leaves the machine
    (ADR-011).

    Deliberately a **detector, not a filter**. Passing ``vad_filter=True`` into the
    decode would also stop the hallucination, and it re-segments the audio: measured
    on six LibriSpeech clips it changed the transcript of two, one of them for the
    worse ("There were the only persons" -> "that were the only persons"). Real
    speech must decode exactly as it does today; only the *warning* changes.

    ``threshold`` is Silero's speech-probability cut; ``None`` keeps the library default
    (0.5), which is what file transcription and ``verify`` have always used. A lower
    value finds speech more readily (see :mod:`yazses.audio.speech_presence`).

    Returns ``None`` when the detector cannot run, so the caller keeps today's
    behaviour rather than inventing a verdict. Costs ~0.06 s on a 19 s file and
    ~14 s on an hour -- a rounding error against decoding the same hour.
    """
    if audio is None or getattr(audio, "size", 0) == 0:
        return True
    if sample_rate != 16000:
        # Silero is a 16 kHz model and the callers all decode to 16 kHz. Anything
        # else is a caller bug, and guessing on resampled audio would be worse
        # than declining to answer.
        return None
    try:
        from faster_whisper.vad import VadOptions, get_speech_timestamps

        options = VadOptions() if threshold is None else VadOptions(threshold=threshold)
        return not get_speech_timestamps(audio, options)
    except Exception:  # pragma: no cover - depends on the installed faster-whisper
        return None
