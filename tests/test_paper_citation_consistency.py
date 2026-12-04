"""Every public citation of the YazSes paper must agree with `CITATION.cff`.

`CITATION.cff` (`preferred-citation`) is the reference for the title, the first
author, the year, the arXiv identifier and, where a surface gives one, the DOI.
Each public surface under README.md, docs/ and huggingface/ that quotes the paper
with a citation is parsed and compared against it. A citation here is one of:

- a BibTeX entry that carries the arXiv identifier;
- a JSON-LD `ScholarlyArticle` node that carries it (its author is resolved);
- a prose paragraph that carries it and names the first author.

A pointer that only names the paper (a link, or a bare `arXiv:` identifier with no
author) is not a citation and is not compared.

Deliberately not compared, because they are owner decisions:

- BibTeX keys. Two keys may coexist until the owner chooses one.
- BibTeX `month` fields. A surface may add one or leave it out.

The check reads tracked files and `CITATION.cff` only. It makes no network call.
"""

from __future__ import annotations

import json
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path

import yaml

from tests.gitprobe import require_git

ROOT = Path(__file__).resolve().parent.parent
CFF = ROOT / "CITATION.cff"

#: The paper's arXiv identifier, the value every citation must carry.
ARXIV_ID = "2607.28878"

#: Public trees and files whose citations are checked.
SCOPE = ("README.md", "docs", "huggingface")

#: Surfaces that must yield at least one citation. If one stops quoting the paper
#: with a citation, change this list deliberately. Do not let the scan read nothing.
KNOWN_CITATION_SURFACES = frozenset({
    "README.md",
    "docs/hi/index.md",
    "docs/index.md",
    "docs/research/index.md",
    "docs/ru/index.md",
    "docs/zh-CN/index.md",
    "docs/llms.txt",
    "huggingface/benchmarks/README.md",
    "huggingface/organization/README.md",
    "huggingface/showcase/index.html",
    "huggingface/space-demo/README.md",
})

_ARXIV = re.compile(
    r"arXiv[:\s]\s*(\d{4}\.\d{4,5})|arxiv\.org/(?:abs|pdf|html)/(\d{4}\.\d{4,5})", re.I
)
_ARXIV_PDF = re.compile(r"arxiv\.org/pdf/", re.I)
_DOI = re.compile(r"\b10\.\d{4,9}/[^\s\"'<>{}()\[\]]+")
_JSON_LD = re.compile(r'<script type="application/ld\+json">(.*?)</script>', re.S)
_BIBTEX_HEAD = re.compile(r"@\w+\s*\{")
_BIBTEX_TITLE = re.compile(r"\btitle\s*=\s*\{((?:[^{}]|\{[^{}]*\})*)\}")
_BIBTEX_YEAR = re.compile(r"\byear\s*=\s*\{?\s*(\d{4})")
_PROSE_YEAR = re.compile(r"\((\d{4})\)")
_BLOCK_TAG = re.compile(r"</?(?:div|section|script)\b[^>]*>", re.I)
#: A prose citation names the author in citation form ("Ardebili, M." or "Ardebili. ")
#: and also carries the paper's arXiv ID or its title opening. A byline ("Author: Mohsen
#: Seyedkazemi Ardebili, <url>") or a bullet naming the maintainer has neither, so it is
#: not a citation. A citation that dropped its ID but kept the title is still caught.
_CITES_AUTHOR = re.compile(r"Ardebili\s*[,.]")
_TITLE_OPENING = re.compile(r"YazSes: An Offline", re.I)


@dataclass(frozen=True)
class Reference:
    title: str
    family: str
    given: str
    year: str
    arxiv_id: str
    doi: str | None


@dataclass(frozen=True)
class Unit:
    """One citation as written on a surface.

    `title` is set only when the format has an exact title field (BibTeX, JSON-LD);
    prose is checked by containment instead.
    """

    kind: str
    raw: str
    title: str | None
    year: str | None


def load_reference() -> Reference:
    pc = yaml.safe_load(CFF.read_text(encoding="utf-8"))["preferred-citation"]
    author = pc["authors"][0]
    arxiv = next(
        str(i["value"]) for i in pc["identifiers"] if str(i["value"]).lower().startswith("arxiv:")
    )
    doi = pc.get("doi")
    return Reference(
        title=" ".join(str(pc["title"]).split()),
        family=str(author["family-names"]),
        given=str(author["given-names"]),
        year=str(pc["year"]),
        arxiv_id=arxiv.split(":", 1)[1].strip(),
        doi=str(doi) if doi else None,
    )


def _norm(text: str) -> str:
    """Strip markup and whitespace so that a wrapped title compares equal."""
    text = re.sub(r"<(?!https?://)[^>]+>", " ", text)  # HTML tags, but not autolinks
    text = re.sub(r"(?m)^\s*>[ \t]?", " ", text)  # Markdown blockquote markers
    text = re.sub(r"[*_{}\\]", "", text)  # emphasis and BibTeX braces
    text = text.replace("&amp;", "&")
    return re.sub(r"\s+", " ", text).strip()


def _ids(raw: str) -> set[str]:
    return {a or b for a, b in _ARXIV.findall(raw)}


def _dois(raw: str) -> set[str]:
    return {d.rstrip(".,;:") for d in _DOI.findall(raw)}


def _names_author(text: str, family: str, given: str) -> bool:
    """Family name plus the given name or its initial, in either name order."""
    return family in text and (given in text or f"{given[:1]}." in text)


def _json_units(text: str) -> list[Unit]:
    units: list[Unit] = []
    for block in _JSON_LD.finditer(text):
        data = json.loads(block.group(1))
        nodes = data.get("@graph", [data]) if isinstance(data, dict) else data
        by_id = {n["@id"]: n for n in nodes if isinstance(n, dict) and "@id" in n}
        for node in nodes:
            if not isinstance(node, dict) or node.get("@type") != "ScholarlyArticle":
                continue
            names: list[str] = []
            author = node.get("author")
            if isinstance(author, dict):
                names.append(str(by_id.get(author.get("@id"), author).get("name", "")))
            raw = json.dumps(node, ensure_ascii=False) + " " + " ".join(names)
            date = node.get("datePublished")
            units.append(
                Unit("jsonld", raw, str(node.get("name", "")) or None, str(date)[:4] if date else None)
            )
    return units


def _split_bibtex(text: str) -> tuple[list[str], str]:
    """Return the BibTeX entries in `text`, and the text with them removed."""
    entries: list[str] = []
    rest: list[str] = []
    pos = 0
    for head in _BIBTEX_HEAD.finditer(text):
        if head.start() < pos:
            continue
        depth = 0
        for j in range(head.end() - 1, len(text)):
            if text[j] == "{":
                depth += 1
            elif text[j] == "}":
                depth -= 1
                if depth == 0:
                    entries.append(text[head.start() : j + 1])
                    rest.append(text[pos : head.start()])
                    pos = j + 1
                    break
    rest.append(text[pos:])
    return entries, "\n\n".join(rest)


def _bibtex_units(entries: list[str]) -> list[Unit]:
    units: list[Unit] = []
    for entry in entries:
        if ARXIV_ID not in entry and "Ardebili" not in entry:
            continue
        title = _BIBTEX_TITLE.search(entry)
        year = _BIBTEX_YEAR.search(entry)
        units.append(
            Unit(
                "bibtex",
                entry,
                " ".join(title.group(1).split()) if title else None,
                year.group(1) if year else None,
            )
        )
    return units


def _prose_units(text: str) -> list[Unit]:
    text = _BLOCK_TAG.sub("\n\n", text)
    units: list[Unit] = []
    for para in re.split(r"\n\s*\n", text):
        if _CITES_AUTHOR.search(para) and (
            ARXIV_ID in para or _TITLE_OPENING.search(_norm(para))
        ):
            year = _PROSE_YEAR.search(para)
            units.append(Unit("prose", para, None, year.group(1) if year else None))
    return units


def extract_units(text: str) -> list[Unit]:
    """Every citation of the paper in one file's text."""
    units = _json_units(text)
    text = _JSON_LD.sub("\n\n", text)
    entries, rest = _split_bibtex(text)
    units += _bibtex_units(entries)
    units += _prose_units(rest)
    return units


def citation_problems(ref: Reference, unit: Unit) -> list[str]:
    """Disagreements between one citation and the reference. Empty means it agrees."""
    problems: list[str] = []
    text = _norm(unit.raw)
    if unit.title is not None:
        if unit.title != _norm(ref.title):
            problems.append(f"title is {unit.title!r}")
    elif _norm(ref.title) not in text:
        problems.append("title is not quoted as in CITATION.cff")
    if not _names_author(text, ref.family, ref.given):
        problems.append(f"first author {ref.family}, {ref.given} is not named")
    if unit.year is not None and unit.year != ref.year:
        problems.append(f"year is {unit.year}, CITATION.cff says {ref.year}")
    ids = _ids(unit.raw)
    if ids != {ref.arxiv_id}:
        problems.append(f"arXiv IDs are {sorted(ids) or 'absent'}, expected {ref.arxiv_id}")
    if _ARXIV_PDF.search(unit.raw):
        problems.append("links to an arXiv PDF; cite the abs page")
    extra = _dois(unit.raw) - ({ref.doi} if ref.doi else set())
    if extra:
        problems.append(f"DOI {sorted(extra)} is not in CITATION.cff for this paper")
    return problems


def scan_text(ref: Reference, text: str) -> list[str]:
    """Problems across every citation in one file's text."""
    return [p for unit in extract_units(text) for p in citation_problems(ref, unit)]


def _scope_files() -> list[str]:
    require_git()
    out = subprocess.run(
        ["git", "ls-files", "--", *SCOPE], cwd=ROOT, capture_output=True, text=True, check=True
    ).stdout
    return [line for line in out.splitlines() if line]


def test_reference_is_read_from_citation_cff():
    """Guard the reference: an empty or wrong reference would make the check vacuous."""
    ref = load_reference()
    assert ref.arxiv_id == ARXIV_ID
    assert ref.title == (
        "YazSes: An Offline, Privacy-First, Cross-Platform Hold-to-Talk Voice-Dictation System"
    )
    assert (ref.family, ref.given, ref.year) == ("Seyedkazemi Ardebili", "Mohsen", "2026")


def test_every_public_citation_agrees_with_citation_cff():
    ref = load_reference()
    failures: dict[str, list[str]] = {}
    found: set[str] = set()
    for rel in _scope_files():
        text = (ROOT / rel).read_bytes().decode("utf-8", errors="ignore")
        units = extract_units(text)
        if units:
            found.add(rel)
        problems = [p for unit in units for p in citation_problems(ref, unit)]
        if problems:
            failures[rel] = problems
    assert not failures, (
        f"public citations disagree with CITATION.cff (the reference): {failures}\n\n"
        "Fix the surface to match CITATION.cff. Do not change CITATION.cff to match a surface."
    )
    missing = KNOWN_CITATION_SURFACES - found
    assert not missing, (
        f"these surfaces no longer yield a citation, so the check cannot see them: "
        f"{sorted(missing)}. Update KNOWN_CITATION_SURFACES if they were deliberately changed."
    )


# --- The comparison itself, on in-memory strings ---------------------------------

REF = Reference(
    title="YazSes: An Offline, Privacy-First, Cross-Platform Hold-to-Talk Voice-Dictation System",
    family="Seyedkazemi Ardebili",
    given="Mohsen",
    year="2026",
    arxiv_id=ARXIV_ID,
    doi=None,
)

GOOD_PROSE = (
    "> Seyedkazemi Ardebili, M. (2026). *YazSes: An Offline, Privacy-First, Cross-Platform\n"
    "> Hold-to-Talk Voice-Dictation System.* arXiv:2607.28878. <https://arxiv.org/abs/2607.28878>\n"
)

GOOD_BIBTEX = """@article{seyedkazemiardebili2026yazses,
  title   = {YazSes: An Offline, Privacy-First, Cross-Platform
             Hold-to-Talk Voice-Dictation System},
  author  = {Seyedkazemi Ardebili, Mohsen},
  journal = {arXiv preprint arXiv:2607.28878},
  year    = {2026},
  month   = jul,
  url     = {https://arxiv.org/abs/2607.28878}
}
"""


def test_a_correct_prose_citation_passes():
    assert scan_text(REF, GOOD_PROSE) == []


def test_a_correct_bibtex_passes_with_another_key_and_a_month():
    """The key and the month are owner decisions, so they are not compared."""
    other_key = GOOD_BIBTEX.replace("seyedkazemiardebili2026yazses", "seyedkazemi2026yazses")
    assert scan_text(REF, other_key) == []
    assert "month" in GOOD_BIBTEX
    assert scan_text(REF, GOOD_BIBTEX) == []


def test_a_correct_jsonld_node_passes():
    node = {
        "@graph": [
            {"@type": "Person", "@id": "https://orcid.org/x", "name": "Mohsen Seyedkazemi Ardebili"},
            {
                "@type": "ScholarlyArticle",
                "name": REF.title,
                "identifier": "arXiv:2607.28878",
                "url": "https://arxiv.org/abs/2607.28878",
                "datePublished": "2026-07-30",
                "author": {"@id": "https://orcid.org/x"},
            },
        ]
    }
    text = '<script type="application/ld+json">' + json.dumps(node) + "</script>"
    assert scan_text(REF, text) == []


def test_a_wrong_title_is_rejected_in_bibtex_and_prose():
    bad_bib = GOOD_BIBTEX.replace("Hold-to-Talk", "Push-to-Talk")
    bad_prose = GOOD_PROSE.replace("Hold-to-Talk", "Push-to-Talk")
    assert any("title" in p for p in scan_text(REF, bad_bib))
    assert any("title" in p for p in scan_text(REF, bad_prose))


def test_a_wrong_author_is_rejected():
    assert scan_text(REF, GOOD_BIBTEX.replace("Seyedkazemi Ardebili, Mohsen", "Smith, Jane"))
    assert scan_text(REF, GOOD_BIBTEX.replace("Mohsen", "Hamid"))
    assert scan_text(REF, GOOD_PROSE.replace("Seyedkazemi Ardebili", "Ardebili"))


def test_a_wrong_year_is_rejected():
    assert any("year" in p for p in scan_text(REF, GOOD_BIBTEX.replace("{2026}", "{2025}")))
    assert any("year" in p for p in scan_text(REF, GOOD_PROSE.replace("(2026)", "(2025)")))


def test_a_wrong_or_missing_arxiv_id_is_rejected():
    assert any("arXiv" in p for p in scan_text(REF, GOOD_BIBTEX.replace("2607.28878", "2607.28871")))
    assert any("arXiv" in p for p in scan_text(REF, GOOD_PROSE.replace("2607.28878", "2607.11111")))
    no_id = GOOD_PROSE.replace("arXiv:2607.28878", "").replace("https://arxiv.org/abs/2607.28878", "")
    assert any("arXiv" in p for p in scan_text(REF, no_id))


def test_a_pdf_link_is_rejected():
    text = GOOD_BIBTEX.replace("https://arxiv.org/abs/", "https://arxiv.org/pdf/")
    assert any("PDF" in p for p in scan_text(REF, text))


def test_a_doi_is_rejected_when_the_reference_has_none():
    text = GOOD_BIBTEX.replace("  url     =", "  doi     = {10.5281/zenodo.21856271},\n  url     =")
    assert any("DOI" in p for p in scan_text(REF, text))


def test_a_doi_matching_the_reference_is_accepted():
    ref = Reference(REF.title, REF.family, REF.given, REF.year, REF.arxiv_id, "10.1000/xyz123")
    text = GOOD_BIBTEX.replace("  url     =", "  doi     = {10.1000/xyz123},\n  url     =")
    assert scan_text(ref, text) == []


def test_a_pointer_without_a_citation_is_not_a_citation():
    """A link, or a bullet that names the maintainer, is a pointer and is not compared."""
    assert extract_units("See the paper, arXiv:2607.28878, for details.\n") == []
    pointer = (
        "- Paper (arXiv): https://arxiv.org/abs/2607.28878\n"
        "- Maintainer: Mohsen Seyedkazemi Ardebili (someone@example.org)\n"
    )
    assert extract_units(pointer) == []


def test_an_altered_copy_of_a_real_surface_is_rejected(tmp_path):
    """Use the real README as the base, then change its title in a temporary copy."""
    ref = load_reference()
    src = (ROOT / "README.md").read_text(encoding="utf-8")
    assert scan_text(ref, src) == []
    altered = src.replace("Hold-to-Talk Voice-Dictation System", "Push-to-Talk Voice-Dictation System")
    copy = tmp_path / "README.md"
    copy.write_text(altered, encoding="utf-8")
    assert scan_text(ref, copy.read_text(encoding="utf-8")), "an altered title was accepted"
