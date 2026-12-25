"""The MCP `transcribe` tool treats its caller as untrusted input."""
from __future__ import annotations

import os

import pytest

from yazses.config import Config
from yazses.mcp.protocol import handle
from yazses.mcp.server import transcribe_tool
from yazses.recimport import pipeline


def _result(**fields):
    defaults = {"text": "Hello there.", "utterances": [], "assigned": [], "language": "en",
                "diarized": False, "speaker_names": {}}
    return pipeline.TranscriptResult(**{**defaults, **fields})


def _call(path):
    request = {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
               "params": {"name": "transcribe", "arguments": {"path": path}}}
    return handle(request, (transcribe_tool(Config()),))["result"]


def _decoder(monkeypatch):
    seen: list[str] = []

    def fake(path, *args, **kwargs):
        seen.append(path)
        return _result()

    monkeypatch.setattr(pipeline, "transcribe_file", fake)
    return seen


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="needs a FIFO")
def test_a_named_pipe_is_refused_before_it_is_opened(monkeypatch, tmp_path):
    seen = _decoder(monkeypatch)
    fifo = tmp_path / "talk.wav"
    os.mkfifo(fifo)

    out = _call(str(fifo))

    assert out["isError"] is True and seen == []


@pytest.mark.skipif(not os.path.exists("/dev/urandom"), reason="needs a device file")
def test_an_endless_device_is_refused(monkeypatch):
    seen = _decoder(monkeypatch)

    out = _call("/dev/urandom")

    assert out["isError"] is True and seen == []


def test_a_regular_file_reaches_the_decoder(monkeypatch, tmp_path):
    seen = _decoder(monkeypatch)
    wav = tmp_path / "talk.wav"
    wav.write_bytes(b"RIFF")

    assert _call(str(wav))["content"][0]["text"] == "Hello there."
    assert seen == [str(wav)]


def test_a_diarizer_error_holding_a_path_stays_off_the_wire(monkeypatch):
    error = "[Errno 13] Permission denied: '/home/someone/.cache/hf/token'"
    monkeypatch.setattr(
        pipeline, "transcribe_file", lambda *a, **k: _result(diarization_error=error)
    )

    text = _call("talk.wav")["content"][0]["text"]

    assert "speaker labelling failed" in text
    assert "/home/someone" not in text and "token" not in text
    assert text.endswith("Hello there.")
