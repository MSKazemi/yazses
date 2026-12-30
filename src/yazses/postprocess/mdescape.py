"""Make untrusted text inert when written into a Markdown file (pure).

Meeting minutes and transcripts are built from what was said and from what a model
returned, so anyone audible in the room can influence them. Written verbatim, such a
string can open a heading, carry raw HTML, or embed a remote image that is fetched the
moment the file is previewed.

The escaping is deliberately narrow: a backslash is added only where the character
would otherwise mean something, so names, ``file.py``, ``a < b``, ``array[0]`` and
``snake_case`` stay as they were in the file itself. A bare URL is left alone: a viewer
may make it clickable, but does not fetch it on its own.
"""
from __future__ import annotations

import re

# A backslash that would escape the next character (ours included), or end the string
# and so escape whatever the writer puts after it.
_BACKSLASH = re.compile(r"\\(?=[!-/:-@\[-`{-~]|$)")
# Raw HTML, comments and <autolinks>. "a < b" and "x <= y" are not tags.
_TAG = re.compile(r"<(?=[A-Za-z/!?])")
# The only ways "]" can complete a link, an image or a link definition.
_LINK = re.compile(r"\](?=[(\[:])")
# Image and wiki-style embed openers ("![[...]]").
_EMBED = re.compile(r"!(?=\[\[)")

_BLOCK_START = re.compile(
    r"#{1,6}(?=\s|$)"            # heading
    r"|>"                        # quote
    r"|[-+*](?=\s|$)"            # list item
    r"|```|~~~"                  # code fence
    r"|(?:=+|-+)\s*$"            # setext heading underline
    r"|(?:[-*_]\s*){3,}$"        # thematic break
    r"|(?=[|:\- ]*-)[|:\-][|:\- ]*$"  # table delimiter row
)
_ORDERED = re.compile(r"(\d{1,9})([.)])(?=\s|$)")


def escape_inline(text: str) -> str:
    """Escape *text* for use in the middle of a line. Line breaks become spaces."""
    line = " ".join(part.strip() for part in str(text).splitlines() if part.strip())
    line = _BACKSLASH.sub(r"\\\\", line)
    line = _TAG.sub(r"\\<", line)
    line = _LINK.sub(r"\\]", line)
    return _EMBED.sub(r"\\!", line)


def escape_line(text: str) -> str:
    """Escape *text* that begins a line or list item. The result is one line."""
    line = escape_inline(text).lstrip()  # leading indentation would make a code block
    if ordered := _ORDERED.match(line):
        return f"{ordered[1]}\\{line[ordered.end(1):]}"
    return f"\\{line}" if _BLOCK_START.match(line) else line


def escape_block(text: str) -> str:
    """Escape multi-line *text*, keeping its line and paragraph breaks."""
    return "\n".join(escape_line(line) for line in str(text).splitlines())
