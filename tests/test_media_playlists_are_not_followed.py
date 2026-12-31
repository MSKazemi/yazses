"""A file that only names other files is refused, never followed.

libavformat chooses a demuxer from the contents, and HLS and ffconcat are lists of
other inputs: transcribing one read a different file. Everything here is synthetic and
local; the only network endpoint is a listener this test opens on 127.0.0.1.
"""
from __future__ import annotations

import socket
import wave

import pytest

from yazses.recimport import audio_io

pytest.importorskip("av")


def _tone(path):
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16000)
        w.writeframes(b"\x00\x20\x00\xe0" * 8000)


@pytest.fixture
def listener():
    with socket.socket() as srv:
        srv.bind(("127.0.0.1", 0))
        srv.listen()
        srv.setblocking(False)
        yield srv


def _playlists(other, url):
    hls = "#EXTM3U\n#EXT-X-TARGETDURATION:2\n#EXTINF:1.0,\n{}\n#EXT-X-ENDLIST\n"
    return {
        "other_folder.m3u8": hls.format("../other/private.wav"),
        "sibling.mp3": "ffconcat version 1.0\nfile near.wav\n",
        "remote.m3u8": hls.format(url),
        "remote.mp3": f"ffconcat version 1.0\nfile {url}\n",
    }


def test_a_playlist_is_refused_and_opens_no_connection(tmp_path, listener):
    media, other = tmp_path / "media", tmp_path / "other"
    media.mkdir()
    other.mkdir()
    _tone(other / "private.wav")
    _tone(media / "near.wav")
    url = f"http://127.0.0.1:{listener.getsockname()[1]}/x.ts"
    for name, body in _playlists(other, url).items():
        (media / name).write_text(body, encoding="utf-8")
        with pytest.raises(RuntimeError, match="Could not decode"):
            audio_io.load_audio(media / name)
    with pytest.raises(BlockingIOError):
        listener.accept()


def test_an_ordinary_recording_still_decodes(tmp_path):
    pytest.importorskip("faster_whisper")
    _tone(tmp_path / "rec.wav")
    audio, rate = audio_io.load_audio(tmp_path / "rec.wav")
    assert rate == 16000 and len(audio) == 16000


def test_a_less_common_recording_format_is_not_refused(tmp_path):
    """NIST SPHERE, the header speech corpora use: self-contained, so it stays readable."""
    pytest.importorskip("faster_whisper")
    head = (
        b"NIST_1A\n   1024\nchannel_count -i 1\nsample_rate -i 16000\n"
        b"sample_n_bytes -i 2\nsample_byte_format -s2 01\nsample_count -i 16000\n"
        b"sample_coding -s3 pcm\nend_head\n"
    )
    (tmp_path / "rec.sph").write_bytes(head.ljust(1024, b" ") + b"\x00\x20\x00\xe0" * 8000)
    audio, _ = audio_io.load_audio(tmp_path / "rec.sph")
    assert len(audio) == 16000


def test_the_ffmpeg_fallback_carries_the_same_restriction(monkeypatch):
    seen: list[list[str]] = []

    class _Done:
        stdout = b""

    monkeypatch.setattr(
        audio_io.subprocess, "run", lambda cmd, **_kw: seen.append(cmd) or _Done()
    )
    audio_io._decode_ffmpeg("rec.wav", 16000)
    (cmd,) = seen
    i = cmd.index("-format_whitelist")
    assert i < cmd.index("-i")
    allowed = set(cmd[i + 1].split(","))
    assert not allowed & {"hls", "concat", "dash", "imf", "sdp", "rtsp"}
