# Hugging Face Papers: indexing and author-claim state for arXiv:2607.28878

Status: record drafted 2026-12-03 for owner review. Documentation only.
Scope: issue #720 (HF-004). Covers the first YazSes paper only.

**No live check was done on 2026-12-03.** Indexing is recorded from the repository with its date.
The author-claim state is **NOT VERIFIED**: nothing in the repository records a claim, and no
check of the Hub page was made for this record.

## 1. What the repository records

| Item | Value | Source |
|---|---|---|
| Title | YazSes: An Offline, Privacy-First, Cross-Platform Hold-to-Talk Voice-Dictation System | `CITATION.cff` `preferred-citation`; `huggingface/manifest.json` collection note |
| Author | Mohsen Seyedkazemi Ardebili (family name "Seyedkazemi Ardebili", given name "Mohsen") | `CITATION.cff` `preferred-citation` |
| Identifier | arXiv:2607.28878 (landing page `https://arxiv.org/abs/2607.28878`) | `CITATION.cff`; `huggingface/manifest.json` |
| Year and month | 2026, July (`CITATION.cff`: year 2026, month 7; the manifest note gives arXiv 2026-07-30) | `CITATION.cff`; `huggingface/manifest.json` |
| Hub Papers page | `https://huggingface.co/papers/2607.28878`, recorded as `live` | `huggingface/manifest.json` collection item |
| Software DOI | Concept DOI 10.5281/zenodo.21856271 (software, not the paper) | `CITATION.cff` `doi` |

The repository records no paper DOI. The software's concept DOI is not a paper DOI and is not used
as one here.

## 2. Indexing state, as recorded

| Check recorded in the repository | Date | Result |
|---|---|---|
| arXiv abstract page `arxiv.org/abs/2607.28878` | 2026-10-27 | HTTP 200 |
| Hub papers API `huggingface.co/api/papers/2607.28878` | 2026-10-28 | HTTP 200 |

The manifest adds that the Hub entry was indexed after the dataset card cited the arXiv URL. That is
the manifest author's observation. It is not a rule about how the Hub behaves.

Status: **COMPLETE VERIFIED** as a dated repository record (indexed, 2026-10-28). **Not re-checked on
2026-12-03.**

The repository has no dated check of what the Hub page itself shows: its authors, its linked items, or
which Spaces or datasets it lists as citing the paper. `docs/hugging-face.md` says the paper page is
"linked to the dataset and the Spaces that cite it", without a date or a method. That is **NOT VERIFIED**
here.

## 3. Author-claim state

**NOT VERIFIED.** The repository does not record that the author has claimed the paper, has not
claimed it, or that a claim is pending. No claim was made by this record, and no account action was
taken.

## 4. Owner steps, as steps to check

These are steps to carry out and record. They do not assert what the Hub page shows.

1. While signed in to the personal account `mskazemi`, open `https://huggingface.co/papers/2607.28878`.
   Record the date and what the page shows. Do not assume an authorship option exists.
2. If the page offers a way to claim authorship, compare the author name it shows with the name in
   section 1 before confirming. Claim only if the matched author is the maintainer. Record the result.
3. If no such option is shown, record that observation with the date. Do not infer that the paper is
   already claimed.
4. Check the title and year the Hub page shows against section 1. Record any difference. Do not edit
   the paper's metadata from the Hub without a separate decision.
5. Only if a page or card should be linked to the paper, check that the linked page exists first.
   The demo Space and the benchmark dataset are listed in `huggingface/manifest.json`. Their own
   citations are in `huggingface/space-demo/README.md` and `huggingface/benchmarks/README.md`.
6. Record every result in `HF_LAUNCH_STATUS_MATRIX.md` section 3 with the date. Until the claim
   state is checked, keep the author-claim row NOT VERIFIED.

Owner-only: claiming authorship is an account action. Only the account owner may take it.

## 5. Citation consistency across the repository

Checked offline on 2026-12-03 by reading the files.

| Field | `CITATION.cff` (preferred-citation) | `huggingface/space-demo/README.md` | `huggingface/benchmarks/README.md` section 10 |
|---|---|---|---|
| Title | YazSes: An Offline, Privacy-First, Cross-Platform Hold-to-Talk Voice-Dictation System | same | same |
| Author | Seyedkazemi Ardebili, Mohsen | `Seyedkazemi Ardebili, Mohsen` | `Seyedkazemi Ardebili, Mohsen` |
| Year | 2026 | 2026 | 2026 |
| Month | 7 | `jul` | not given |
| arXiv | 2607.28878 | 2607.28878 | 2607.28878 |
| BibTeX key | not applicable | `seyedkazemiardebili2026yazses` | `seyedkazemi2026yazses` |

The two BibTeX entries differ in two places: the key (`seyedkazemiardebili2026yazses` against
`seyedkazemi2026yazses`) and the `month` field (`jul` in the Space card, absent in the benchmark card).
Title, author, journal, year and URL are the same in both. Choosing one key, and whether to add a
month, is an owner decision, and this record does not change either file.

Other surfaces, read on 2026-12-03:

| Surface | BibTeX key | Month | Notes |
|---|---|---|---|
| `README.md` (Citation section, about lines 952-962) | `seyedkazemi2026yazses` | not given | Also a prose citation line |
| `docs/research/index.md` (How to cite, about lines 319-328) | `seyedkazemi2026yazses` | not given | Same entry as the README |
| `docs/hi/index.md` (about lines 659-668) | `seyedkazemi2026yazses` | not given | Prose citation and BibTeX block |
| `docs/ru/index.md` (about lines 684-693) | `seyedkazemi2026yazses` | not given | Prose citation and BibTeX block |
| `docs/zh-CN/index.md` (about line 312) | none | none | Prose citation only, no BibTeX block |
| `huggingface/organization/README.md` (about line 85) | none | none | Text citation with a bare URL, no key |
| `huggingface/showcase/index.html` (about line 173) | none | none | Text citation with an `<a href>` link, no key |

Every BibTeX entry for this paper found by `git grep 2607.28878` uses one of the two keys above.

Where the paper's arXiv URL appears, from `git grep 2607.28878` on 2026-12-03:

| Kind | Files |
|---|---|
| A link or autolink in page text or HTML | `README.md`; `docs/benchmarks.md`; `docs/hugging-face.md`; `docs/hi/index.md`; `docs/ru/index.md`; `docs/zh-CN/index.md`; `huggingface/space-demo/README.md`; `huggingface/space-demo/app.py` (the page footer, line 143); `huggingface/showcase/index.html`; `overrides/home.html` (a "Read the paper" button); `design/research/watch/2026-08-15-digest.md` (the `v1` abstract URL) |
| A bare URL, with no link markup in the source | `huggingface/organization/README.md`; `docs/llms.txt` |
| Structured data or a BibTeX `url` field only | `docs/index.md` (JSON-LD `sameAs`, `citation`, and the `ScholarlyArticle` `@id` and `url`); `docs/research/index.md` (BibTeX block); `huggingface/benchmarks/README.md` (BibTeX block); `CITATION.cff` (`preferred-citation` `url`) |

`docs/research/get-involved.md` gives the bare identifier `arXiv:2607.28878` and no arXiv URL; its link
goes to `index.md#how-to-cite`. `huggingface/manifest.json` records the Hub Papers URL, and the arXiv
address inside an evidence string. `design/research/watch/seen.json`, `CHANGELOG.md` and several tests
also contain the identifier or URL as data, history or fixtures. How any page renders on the Hub or the
documentation site was not checked.

Tests that touch the citation:

- `tests/test_hf_space_demo.py` checks that the Space card contains the arXiv URL, that this URL is
  among the `url:` values in `CITATION.cff`, that the card has an `@article{` block and contains
  `arXiv:2607.28878`, and that the card names no `.pdf`. It does not check the key or the month.
- `tests/test_citation_metadata.py` checks that the top-level `version` in `CITATION.cff` matches
  `pyproject.toml`, that its top-level `doi` is the software concept DOI and no other Zenodo DOI appears
  outside comments, that `README.md` carries that DOI and no other, that no `docs/*/index.md` page names
  a different Zenodo DOI, and that `date-released` has the ISO date form. It checks nothing about the
  paper's identifier, title, authors, BibTeX key or month.
- `tests/test_citation_hygiene.py` checks that no PDF is tracked, that `.md` and `.html` files under
  `docs/` and `design/` carry no Markdown or HTML link to a third-party PDF (apart from listed
  exceptions), and that `.tex` and `.bib` files there cite no third-party PDF URL. It does not parse
  BibTeX blocks inside Markdown, and it does not compare keys or fields.
- `tests/test_hf_collection.py`, `tests/test_hf_preflight.py` and `tests/test_check_outbound_links.py`
  use the identifier or an arXiv URL in fixtures for other behaviour.

None of the tests listed here compares the BibTeX keys or the month field across the surfaces above.

The benchmark card also names the corpora it draws on (LibriSpeech, Google FLEURS, Mozilla Common
Voice and the AMI Meeting Corpus) and asks readers to cite them. This record does not check those
corpora's citations.

## 6. What this record does not do

- It does not claim the paper on the Hub, and does not change any Hub metadata.
- It does not add a second paper. None is recorded with a confirmed public version or contributor
  approval, so issue #720's condition for a second paper is not met.
- It does not change `CITATION.cff` or any card.
- It does not name any path in a private tree.
