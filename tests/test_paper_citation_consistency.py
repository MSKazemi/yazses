"""Every public citation of the YazSes paper must agree with `CITATION.cff`.

`CITATION.cff` (`preferred-citation`) is the reference for the title, the first
author, the year, the arXiv identifier, the landing page and, where a surface gives
one, the DOI.

`EXPECTED` lists, for each public surface that cites the paper today, which citations
it holds and how many. A citation that is altered so far that it is no longer
recognised changes a count and fails. Adding, removing or restyling a citation on a
listed surface means changing `EXPECTED` (or `PROSE`) deliberately.

- BibTeX entries and JSON-LD `ScholarlyArticle` nodes are checked in every scanned
  file. One is the paper's if it carries the arXiv identifier or the paper's title.
  Entries and nodes for other works, the software included, are ignored.
- Prose citations are matched exactly against the forms in `PROSE`. A prose citation
  must start its own block (paragraph, list item or HTML container), which is how its
  first author is checked. Prose in a new form, or on an unlisted surface, is not
  recognised until it is added here.
- The landing page must be the one in `CITATION.cff`: a BibTeX `url`, when present;
  a JSON-LD node's `url` and `@id`, of which at least one must be present; and every
  HTML `href` or Markdown inline link target in a prose citation's block.
- Anywhere in a scanned file, the paper's title must be complete once it is started,
  and the paper's arXiv PDF must not be linked.

A pointer that only names the paper (a link, or a bare `arXiv:` identifier) is not a
citation. BibTeX keys and `month` fields are owner decisions and are not compared.

The check reads tracked text files and `CITATION.cff` only. It makes no network call.
"""

from __future__ import annotations

import json
import re
import subprocess
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass, replace
from html.parser import HTMLParser
from pathlib import Path

import pytest
import yaml

from tests.gitprobe import require_git

ROOT = Path(__file__).resolve().parent.parent
CFF = ROOT / "CITATION.cff"

#: The paper's arXiv identifier, the value every citation must carry.
ARXIV_ID = "2607.28878"

#: Public trees and files that are scanned, and the suffixes read from them.
SCOPE = ("README.md", "docs", "huggingface")
TEXT_SUFFIXES = (
    ".bib", ".cff", ".html", ".json", ".md", ".py", ".tex", ".txt", ".yaml", ".yml",
)

#: The citations each surface must hold: kind -> exact number.
EXPECTED: dict[str, dict[str, int]] = {
    "README.md": {"apa": 1, "bibtex": 1},
    "docs/hi/index.md": {"apa": 1, "bibtex": 1},
    "docs/index.md": {"jsonld": 1},
    "docs/llms.txt": {"quoted": 1},
    "docs/research/index.md": {"bibtex": 1},
    "docs/ru/index.md": {"apa": 1, "bibtex": 1},
    "docs/zh-CN/index.md": {"apa": 1},
    "huggingface/benchmarks/README.md": {"bibtex": 1},
    "huggingface/organization/README.md": {"labelled": 1},
    "huggingface/showcase/index.html": {"card": 1},
    "huggingface/space-demo/README.md": {"bibtex": 1},
}

#: The prose forms in use, after markup is removed. Every value comes from CITATION.cff.
PROSE = {
    "apa": "{family}, {initial}. ({year}). {title}. arXiv:{arxiv_id}. <{url}>",
    "quoted": '{given} {family}. "{title}." arXiv:{arxiv_id} ({year}). {url}',
    "labelled": "Paper: {title}, by {given} {family}. arXiv:{arxiv_id}. {url}",
    "card": "The paper {title}, by {given} {family}. arXiv:{arxiv_id}. {url}",
}

#: Text that can only be the start of the paper's title.
_TITLE_ANCHOR = "YazSes: An Offline, Privacy-First"

_ARXIV = re.compile(
    r"(?:arXiv[:\s]\s*|arxiv\.org/(?:abs|pdf|html)/)(\d{4}\.\d{4,5})(?!\d)", re.I
)
_PAPER_PDF = re.compile(r"arxiv\.org/pdf/" + re.escape(ARXIV_ID), re.I)
_DOI = re.compile(r"\b10\.\d{4,9}/[^\s\"'<>{}()\[\]]+")
#: The target of an HTML `href` or of a Markdown inline link.
_LINK_TARGET = re.compile(r"""\bhref\s*=\s*["']?([^"'\s>]+)|\]\(\s*<?([^)\s>]+)""", re.I)
_BIBTEX_HEAD = re.compile(r"@\w+\s*\{")
_BIBTEX_FIELD = re.compile(r",\s*([A-Za-z]+)\s*=\s*")
_BLOCK_BREAK = re.compile(
    r"\n[ \t>]*\n"  # blank line, also inside a blockquote
    r"|\n(?=[ \t>]*(?:[-*+]|\d{1,3}\.)[ \t])"  # next list item
    r"|</?(?:blockquote|div|li|ol|script|section|ul)\b[^<>]*>",
    re.I,
)
_LIST_MARKER = re.compile(r"^[ \t>]*(?:[-*+]|\d{1,3}\.)[ \t]+")
_INLINE_TAG = re.compile(r"</?(?:a|b|cite|em|i|span|strong)\b[^<>]*>")
_OTHER_TAG = re.compile(r"<(?!https?://)/?[A-Za-z!][^<>]*>")  # not autolinks


@dataclass(frozen=True)
class Reference:
    title: str
    family: str
    given: str
    year: str
    arxiv_id: str
    url: str
    doi: str | None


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
        url=str(pc["url"]),
        doi=str(doi) if doi else None,
    )


def _norm(text: str) -> str:
    """Remove markup and collapse whitespace, so that wrapped text compares equal."""
    text = _OTHER_TAG.sub(" ", _INLINE_TAG.sub("", text))
    text = re.sub(r"(?m)^[ \t]*>[ \t]?", " ", text)  # Markdown blockquote markers
    text = re.sub(r"[*_{}\\]", "", text)  # emphasis and BibTeX braces
    return " ".join(text.split())


def _ids(raw: str) -> set[str]:
    return set(_ARXIV.findall(raw))


def _identifier_problems(ref: Reference, raw: str, ids: set[str]) -> list[str]:
    problems: list[str] = []
    if ids != {ref.arxiv_id}:
        problems.append(f"arXiv IDs are {sorted(ids) or 'absent'}, expected {ref.arxiv_id}")
    dois = {d.rstrip(".,;:") for d in _DOI.findall(raw)}
    extra = dois - ({ref.doi} if ref.doi else set())
    if extra:
        problems.append(f"DOI {sorted(extra)} is not in CITATION.cff for this paper")
    return problems


# --- BibTeX ----------------------------------------------------------------------


def _closing_brace(text: str, start: int) -> int | None:
    """Index of the brace that closes the one at `start`."""
    depth = 0
    for i in range(start, len(text)):
        if text[i] == "{":
            depth += 1
        elif text[i] == "}":
            depth -= 1
            if depth == 0:
                return i
    return None


def _bibtex_entries(text: str) -> Iterator[str]:
    for head in _BIBTEX_HEAD.finditer(text):
        end = _closing_brace(text, head.end() - 1)
        if end is not None:
            yield text[head.start() : end + 1]


def _bibtex_fields(entry: str) -> dict[str, str]:
    body = entry[entry.index("{") + 1 : -1]
    fields: dict[str, str] = {}
    pos = 0
    for match in _BIBTEX_FIELD.finditer(body):
        start = match.end()
        if match.start() < pos or start >= len(body):
            continue  # inside the previous value, or no value
        if body[start] == "{":
            end = _closing_brace(body, start)
            if end is None:
                continue
            value, pos = body[start + 1 : end], end + 1
        elif body[start] == '"':
            end = body.find('"', start + 1)
            if end < 0:
                continue
            value, pos = body[start + 1 : end], end + 1
        else:
            value = re.split(r"[,\n]", body[start:], maxsplit=1)[0]
            pos = start + len(value)
        fields[match.group(1).lower()] = " ".join(value.split())
    return fields


def _bibtex_problems(ref: Reference, text: str) -> Iterator[list[str]]:
    """One list of problems for each BibTeX entry of the paper."""
    for entry in _bibtex_entries(text):
        fields = _bibtex_fields(entry)
        title = _norm(fields.get("title", ""))
        eprint = re.search(r"\d{4}\.\d{4,5}", fields.get("eprint", ""))
        ids = _ids(entry) | ({eprint.group()} if eprint else set())
        if ref.arxiv_id not in ids and not title.startswith(_TITLE_ANCHOR):
            continue
        problems = _identifier_problems(ref, entry, ids)
        if "url" in fields and fields["url"] != ref.url:
            problems.append(f"url is {fields['url']!r}, CITATION.cff says {ref.url}")
        if title != ref.title:
            problems.append(f"title is {title!r}")
        first = re.split(r"\s+and\s+", fields.get("author", ""))[0]
        accepted = (f"{ref.family}, {ref.given}", f"{ref.family}, {ref.given[0]}.")
        if _norm(first) not in accepted and first != f"{ref.given} {{{ref.family}}}":
            problems.append(f"first author is {first!r}, expected {accepted[0]!r}")
        if fields.get("year") != ref.year:
            problems.append(f"year is {fields.get('year')!r}, CITATION.cff says {ref.year}")
        yield problems


# --- JSON-LD ---------------------------------------------------------------------


class _StopReading(Exception):
    """Raised by `_JsonLdReader` once it needs no more input."""


class _JsonLdReader(HTMLParser):
    """Reads the JSON-LD script element that the input starts with, if it is one."""

    def __init__(self) -> None:
        super().__init__()
        self.content: str | None = None  # set only when the element is closed
        self._chunks: list[str] | None = None  # a list while inside the element

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        mime = (dict(attrs).get("type") or "").strip().lower()
        if tag != "script" or mime != "application/ld+json":
            raise _StopReading
        self._chunks = []

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        raise _StopReading  # no content

    def handle_data(self, data: str) -> None:
        if self._chunks is not None:
            self._chunks.append(data)

    def handle_endtag(self, tag: str) -> None:
        if self._chunks is not None and tag == "script":
            self.content = "".join(self._chunks)
        raise _StopReading


def _jsonld_blocks(text: str) -> Iterator[str]:
    """The content of each closed JSON-LD script element in `text`.

    The parser is started at each `<script`, not at the top of the file, so that a
    `<script>` or `<!--` that Markdown only mentions cannot hide a later block.
    """
    start = text.find("<")
    while start >= 0:
        resume = start + 1
        if text[resume : resume + len("script")].lower() == "script":
            reader = _JsonLdReader()
            try:
                reader.feed(text[start:])
            except _StopReading:
                pass
            if reader.content is not None:
                yield reader.content
                resume = start + len(reader.get_starttag_text() or "") + len(reader.content)
        start = text.find("<", resume)


def _dicts(value: object) -> Iterator[dict]:
    if isinstance(value, dict):
        yield value
        value = list(value.values())
    if isinstance(value, list):
        for item in value:
            yield from _dicts(item)


def _jsonld_problems(ref: Reference, text: str) -> Iterator[list[str]]:
    """One list of problems for each JSON-LD article node of the paper."""
    for block in _jsonld_blocks(text):
        nodes = list(_dicts(json.loads(block)))
        by_id = {n["@id"]: n for n in nodes if "@id" in n and len(n) > 1}
        for node in nodes:
            if "ScholarlyArticle" not in str(node.get("@type")):
                continue
            identity = json.dumps(
                [node.get(k) for k in ("@id", "url", "identifier", "sameAs", "doi")]
            )
            name = " ".join(str(node.get("name") or node.get("headline", "")).split())
            if ref.arxiv_id not in identity and not name.startswith(_TITLE_ANCHOR):
                continue
            problems = _identifier_problems(ref, identity, _ids(identity))
            pages = {k: node[k] for k in ("@id", "url") if k in node}
            if not pages or any(page != ref.url for page in pages.values()):
                problems.append(f"url/@id are {pages or 'absent'}, CITATION.cff says {ref.url}")
            if name != ref.title or node.get("headline", ref.title) != ref.title:
                problems.append(f"title is {name!r}, headline {node.get('headline')!r}")
            author = node.get("author")
            if isinstance(author, list):
                author = author[0] if author else None
            if isinstance(author, dict):
                author = by_id.get(author.get("@id"), author)
            else:
                author = {}
            if author.get("name") != f"{ref.given} {ref.family}" and (
                author.get("familyName"),
                author.get("givenName"),
            ) != (ref.family, ref.given):
                problems.append(f"first author is {author.get('name')!r}")
            year = str(node.get("datePublished", ""))[:4]
            if year != ref.year:
                problems.append(f"year is {year!r}, CITATION.cff says {ref.year}")
            yield problems


# --- Prose -----------------------------------------------------------------------


def _prose_problems(ref: Reference, text: str) -> Iterator[tuple[str, list[str]]]:
    """(style, problems) for each block that opens with one of the `PROSE` forms."""
    forms = {
        style: re.compile(
            re.escape(
                form.format(
                    family=ref.family,
                    given=ref.given,
                    initial=ref.given[0],
                    year=ref.year,
                    title=ref.title,
                    arxiv_id=ref.arxiv_id,
                    url=ref.url,
                )
            )
            + r"(?![\w/])"
        )
        for style, form in PROSE.items()
    }
    for block in _BLOCK_BREAK.split(text):
        plain = _norm(_LIST_MARKER.sub("", block.strip("\n")))
        for style, pattern in forms.items():
            if pattern.match(plain):
                # The raw block is checked too: a link target is not part of the text.
                problems = _identifier_problems(ref, block, _ids(block))
                targets = {a or b for a, b in _LINK_TARGET.findall(block)}
                if wrong := sorted(targets - {ref.url}):
                    problems.append(f"link target {wrong} is not {ref.url}")
                yield style, problems


# --- One surface -----------------------------------------------------------------


def surface_problems(ref: Reference, rel: str, text: str) -> list[str]:
    """Everything wrong with the citations in the text of the file `rel`."""
    units = [("bibtex", p) for p in _bibtex_problems(ref, text)]
    units += [("jsonld", p) for p in _jsonld_problems(ref, text)]
    units += _prose_problems(ref, text)
    problems = [f"{kind}: {p}" for kind, found in units for p in found]

    plain = _norm(text)
    for match in re.finditer(re.escape(_TITLE_ANCHOR), plain):
        if not plain.startswith(ref.title, match.start()):
            quoted = plain[match.start() : match.start() + len(ref.title)]
            problems.append(f"title is not as in CITATION.cff: {quoted!r}")
    if _PAPER_PDF.search(text):
        problems.append("links to the arXiv PDF; cite the abs page")

    if rel in EXPECTED:
        found = Counter(kind for kind, _ in units)
        expected = Counter(EXPECTED[rel])
        if found != expected:
            problems.append(
                f"recognised citations are {dict(found)}, expected {dict(expected)}. A "
                f"citation was altered, or EXPECTED/PROSE needs a deliberate update"
            )
    return problems


def _scope_files() -> list[str]:
    require_git()
    out = subprocess.run(
        ["git", "ls-files", "-z", "--", *SCOPE], cwd=ROOT, capture_output=True, check=True
    ).stdout.decode("utf-8", errors="surrogateescape")
    return [name for name in out.split("\0") if name.lower().endswith(TEXT_SUFFIXES)]


def _read(rel: str) -> str:
    return (ROOT / rel).read_text(encoding="utf-8", errors="ignore")


def test_reference_is_read_from_citation_cff():
    """Guard the reference: an empty or wrong reference would make the check vacuous."""
    assert load_reference() == REF


def test_every_public_citation_agrees_with_citation_cff():
    ref = load_reference()
    files = _scope_files()
    unscanned = set(EXPECTED) - set(files)
    assert not unscanned, f"surfaces in EXPECTED are not scanned: {sorted(unscanned)}"
    failures = {rel: found for rel in files if (found := surface_problems(ref, rel, _read(rel)))}
    assert not failures, (
        f"public citations disagree with CITATION.cff (the reference): {failures}\n\n"
        "Fix the surface to match CITATION.cff. Do not change CITATION.cff to match a surface."
    )


# --- Mutations of the real surfaces, in memory -----------------------------------

_APA_SURFACES = ("README.md", "docs/hi/index.md", "docs/ru/index.md", "docs/zh-CN/index.md")
_PAPER_URL = f"https://arxiv.org/abs/{ARXIV_ID}"
_REPO_URL = "https://github.com/MSKazemi/yazses"

_MUTATIONS = [
    *(
        (rel, "Seyedkazemi Ardebili, M. (2026)", new)
        for rel in _APA_SURFACES
        for new in (
            "Smith, J. (2019)",
            "Seyedkazemi Ardebli, M. (2026)",
            "Smith, J., & Seyedkazemi Ardebili, M. (2026)",
            "Seyedkazemi Ardebili, M. (2025)",
        )
    ),
    ("docs/llms.txt", "> Mohsen Seyedkazemi Ardebili.", "> Jane Smith."),
    ("docs/llms.txt", "> Mohsen Seyedkazemi Ardebili.", "> Jane Smith, Mohsen Seyedkazemi Ardebili."),
    ("huggingface/organization/README.md", "by Mohsen Seyedkazemi Ardebili", "by Jane Smith"),
    ("huggingface/showcase/index.html", "by Mohsen Seyedkazemi Ardebili", "by Jane Smith"),
    ("huggingface/showcase/index.html", 'href="https://arxiv.org/abs/2607.28878"',
     'href="https://arxiv.org/abs/2607.28871"'),
    *(
        (rel, "author  = {Seyedkazemi Ardebili, Mohsen}", f"author  = {{{new}}}")
        for rel, kinds in EXPECTED.items()
        if "bibtex" in kinds
        for new in ("Smith, Jane", "Smith, Jane and Seyedkazemi Ardebili, Mohsen")
    ),
    ("docs/index.md", '"author": { "@id": "https://orcid.org/0000-0002-1166-6559" },\n      "about"',
     '"author": [{ "name": "Jane Smith" }, { "@id": "https://orcid.org/0000-0002-1166-6559" }],'
     '\n      "about"'),
    # The landing page replaced by another one, with everything else left correct.
    *(
        (rel, f"url     = {{{_PAPER_URL}}}", f"url     = {{{_REPO_URL}}}")
        for rel, kinds in EXPECTED.items()
        if "bibtex" in kinds
    ),
    ("docs/index.md", f'"url": "{_PAPER_URL}"', f'"url": "{_REPO_URL}"'),
    ("docs/index.md", f'"@id": "{_PAPER_URL}"', f'"@id": "{_REPO_URL}"'),
    ("docs/index.md", f'"@id": "{_PAPER_URL}",\n      "url": "{_PAPER_URL}",',
     f'"@id": "{_REPO_URL}",\n      "url": "{_REPO_URL}",'),
    ("docs/index.md", f'"@id": "{_PAPER_URL}",\n      "url": "{_PAPER_URL}",', ""),
    ("huggingface/showcase/index.html", f'href="{_PAPER_URL}"', f'href="{_REPO_URL}"'),
]


@pytest.mark.parametrize(("rel", "old", "new"), _MUTATIONS)
def test_an_altered_citation_on_a_real_surface_is_rejected(rel: str, old: str, new: str):
    text = _read(rel)
    assert old in text, "the mutation no longer applies, so it would prove nothing"
    assert surface_problems(load_reference(), rel, text.replace(old, new))


# --- The comparison itself, on in-memory strings ---------------------------------

REF = Reference(
    title="YazSes: An Offline, Privacy-First, Cross-Platform Hold-to-Talk Voice-Dictation System",
    family="Seyedkazemi Ardebili",
    given="Mohsen",
    year="2026",
    arxiv_id=ARXIV_ID,
    url=f"https://arxiv.org/abs/{ARXIV_ID}",
    doi=None,
)

GOOD_PROSE = (
    "Seyedkazemi Ardebili, M. (2026). *YazSes: An Offline, Privacy-First, Cross-Platform\n"
    "Hold-to-Talk Voice-Dictation System.* arXiv:2607.28878. <https://arxiv.org/abs/2607.28878>\n"
)

GOOD_BIBTEX = """@article{seyedkazemiardebili2026yazses,
  title   = {YazSes: An Offline, Privacy-First, Cross-Platform
             Hold-to-Talk Voice-Dictation System},
  author  = {Seyedkazemi Ardebili, Mohsen},
  journal = {arXiv preprint arXiv:2607.28878},
  year    = {2026},
  url     = {https://arxiv.org/abs/2607.28878}
}
"""

SOFTWARE_BIBTEX = """@software{yazses,
  title  = {YazSes},
  author = {Seyedkazemi Ardebili, Mohsen},
  year   = {2027},
  doi    = {10.5281/zenodo.21856271}
}
"""


def _unit_problems(text: str, ref: Reference = REF) -> list[str]:
    return surface_problems(ref, "unlisted.md", text)


@pytest.mark.parametrize(
    "text",
    [
        GOOD_BIBTEX,
        GOOD_BIBTEX.replace("seyedkazemiardebili2026yazses", "another-key"),
        GOOD_BIBTEX.replace("  url", "  month   = jul,\n  url"),
        GOOD_BIBTEX.replace("{YazSes: An", "{{YazSes}: An"),
        GOOD_BIBTEX.replace("journal = {arXiv preprint arXiv:2607.28878},", "")
        .replace("url     = {https://arxiv.org/abs/2607.28878}", "eprint = {2607.28878}"),
        GOOD_BIBTEX.replace("Mohsen}", "Mohsen and Smith, Jane}"),
    ],
    ids=["plain", "other-key", "month", "braced-title", "eprint-only", "co-author"],
)
def test_legitimate_bibtex_passes(text: str):
    assert len(list(_bibtex_problems(REF, text))) == 1
    assert _unit_problems(text) == []


def test_other_works_are_not_taken_for_the_paper():
    other_article = {
        "@type": "ScholarlyArticle",
        "name": "Another Paper",
        "url": "https://arxiv.org/abs/2101.00001",
        "author": {"name": "Jane Smith"},
        "citation": REF.url,
    }
    text = (
        SOFTWARE_BIBTEX
        + '<script type="application/ld+json">'
        + json.dumps(other_article)
        + "</script>\n"
    )
    assert _unit_problems(text) == []


@pytest.mark.parametrize("marker", ["- ", "1. "])
def test_a_reference_list_without_blank_lines_passes(marker: str):
    text = (
        f"{marker}Smith, J. (2019). Another paper. arXiv:2101.00001.\n"
        f"{marker}{GOOD_PROSE}"
        f"{marker}Jones, A. (2020). A third paper. arXiv:2001.00002.\n"
    )
    assert [style for style, _ in _prose_problems(REF, text)] == ["apa"]
    assert _unit_problems(text) == []


@pytest.mark.parametrize(
    ("old", "new", "expected"),
    [
        ("Hold-to-Talk", "Push-to-Talk", "title"),
        ("Seyedkazemi Ardebili, Mohsen", "Seyedkazemi Ardebili, Hamid", "first author"),
        ("{2026}", "{2025}", "year"),
        ("abs/2607.28878", "abs/2607.28871", "arXiv IDs"),
        ("abs/2607.28878", "pdf/2607.28878", "PDF"),
        ("  url     =", "  doi     = {10.5281/zenodo.21856271},\n  url     =", "DOI"),
    ],
)
def test_a_wrong_bibtex_field_is_rejected(old: str, new: str, expected: str):
    assert old in GOOD_BIBTEX
    assert any(expected in p for p in _unit_problems(GOOD_BIBTEX.replace(old, new)))


@pytest.mark.parametrize(
    "link",
    [f"[Paper]({_REPO_URL})", f'<a href="{_REPO_URL}">Paper</a>', f"<a href='{_REPO_URL}'>Paper</a>"],
    ids=["markdown", "html", "html-single-quoted"],
)
def test_a_wrong_link_target_in_a_prose_citation_is_rejected(link: str):
    assert any("link target" in p for p in _unit_problems(f"{GOOD_PROSE}{link}\n"))
    assert _unit_problems(f"{GOOD_PROSE}{link.replace(_REPO_URL, REF.url)}\n") == []


@pytest.mark.parametrize("key", ["@id", "url"])
def test_a_jsonld_article_needs_only_one_of_url_and_id(key: str):
    article = {
        "@type": "ScholarlyArticle",
        "name": REF.title,
        key: REF.url,
        "identifier": f"arXiv:{REF.arxiv_id}",
        "datePublished": REF.year,
        "author": {"name": f"{REF.given} {REF.family}"},
    }
    text = f'<script type="application/ld+json">{json.dumps(article)}</script>\n'
    assert len(list(_jsonld_problems(REF, text))) == 1
    assert _unit_problems(text) == []


def test_an_upper_case_jsonld_block_with_a_wrong_title_is_rejected():
    article = {
        "@type": "ScholarlyArticle",
        "name": "YazSes: A Wrong Title",
        "url": REF.url,
        "identifier": f"arXiv:{REF.arxiv_id}",
        "datePublished": REF.year,
        "author": {"name": f"{REF.given} {REF.family}"},
    }
    text = f'<SCRIPT TYPE="application/ld+json">{json.dumps(article)}</SCRIPT >\n'
    assert any("title is" in p for p in _unit_problems(text))


def test_every_jsonld_block_is_found_in_markdown():
    text = (
        "A `<script>` tag, a `<!--` marker and a `<scripts>` word are only mentioned.\n\n"
        "```html\n"
        '<script type="application/ld+json">{"n": "<b>&amp;</b>"}</script>\n'
        "```\n\n"
        "<script>let other = 1;</script>\n"
        '<script id="second" type=\'Application/LD+JSON\'\n>{"n": 2}</script\n>\n'
        '<script type="application/ld+json">{"n": "never closed"}\n'
    )
    assert list(_jsonld_blocks(text)) == ['{"n": "<b>&amp;</b>"}', '{"n": 2}']


def test_an_upper_case_script_element_ends_a_prose_block():
    text = f"<SCRIPT>let other = 1;</SCRIPT >\n{GOOD_PROSE}"
    assert [style for style, _ in _prose_problems(REF, text)] == ["apa"]


def test_a_doi_matching_the_reference_is_accepted():
    ref = replace(REF, doi="10.1000/xyz123")
    text = GOOD_BIBTEX.replace("  url     =", "  doi     = {10.1000/xyz123},\n  url     =")
    assert _unit_problems(text, ref) == []


def test_a_pointer_without_a_citation_is_not_a_citation():
    text = (
        "See the paper, arXiv:2607.28878, for details.\n\n"
        "- Paper (arXiv): https://arxiv.org/abs/2607.28878\n"
        "- Maintainer: Mohsen Seyedkazemi Ardebili\n"
    )
    assert list(_prose_problems(REF, text)) == []
    assert _unit_problems(text) == []
