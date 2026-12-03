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

The two BibTeX keys differ. Both entries are otherwise the same. Choosing one key is an owner
decision, and this record does not change either file.

The benchmark card also names the corpora it draws on (LibriSpeech, Google FLEURS, Mozilla Common
Voice and the AMI Meeting Corpus) and asks readers to cite them. This record does not check those
corpora's citations.

## 6. What this record does not do

- It does not claim the paper on the Hub, and does not change any Hub metadata.
- It does not add a second paper. None is recorded with a confirmed public version or contributor
  approval, so issue #720's condition for a second paper is not met.
- It does not change `CITATION.cff` or any card.
- It does not name any path in a private tree.
