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

Not recorded anywhere in the repository: whether the Hub page is currently reachable, what it lists
under authors or linked items, and whether any Space or dataset is shown as citing the paper.
`docs/hugging-face.md` says the paper page is "linked to the dataset and the Spaces that cite it".
That is a statement about Hub behaviour and is **NOT VERIFIED**.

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
| `huggingface/organization/README.md` (about line 85) | none | none | Plain-text citation, no key |
| `huggingface/showcase/index.html` (about line 173) | none | none | Plain-text citation and link, no key |

Every BibTeX entry found under `docs/`, `huggingface/` and `README.md` uses one of the two keys above.

Surfaces that link the paper's arXiv page: `README.md`; `docs/index.md` (JSON-LD `citation` and
`identifier`); `docs/llms.txt`; `docs/benchmarks.md`; `docs/hugging-face.md`; `docs/research/index.md`;
`docs/research/get-involved.md`; `overrides/home.html` (a "Read the paper" button); the Space card
`huggingface/space-demo/README.md`; the benchmark card `huggingface/benchmarks/README.md`; the
organization card; the showcase page; and `CITATION.cff`. The organization card and the showcase
link the paper as plain text.

Tests that touch the citation:

- `tests/test_hf_space_demo.py` checks that the Space card links the arXiv URL, that this URL matches
  the `url:` in `CITATION.cff`, that the card has an `@article{` block containing `arXiv:2607.28878`,
  and that the card does not link a `.pdf`. It does not check the key, the month, or any other file.
- `tests/test_citation_hygiene.py` applies the landing-page rule to `.md` and `.bib` citations, including
  BibTeX blocks in the docs. It does not compare keys or fields across files.
- `tests/test_hf_collection.py` uses the arXiv ID only as a planned-scenario identifier.
- `tests/test_check_outbound_links.py` uses the README citation string as a fixture only.

No test compares the BibTeX keys or the month field across the surfaces above. The README and
`docs/research/index.md` citations are not checked by any test for their key or field values.

The benchmark card also names the corpora it draws on (LibriSpeech, Google FLEURS, Mozilla Common
Voice and the AMI Meeting Corpus) and asks readers to cite them. This record does not check those
corpora's citations.

## 6. What this record does not do

- It does not claim the paper on the Hub, and does not change any Hub metadata.
- It does not add a second paper. None is recorded with a confirmed public version or contributor
  approval, so issue #720's condition for a second paper is not met.
- It does not change `CITATION.cff` or any card.
- It does not name any path in a private tree.
