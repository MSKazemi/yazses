"""BibTeX parse + fuzzy citation resolve + format (pure) — ADR-v2-071.

Parse a local ``.bib``, match a spoken "author year" query to an entry, and format it. Pure and
deterministic; an embedding index for large libraries is deferred.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

_ENTRY = re.compile(r"@\w+\s*\{\s*([^,\s]+)\s*,(.*?)\n\s*\}", re.DOTALL)
_FIELD = re.compile(r"(\w+)\s*=\s*(?:\{(.*?)\}|\"(.*?)\")", re.DOTALL)
_YEAR = re.compile(r"\b(1[89]\d{2}|20\d{2})\b")
_WORD = re.compile(r"[A-Za-z]+")


@dataclass(frozen=True)
class Entry:
    """A bibliography entry: citation ``key``, ``authors`` string, ``year``, ``title``."""
    key: str
    authors: str = ""
    year: str = ""
    title: str = ""


def parse_bibtex(text: str):
    """Parse a BibTeX string into a list of :class:`Entry`. Pure (covers common entries)."""
    entries = []
    for key, body in _ENTRY.findall(text or ""):
        fields = {}
        for name, braced, quoted in _FIELD.findall(body):
            fields[name.lower()] = (braced or quoted).strip()
        entries.append(Entry(
            key=key.strip(),
            authors=fields.get("author", ""),
            year=fields.get("year", ""),
            title=fields.get("title", ""),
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


def _surnames(authors: str):
    # "Vaswani, Ashish and Shazeer, Noam" → {"vaswani", "shazeer"}; also handles "Ashish Vaswani".
    out = set()
    for chunk in re.split(r"\s+and\s+", authors or ""):
        chunk = chunk.strip()
        if not chunk:
            continue
        surname = chunk.split(",")[0].strip() if "," in chunk else chunk.split()[-1]
        for w in _WORD.findall(surname.lower()):
            out.add(w)
    return out


def _family_name(author: str) -> str:
    """One author's family name, particles included ("van der Berg"). Pure.

    "Family, Given" keeps everything before the comma. "Given Family" follows BibTeX: the
    family name starts at the first lowercase word, else it is the last word.
    """
    if "," in author:
        return author.split(",")[0].strip()
    words = author.split()
    start = next((i for i, w in enumerate(words[:-1]) if w[0].islower()), len(words) - 1)
    return " ".join(words[start:])


def resolve_citation(query: str, entries):
    """Return the entry best matching a spoken "author year" query, or ``None``. Pure."""
    q = (query or "").lower()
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
        if q_words & {w.lower() for w in _WORD.findall(e.title)}:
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
    people = [a for a in re.split(r"\s+and\s+", entry.authors) if a.strip()]
    lead = (_family_name(people[0].strip()) if people else "") or entry.key
    who = f"{lead} et al." if len(people) > 1 else lead
    # "plain" is accepted and prints what it always printed (the APA form) until its own
    # format is decided; see CHANGELOG.
    return f"{who} ({entry.year})"
