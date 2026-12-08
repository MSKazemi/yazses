"""The MCP `transcribe` tool must label speakers the way `yazses transcribe` does."""
from __future__ import annotations

from yazses.config import Config
from yazses.mcp.server import transcribe_tool
from yazses.recimport import pipeline
from yazses.recimport.align import Utterance


def _call(monkeypatch, **fields):
    defaults = {"utterances": [], "assigned": [], "language": "en",
                "diarized": False, "speaker_names": {}}
    result = pipeline.TranscriptResult(**{**defaults, **fields})
    monkeypatch.setattr(pipeline, "transcribe_file", lambda *a, **k: result)
    return transcribe_tool(Config()).run(path="talk.wav")


def test_names_are_shown_and_unattributed_words_have_no_label(monkeypatch):
    out = _call(
        monkeypatch,
        text="so hello",
        utterances=[Utterance("", 0.0, 0.5, "So"), Utterance("SPEAKER_00", 1.0, 2.0, "Hello")],
        diarized=True,
        speaker_names={"SPEAKER_00": "Ada"},
    )
    assert out == "So\nAda: Hello"


def test_a_failed_labelling_is_said(monkeypatch):
    out = _call(monkeypatch, text="Hello there.", diarization_error="out of memory")
    first, rest = out.split("\n", 1)
    assert "speaker labelling failed" in first and "out of memory" in first
    assert rest == "Hello there."


def test_an_ordinary_transcript_is_returned_as_is(monkeypatch):
    assert _call(monkeypatch, text="Hello there.") == "Hello there."
