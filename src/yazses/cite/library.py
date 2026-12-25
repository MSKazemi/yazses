"""BibTeX parse + fuzzy citation resolve + format (pure) — ADR-v2-071.

Parse a local ``.bib``, match a spoken "author year" query to an entry, and format it. Pure and
deterministic; an embedding index for large libraries is deferred.
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

_START = re.compile(r"@(\w+)\s*([{(])")
_NEXT_ENTRY = re.compile(r"^[ \t]*@\w+\s*[{(]", re.MULTILINE)
_NAME = re.compile(r"[\s,]*([\w-]+)\s*=\s*")
_BARE = re.compile(r"[^,#]*")
_YEAR = re.compile(r"\b(1[89]\d{2}|20\d{2})\b")
_WORD = re.compile(r"[^\W\d_]+")
_AND = re.compile(r"\s+and\s+")
# LaTeX accent command -> combining character: {\\"u} and \\c{c} become one letter.
_ACCENTS = {
    "'": "\u0301", "`": "\u0300", "^": "\u0302", '"': "\u0308", "~": "\u0303",
    "=": "\u0304", ".": "\u0307", "c": "\u0327", "v": "\u030c", "u": "\u0306",
    "H": "\u030b", "r": "\u030a", "k": "\u0328",
}
_ACCENT = re.compile(
    r"""\\(?:(['`^"~=.])\s*|([cvuHrk])(?:\s+|(?=\{)))\{?\\?([A-Za-z])\}?"""
)

# LaTeX commands that are a letter of their own: S{\o}rensen, Wei{\ss}.
_LETTERS = {
    "o": "ø", "O": "Ø", "l": "ł", "L": "Ł", "ss": "ß", "ae": "æ", "AE": "Æ",
    "oe": "œ", "OE": "Œ", "aa": "å", "AA": "Å", "i": "i", "j": "j",
}
_LETTER = re.compile(r"\\(ss|ae|AE|oe|OE|aa|AA|[oOlLij])(?![A-Za-z])(?:\{\}|\s+)?")
# Letters that do not decompose, mapped to what is likely to be dictated.
_ASCII = str.maketrans({"ø": "o", "ł": "l", "æ": "ae", "œ": "oe"})


@dataclass(frozen=True)
class Entry:
    """A bibliography entry: citation ``key``, ``authors`` string, ``year``, ``title``."""
    key: str
    authors: str = ""
    year: str = ""
    title: str = ""


def _closing(text: str, pos: int, close: str) -> int:
    """Index of the *close* that ends the group whose body starts at *pos*, or -1.

    Braces nest. A quote or parenthesis closes only outside any inner brace, and a
    backslash escapes the next character.
    """
    depth = 0
    i = pos
    while i < len(text):
        ch = text[i]
        if ch == "\\":
            i += 2
            continue
        if ch == close and depth == 0:
            return i
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
        i += 1
    return -1


def _fields(body: str, macros: dict[str, str] | None = None) -> dict:
    """``name = value`` pairs: braced, quoted or bare (``year = 2017``) values.

    A bare word naming one of *macros* (``@string``) stands for that macro's value.
    """
    macros = macros or {}
    fields: dict[str, str] = {}
    pos = 0
    while pos < len(body):
        m = _NAME.match(body, pos)
        if m is None:
            comma = body.find(",", pos)
            if comma < 0:
                break
            pos = comma + 1
            continue
        pos = m.end()
        parts = []
        while True:
            opener = body[pos : pos + 1]
            if opener in ("{", '"'):
                end = _closing(body, pos + 1, "}" if opener == "{" else '"')
                if end < 0:
                    end = len(body)
                parts.append(body[pos + 1 : end])
                pos = end + 1
            else:
                bare = _BARE.match(body, pos)
                assert bare is not None  # the pattern also matches the empty string
                word = bare.group().strip()
                parts.append(macros.get(word.lower(), word))
                pos = bare.end()
            join = re.compile(r"\s*#\s*").match(body, pos)
            if join is None:
                break
            pos = join.end()
        fields[m.group(1).lower()] = "".join(parts).strip()
    return fields


def _plain(value: str) -> str:
    """A field value without LaTeX markup: accents applied, braces removed."""
    value = _ACCENT.sub(lambda m: m.group(3) + _ACCENTS[m.group(1) or m.group(2)], value)
    value = _LETTER.sub(lambda m: _LETTERS[m.group(1)], value)
    value = re.sub(r"(?<!\\)~", " ", value)  # a tie is a space: van~der~Berg
    value = re.sub(r"\\([&%$#_])", r"\1", value).replace("{", "").replace("}", "")
    return unicodedata.normalize("NFC", " ".join(value.split()))


def _plain_authors(value: str) -> str:
    """:func:`_plain` for an author list.

    A name wholly in braces (``{World Health Organization}``) is one literal name, so it
    keeps one pair of braces for the name functions to recognise.
    """
    names, depth, last = [], 0, 0
    for m in re.finditer(r"[{}]|\s+and\s+", value):
        if m.group() == "{":
            depth += 1
        elif m.group() == "}":
            depth -= 1
        elif depth == 0:
            names.append(value[last : m.start()])
            last = m.end()
    names.append(value[last:])
    out = []
    for name in names:
        name = name.strip()
        literal = name.startswith("{") and _closing(name, 1, "}") == len(name) - 1
        out.append(f"{{{_plain(name)}}}" if literal else _plain(name))
    return " and ".join(out)


def parse_bibtex(text: str):
    """Parse a BibTeX string into a list of :class:`Entry`. Pure (covers common entries)."""
    text = text or ""
    entries = []
    pos = 0
    macros: dict[str, str] = {}
    while (start := _START.search(text, pos)) is not None:
        body_at = start.end()
        close = "}" if start.group(2) == "{" else ")"
        end = _closing(text, body_at, close)
        if end < 0:
            # Never closed: it ends where the next entry starts, so the rest still parse.
            following = _NEXT_ENTRY.search(text, body_at)
            end = following.start() if following else len(text)
            pos = end
        else:
            pos = end + 1
        kind = start.group(1).lower()
        if kind == "string":
            macros.update(_fields(text[body_at:end], macros))
        if kind in ("comment", "string", "preamble"):
            continue
        key, comma, rest = text[body_at:end].partition(",")
        key = key.strip()
        if not comma or not key or any(c.isspace() for c in key):
            continue
        fields = _fields(rest, macros)
        entries.append(Entry(
            key=key,
            authors=_plain_authors(fields.get("author", "")),
            year=_plain(fields.get("year", "")),
            title=_plain(fields.get("title", "")),
        ))
    return entries


CITATION_STYLES = ("latex", "plain", "apa")


def decode_bibtex(raw: bytes) -> str:
    """Decode a ``.bib`` file: UTF-8 first, then Latin-1 as the documented fallback.

    Latin-1 maps every byte, so this never fails. A file in another encoding (cp1252
    quotes, say) can therefore show odd characters in a title, but it is still read and
    the citation key and author resolve.
    """
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw.decode("latin-1")


def _fold(text: str) -> str:
    """Caseless and accent-free, so a dictated "muller" finds "Müller"."""
    decomposed = unicodedata.normalize("NFKD", text.casefold())
    return "".join(c for c in decomposed if not unicodedata.combining(c)).translate(_ASCII)


def _surnames(authors: str):
    # "Vaswani, Ashish and Shazeer, Noam" → {"vaswani", "shazeer"}; also handles "Ashish Vaswani".
    out = set()
    for chunk in _people(authors):
        if chunk.startswith("{") or "," in chunk:
            surname = chunk if chunk.startswith("{") else chunk.split(",")[0]
        else:
            surname = chunk.split()[-1]
        out.update(_WORD.findall(_fold(surname)))
    return out


def _people(authors: str) -> list[str]:
    """The names in an author list; a braced literal name is never split."""
    held: list[str] = []

    def hold(m: re.Match) -> str:
        held.append(m.group())
        return f"\x00{len(held) - 1}\x00"

    masked = re.sub(r"\{[^{}]*\}", hold, authors or "")
    return [
        re.sub("\x00(\\d+)\x00", lambda m: held[int(m.group(1))], name).strip()
        for name in _AND.split(masked)
        if name.strip()
    ]


def _family_name(author: str) -> str:
    """One author's family name, particles included ("van der Berg"). Pure.

    "Family, Given" keeps everything before the comma. "Given Family" follows BibTeX: the
    family name starts at the first lowercase word, else it is the last word.
    """
    if author.startswith("{"):
        return author.strip("{}")
    if "," in author:
        return author.split(",")[0].strip()
    words = author.split()
    start = next((i for i, w in enumerate(words[:-1]) if w[0].islower()), len(words) - 1)
    return " ".join(words[start:])


def resolve_citation(query: str, entries):
    """Return the entry best matching a spoken "author year" query, or ``None``. Pure."""
    q = _fold(query or "")
    q_year_match = _YEAR.search(q)
    q_year = q_year_match.group(1) if q_year_match else ""
    q_words = {w for w in _WORD.findall(q) if w not in ("cite", "citation", "reference")}

    best, best_score = None, 0
    for e in entries:
        score = 0
        surnames = _surnames(e.authors)
        if surnames & q_words:
            score += 2
        if q_year and e.year == q_year:
            score += 2
        # a title word match is a weak tiebreak
        if q_words & set(_WORD.findall(_fold(e.title))):
            score += 1
        if score > best_score:
            best, best_score = e, score
    return best if best_score >= 2 else None


def format_citation(entry: Entry, style: str = "latex") -> str:
    """Format an :class:`Entry` as ``latex``, ``plain`` or ``apa``. Pure.

    ``latex`` is ``\\cite{key}``. ``apa`` is ``Vaswani et al. (2017)``. ``plain`` currently
    prints exactly the same as ``apa``: its own format is undecided, so it is not a separate
    style yet. An unknown style raises ``ValueError`` rather than falling through.
    """
    if style not in CITATION_STYLES:
        raise ValueError(
            f"unknown citation style {style!r}; valid styles: {', '.join(CITATION_STYLES)}"
        )
    if style == "latex":
        return f"\\cite{{{entry.key}}}"
    # Count people, not surname words: "van der Berg, Jan" is one author.
    people = _people(entry.authors)
    lead = (_family_name(people[0]) if people else "") or entry.key
    who = f"{lead} et al." if len(people) > 1 else lead
    # "plain" is accepted and prints what it always printed (the APA form) until its own
    # format is decided; see CHANGELOG.
    return f"{who} ({entry.year})"
