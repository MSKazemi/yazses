"""Transcript- and model-derived text must not become Markdown structure (#803)."""
from __future__ import annotations

import json
import re

import pytest

from yazses.diarize.labels import SpeakerLabelMap, render_attributed_markdown
from yazses.meeting import store
from yazses.meeting.notes import ActionItem, Minutes, SpeakerNote, render_minutes_md
from yazses.postprocess.mdescape import escape_block, escape_inline, escape_line
from yazses.recimport.render import render_transcript

IMG = "![x](http://example.invalid/p.png)"


@pytest.mark.parametrize("text", [
    "Dr. O'Brien-Smith (ops) said: ship v2.0!",
    "edit src/yazses/config.py, set snake_case = True; a < b and x <= y",
    "array[0], C# and F#, #1018, 50% & rising, C:\\Users\\ada",
    "-5 degrees, *really* good, `pytest -k x`",
    "版本 v2.0，文件 test.py",
])
def test_ordinary_text_is_unchanged(text):
    assert escape_line(text) == text


@pytest.mark.parametrize("text, expected", [
    ("## Decisions", "\\## Decisions"),
    ("    # indented", "\\# indented"),
    ("> quoted", "\\> quoted"),
    ("- item", "\\- item"),
    ("1. item", "1\\. item"),
    ("---", "\\---"),
    ("===", "\\==="),
    ("```", "\\```"),
    ("|---|---|", "\\|---|---|"),
    ("<img src=x>", "\\<img src=x>"),
    ("<!-- hide", "\\<!-- hide"),
    ("[a](http://h)", "[a\\](http://h)"),
    ("[a]: http://h", "[a\\]: http://h"),
    ("[a][b]", "[a\\][b]"),
    ("![[http://h]]", "\\![[http://h]]"),
    ("\\<b>", "\\\\\\<b>"),
    ("end\\", "end\\\\"),
])
def test_markup_is_escaped(text, expected):
    assert escape_line(text) == expected


def test_line_breaks():
    assert escape_inline("a\r\n## b\n\nc") == "a ## b c"
    assert escape_block("a\n\n## b") == "a\n\n\\## b"


def _assert_inert(md: str) -> None:
    assert not re.search(r"(?<!\\)\](?=[(\[:])", md)
    assert not re.search(r"(?<!\\)<(?=[A-Za-z/!?])", md)


def test_minutes_add_no_headings_links_or_html():
    bad = f"ok\n## Injected\n<img src=http://example.invalid/a> {IMG}"
    md = render_minutes_md(Minutes(
        summary=bad,
        decisions=[bad],
        action_items=[ActionItem(bad, bad)],
        per_speaker=[SpeakerNote(bad, [bad])],
    ))
    _assert_inert(md)
    assert [ln for ln in md.splitlines() if ln.startswith("#")] == [
        "# Meeting minutes", "## Summary", "## Decisions", "## Action items", "## Per speaker",
    ]


def test_attributed_turns_are_escaped():
    labels = SpeakerLabelMap()
    labels.rename("speaker_0", "<b>Eve")
    md = render_attributed_markdown(
        [("speaker_0", f"hi\n# Injected {IMG}"), ("", "# also")], labels,
    )
    _assert_inert(md)
    assert not any(ln.startswith("#") for ln in md.splitlines())


def test_undiarized_md_is_escaped_and_other_formats_are_not():
    view = store._ResultView(
        text="# <b>hi</b>", utterances=[], assigned=[], language="en",
        diarized=False, speaker_names={},
    )
    assert render_transcript(view, "md") == "\\# \\<b>hi\\</b>\n"
    assert render_transcript(view, "txt") == "# <b>hi</b>\n"
    assert json.loads(render_transcript(view, "json"))["text"] == "# <b>hi</b>"


def test_live_markdown_line_is_escaped():
    assert store.live_markdown_line({"text": "# no"}) == "\\# no"
    assert store.live_markdown_line({"text": f"a\n# b {IMG}", "t": 5}) == (
        "[00:05] a # b ![x\\](http://example.invalid/p.png)"
    )


def test_summary_fence_cannot_be_closed_from_inside(tmp_path):
    path = store.write_summary(tmp_path, ["Speakers: x", "```", "# Injected"])
    body = path.read_text(encoding="utf-8").splitlines()
    assert body[0] == "````text"
    assert body[-1] == "````"
