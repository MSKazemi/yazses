"""Static accessibility and link checks for the Hugging Face showcase page (issue #719).

`huggingface/showcase/` is a plain static page with no build step. These checks parse its
`index.html` with the standard library's `html.parser`, read `styles.css` and the Space
`README.md` as UTF-8, and assert the properties the HF-003 acceptance criteria name:
the basics for keyboard and mobile use, alt text, reduced motion, that every local link
and fragment resolves, and that no reference uses plain http.

These are static checks only. They do not replace a manual keyboard test or a test on a
real phone, and a passing run does not mean a screen reader or a touch device has been
tried. `logo.svg` is not scanned for http: its XML namespace is not a network request.

Each rule has a negative case: a broken variant of a valid sample must make that rule
fire, so a rule that silently stopped checking would fail here.
"""

from __future__ import annotations

import re
from collections import Counter
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import unquote, urlsplit

import pytest

ROOT = Path(__file__).resolve().parent.parent
SHOWCASE = ROOT / "huggingface" / "showcase"

HEADINGS = frozenset({"h1", "h2", "h3", "h4", "h5", "h6"})
# The attribute that holds a URL for each element that fetches or links one.
URL_ATTR = {
    "a": "href", "link": "href", "area": "href",
    "img": "src", "script": "src", "iframe": "src", "source": "src",
    "video": "src", "audio": "src", "embed": "src",
}
RULES = (
    "lang", "viewport", "skip-link", "img-alt", "h1", "unique-ids",
    "blank-rel", "links", "css", "insecure-url",
)


def _read(path: Path) -> str:
    # UTF-8, with CRLF folded to LF so the same rules hold on a Windows checkout.
    return path.read_bytes().decode("utf-8").replace("\r\n", "\n")


class _Page(HTMLParser):
    """Collects every start tag with its attributes; a bare attribute maps to ""."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.tags: list[tuple[str, dict[str, str]]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.tags.append((tag, {k: ("" if v is None else v) for k, v in attrs}))

    def ids(self) -> list[str]:
        return [a["id"] for _, a in self.tags if "id" in a]


def _parse(text: str) -> _Page:
    page = _Page()
    page.feed(text)
    page.close()
    return page


def problems(html: str, base: Path) -> list[tuple[str, str]]:
    """Return (rule, message) for every HTML rule the sample breaks. Empty means it passes."""
    page = _parse(html)
    ids = page.ids()
    found: list[tuple[str, str]] = []

    def add(rule: str, message: str) -> None:
        found.append((rule, message))

    # lang: the document declares its language.
    html_tags = [a for t, a in page.tags if t == "html"]
    if not html_tags or not html_tags[0].get("lang", "").strip():
        add("lang", "<html> has no lang attribute")

    # viewport: a viewport meta that does not disable pinch zoom.
    viewports = [a for t, a in page.tags if t == "meta" and a.get("name", "").lower() == "viewport"]
    if not viewports:
        add("viewport", "no viewport meta tag")
    else:
        directives: dict[str, str] = {}
        for part in viewports[0].get("content", "").split(","):
            key, sep, value = part.partition("=")
            if sep:
                directives[key.strip().lower()] = value.strip().lower()
        if directives.get("user-scalable") in ("no", "0"):
            add("viewport", "user-scalable disables zoom")
        try:
            max_scale = float(directives.get("maximum-scale", "inf"))
        except ValueError:
            max_scale = float("inf")
        if max_scale < 2:
            add("viewport", f"maximum-scale={max_scale:g} limits zoom below 2x")

    # skip-link: a skip link whose target id exists on the page.
    skip_targets = [
        a.get("href", "")[1:]
        for t, a in page.tags
        if t == "a" and "skip-link" in a.get("class", "").split() and a.get("href", "").startswith("#")
    ]
    if not skip_targets:
        add("skip-link", "no skip link to a #fragment")
    for target in skip_targets:
        if target not in ids:
            add("skip-link", f"skip link target #{target} has no matching id")

    # img-alt: every image carries an alt attribute (empty is allowed for decoration).
    for t, a in page.tags:
        if t == "img" and "alt" not in a:
            add("img-alt", f"<img src={a.get('src', '?')!r}> has no alt attribute")

    # h1: exactly one h1, and it is the first heading.
    levels = [t for t, _ in page.tags if t in HEADINGS]
    if levels.count("h1") != 1 or levels[:1] != ["h1"]:
        add("h1", f"expected one h1 as the first heading, found headings {levels}")

    # unique-ids: no id is used twice.
    for ident, count in Counter(ids).items():
        if count > 1:
            add("unique-ids", f"id {ident!r} appears {count} times")

    # blank-rel: a new-tab link does not hand the opener back to the page.
    for t, a in page.tags:
        if a.get("target", "").lower() == "_blank" and "noopener" not in a.get("rel", "").lower().split():
            add("blank-rel", f"<{t} href={a.get('href', '?')!r}> has target=_blank without rel=noopener")

    # links: every relative href/src resolves to a file in the showcase, and every
    # fragment to an id (on this page, or on the target page when it is HTML).
    base_resolved = base.resolve()
    for t, a in page.tags:
        attr = URL_ATTR.get(t)
        if attr is None or attr not in a:
            continue
        value = a[attr].strip()
        parts = urlsplit(value)
        if parts.scheme or parts.netloc:
            continue  # absolute URL; the insecure-url rule covers http
        if value == "":
            add("links", f"<{t}> has an empty {attr}")
            continue
        if parts.path == "":
            if parts.fragment not in ids:
                add("links", f"#{parts.fragment} has no matching id")
            continue
        target = (base / unquote(parts.path)).resolve()
        if not target.is_file() or base_resolved not in target.parents:
            add("links", f"{value} does not resolve to a file in the showcase")
        elif parts.fragment and target.suffix == ".html":
            if parts.fragment not in _parse(_read(target)).ids():
                add("links", f"{value} has no matching id in {target.name}")

    return found


def css_problems(css: str) -> list[tuple[str, str]]:
    found: list[tuple[str, str]] = []
    if not re.search(r"[^{}]*:focus-visible[^{}]*\{", css):
        found.append(("css", "no :focus-visible rule"))
    if not re.search(r"@media[^{]*prefers-reduced-motion\s*:\s*reduce", css):
        found.append(("css", "no prefers-reduced-motion media block"))
    if not re.search(r"@media[^{]*\((min|max)-width", css):
        found.append(("css", "no responsive @media width query"))
    return found


def all_problems(html: str, css: str, base: Path, extra_text: str = "") -> list[tuple[str, str]]:
    found = problems(html, base) + css_problems(css)
    for label, text in (("index.html", html), ("styles.css", css), ("README.md", extra_text)):
        if re.search(r"http://", text, re.IGNORECASE):
            found.append(("insecure-url", f"{label} contains an http:// URL"))
    return found


VALID_HTML = """<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Sample</title>
  <link rel="stylesheet" href="styles.css">
</head>
<body>
  <a class="skip-link" href="#main">Skip to content</a>
  <header><a href="#top">Home</a></header>
  <main id="main">
    <section id="top">
      <h1>Title</h1>
      <img src="assets/logo.svg" alt="logo">
      <h2>Section</h2>
      <h3>Detail</h3>
      <a href="https://example.com/" target="_blank" rel="noopener noreferrer">External</a>
      <a href="assets/logo.svg">File</a>
      <a href="#top">Up</a>
    </section>
  </main>
</body>
</html>
"""

VALID_CSS = """/* marker */
:focus-visible { outline: 3px solid #000; }
@media (min-width: 760px) { .wrap { width: 50%; } }
@media (prefers-reduced-motion: reduce) { * { animation: none !important; } }
"""


@pytest.fixture
def site(tmp_path: Path) -> Path:
    (tmp_path / "assets").mkdir()
    (tmp_path / "assets" / "logo.svg").write_text("<svg></svg>", encoding="utf-8")
    (tmp_path / "styles.css").write_text(VALID_CSS, encoding="utf-8")
    return tmp_path


def _rules(found: list[tuple[str, str]]) -> set[str]:
    return {rule for rule, _ in found}


# ---- the real page -------------------------------------------------------------------

@pytest.mark.parametrize("rule", RULES)
def test_showcase_page_passes_rule(rule: str) -> None:
    found = [
        msg
        for r, msg in all_problems(
            _read(SHOWCASE / "index.html"),
            _read(SHOWCASE / "styles.css"),
            SHOWCASE,
            _read(SHOWCASE / "README.md"),
        )
        if r == rule
    ]
    assert found == []


# ---- the rules themselves ------------------------------------------------------------

def test_valid_sample_passes(site: Path) -> None:
    assert all_problems(VALID_HTML, VALID_CSS, site) == []


def test_every_rule_has_a_negative_case() -> None:
    assert {rule for rule, *_ in BREAKS} == set(RULES)


# (rule, file, old, new): replacing `old` with `new` in the valid sample must fire `rule`.
BREAKS = [
    ("lang", "html", '<html lang="en">', "<html>"),
    ("viewport", "html", "width=device-width, initial-scale=1", "width=device-width, user-scalable=no"),
    ("viewport", "html", "width=device-width, initial-scale=1", "width=device-width, maximum-scale=1"),
    ("skip-link", "html", 'href="#main">Skip', 'href="#missing">Skip'),
    ("skip-link", "html", 'class="skip-link"', 'class="skip"'),
    ("img-alt", "html", ' alt="logo"', ""),
    ("h1", "html", "<h1>Title</h1>", "<h2>Title</h2>"),
    ("h1", "html", "<h2>Section</h2>", "<h1>Section</h1>"),
    ("unique-ids", "html", '<section id="top">', '<section id="main">'),
    ("blank-rel", "html", 'rel="noopener noreferrer"', 'rel="external"'),
    ("links", "html", 'href="assets/logo.svg">File', 'href="assets/missing.svg">File'),
    ("links", "html", 'href="#top">Up', 'href="#nowhere">Up'),
    ("links", "html", '<img src="assets/logo.svg"', '<img src="assets/gone.svg"'),
    ("css", "css", ":focus-visible {", ":focus {"),
    ("css", "css", "@media (prefers-reduced-motion: reduce)", "@media (prefers-color-scheme: dark)"),
    ("css", "css", "@media (min-width: 760px)", "@media (color: red)"),
    ("insecure-url", "html", 'href="https://example.com/"', 'href="http://example.com/"'),
    ("insecure-url", "css", "/* marker */", "/* see http://example.com/a.css */"),
]


@pytest.mark.parametrize(("rule", "where", "old", "new"), BREAKS)
def test_negative_case_fires_its_rule(site: Path, rule: str, where: str, old: str, new: str) -> None:
    html, css = VALID_HTML, VALID_CSS
    source = html if where == "html" else css
    assert source.count(old) == 1, f"sample must contain {old!r} exactly once"
    broken = source.replace(old, new)
    if where == "html":
        html = broken
    else:
        css = broken
    assert rule in _rules(all_problems(html, css, site)), f"{rule} did not fire for {old!r} -> {new!r}"


def test_insecure_url_in_readme_fires(site: Path) -> None:
    found = all_problems(VALID_HTML, VALID_CSS, site, extra_text="See http://example.com/")
    assert "insecure-url" in _rules(found)
