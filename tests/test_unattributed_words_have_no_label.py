"""Words no speaker turn covers must not be written with an empty label."""
from __future__ import annotations

from types import SimpleNamespace

from yazses.recimport.render import render_transcript


def _result(*utterances):
    return SimpleNamespace(
        diarized=True,
        speaker_names={"s0": "Alice"},
        utterances=[SimpleNamespace(speaker=s, text=t) for s, t in utterances],
        text="",
    )


def test_txt_writes_only_the_words():
    result = _result(("", "So"), ("s0", "hello"))
    assert render_transcript(result, "txt") == "So\nAlice: hello\n"


def test_markdown_keeps_them_out_of_the_previous_speakers_paragraph():
    result = _result(("s0", "hello"), ("", "So"), ("", "then"))
    assert render_transcript(result, "md") == "**Alice:** hello\n\nSo then\n"


def test_markdown_ends_their_paragraph_before_the_next_speaker():
    result = _result(("", "So"), ("s0", "hello"))
    assert render_transcript(result, "md") == "So\n\n**Alice:** hello\n"


def test_markdown_does_not_open_with_a_blank_line():
    assert render_transcript(_result(("", "So")), "md") == "So\n"
