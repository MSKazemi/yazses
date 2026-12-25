# Multilingual evaluation protocol: addendum (metric choice, test vectors, attribution, native review)

**Date:** 2026-11-06
**Status:** Research draft (not a decision). Review pending. ADR-030 freeze unchanged. Makes **no
language-support claim** of any kind. §8 (added 2026-12-09, re-checked 2026-12-25) extends it; where §8
corrects an earlier statement, §8 applies.
**Tracking:** [#797](https://github.com/MSKazemi/yazses/issues/797); coordinates
[#503](https://github.com/MSKazemi/yazses/issues/503) and [#505](https://github.com/MSKazemi/yazses/issues/505).
**Base:** main at `8a72bbc6`. Documentation only: no dataset, model or audio was touched and no
score was computed.

## 0. Why this is an addendum and not a new protocol

The #797 protocol already exists:
[2026-11-05 multilingual, accent and code-switch evaluation design](2026-11-05-multilingual-accent-and-code-switch-evaluation-design.md)
(below: **the base note**). It covers the corpus licence audit (§3), leakage (§4), per-language
normalisation traps (§5), code-switch measurement (§6), statistics (§7), failure accounting (§8)
and consent (§9). This file does **not** repeat any of that. It adds the five pieces the base note
leaves open, each found by reading it at `8a72bbc6`:

| Gap in the base note | Where it is left open | Filled here |
| --- | --- | --- |
| No single per-language view of which corpora are licence-read and usable | §3 is organised by corpus | §1 |
| CER vs WER vs MER rules are spread across §5 and §6, and "grapheme cluster" is undefined | §5 rows, §6 bullets | §2 |
| The checklist demands "a Hindi, a Tamil, a Persian-ZWNJ and a Han-script vector" but defines none | §10, line 133 | §3 |
| Per-language attribution of code-switch errors does not say how insertions are attributed or how alignment ties are broken | §6, line 83 | §4 |
| No native-review gate for **evaluation artefacts** (prompts, references, normaliser rules, adjudication) | not present; the only native-review gates in the tree are product-facing | §5 |

Labels follow the base note: **[Verified-in-repo]** read in this repository at `8a72bbc6`;
**[Verified-primary-source]** read on the cited page on the stated date; **[Upstream-claim]**;
**[Assumption]** a design choice needing review; **[Unknown]**.

## 1. Corpus licensing, per language (index into base note §3)

Read across, not down: "usable for an inferential public number" requires a read licence, a
stated speaker-disjoint test split with speaker IDs, and the §7 floors of the base note (30
speakers, 2,000 reference tokens per cell). Every licence below is what the base note recorded on
2026-11-05; nothing was re-read today.

| Language | Licence-read candidates (licence) | Blocking issue | Usable for an inferential public number today? |
| --- | --- | --- | --- |
| Persian `fa` | FLEURS `fa_ir` (CC BY 4.0); Common Voice `fa` (CC0, no re-hosting); Neyshekar (CC0 per abstract, [Upstream-claim]) | FLEURS speaker overlap/IDs [Unknown]; CV speaker-disjointness [Unknown]; FLEURS and CV disagree on ZWNJ convention and cannot be pooled (base note §5) | **No.** Neyshekar is the most promising (speaker-disjoint claimed) but its splits were not read |
| Mandarin `zh` | FLEURS `cmn_hans_cn` (CC BY 4.0); AISHELL-1 (page says both Apache-2.0 and "free for academic use") | AISHELL-1 licence ambiguous (owner question 2 in base note §12); FLEURS speakers [Unknown] | **No** |
| Mandarin-English | ASCEND (CC BY-SA 4.0) | 23-26 speakers, under the floor; ShareAlike reaches derived manifests | **No** (indicative only) |
| Hindi `hi` | FLEURS `hi_in` (class label only); IndicVoices (CC BY 4.0, **gated**) | IndicVoices gating = sharing account data with a host, a maintainer decision; no test split described | **No** |
| Hindi-English | MUCS 2021 sub-task 2 (CC BY-SA 4.0) | Transcript script unstated (Devanagari vs romanised decides the metric, §2) | **No** |
| Tamil `ta` | FLEURS `ta_in` (class label only); IndicVoices (gated) | as Hindi | **No** |
| Russian `ru` | FLEURS `ru_ru` (class label only); Common Voice `ru` (presence not individually verified) | Golos licence unreadable (excluded) | **No** |
| English accents | L2-ARCTIC (CC BY-NC 4.0) | 4 speakers per L1; non-commercial, local only | **No** (descriptive only) |
| Persian-English, Tamil-English | none found | no public speech set | Fresh consented slice only (base note §9) |

Consequence [Assumption]: under this protocol **no language currently has a public evaluation set
that can back an inferential claim**. The cheapest unblock per language is a maintainer licence
reading (AISHELL-1, IndicVoices gating), not more search.

## 2. Primary metric per script

One metric is **primary** per (language, corpus) cell and is pre-registered; the others are
reported beside it and never substituted after scoring. [Assumption: all rows are design choices
except where marked]

| Script / pair | Primary | Secondary | Never | Unit definition |
| --- | --- | --- | --- | --- |
| Latin (`en`), Cyrillic (`ru`) | WER | CER (code points) | — | whitespace tokens after the pinned normaliser |
| Perso-Arabic (`fa`) | WER over whitespace tokens, ZWNJ **inside** a token (as `fa-eval-v1`, [Verified-in-repo, `design/specs/persian-benchmark-and-validation.md` §6]) | CER (code points); ZWNJ preservation as a proportion | a WER that splits on ZWNJ | `می‌خواهم` is **one** token; `می خواهم` is two |
| Han (`zh`) | CER over code points, whitespace deleted from both sides | script-normalised CER (base note §5) | WER (`cjk.py` does not segment) | one Han character = one unit; Latin letters in Han text count one unit each |
| Devanagari (`hi`) | WER | CER over **extended grapheme clusters** | CER over code points as the only CER | see grapheme note below |
| Tamil (`ta`) | CER over extended grapheme clusters | WER | — | agglutination inflates WER (base note §5) |
| `zh`-`en` mixed | MER | per-language CER (Han part) and WER (Latin part), §4 | pooled CER that splits English words into letters as the headline | token = one Han character **or** one whitespace-delimited Latin word |
| `fa`-`en` mixed | MER over whitespace tokens (`fa-en-cs-v1` §8) | per-language WER, §4 | — | as `fa-en-cs-v1`, unchanged |
| `hi`-`en` mixed | MER over whitespace tokens, **only after** a native-reviewed reference script policy (§5) | per-language WER | any score while the reference script is unknown | — |

**Grapheme clusters are version-dependent.** The extended-grapheme-cluster rule GB9c
(`\p{InCB=Linker} \p{InCB=Extend}* × \p{InCB=Consonant}`, "do not break within certain
combinations with Indic_Conjunct_Break=Linker") keeps virama conjuncts such as क्ष together, and
UAX #29 revision 49 (Unicode 18.0.0, dated 2026-09-01) *changed* GB9c again
[Verified-primary-source, <https://www.unicode.org/reports/tr29/>, read 2026-11-06]. The property
was introduced in Unicode 15.1 [prior knowledge, not re-read today]. So the same Hindi string has a
different cluster count under different Unicode data, and a grapheme CER is reproducible only if
the segmenter **and its Unicode version** are pinned in the result row (e.g. the segmenting
library's version plus the Unicode version it reports). Which scripts carry InCB=Linker is in the
Unicode Character Database, not in UAX #29; whether Tamil is covered was not read [Unknown], so the
Tamil vectors in §3 must be checked against the pinned segmenter, not against this note.

**Han CER whitespace rule.** Han references carry no word spaces, while hypotheses with embedded
English do. Deleting all whitespace (Unicode `White_Space`) on both sides before CER makes the
metric insensitive to spacing around Latin words; spacing is then measured only by MER. This is
a pinned choice, not a standard; ASCEND's own CER/MER definitions were not stated on the page the
base note read [Unknown].

## 3. Normaliser and scorer test vectors

The base note's checklist (§10) requires a normaliser to pass a Hindi, Tamil, Persian-ZWNJ and
Han-script vector before use. These are those vectors. They are **text-only, invented, CC0**, so
they may be committed and run by a coding agent (AGENTS.md: no real audio or transcripts). Each
expected value is what the protocol **requires**, not what any current code does; a scorer that
disagrees fails the pre-flight. Code points are given so the vectors survive editors that
normalise silently.

| # | Language | Reference | Hypothesis | Required result |
| --- | --- | --- | --- | --- |
| P1 | fa | `می‌خواهم` (U+0645 U+06CC U+200C U+062E U+0648 U+0627 U+0647 U+0645) | identical | WER 0, CER 0, ZWNJ preserved 1/1 |
| P2 | fa | as P1 | `می خواهم` (ZWNJ → U+0020) | `fa-eval-v1` WER = 1 S + 1 I over 1 ref token (= 2.0); CER = 1 S over 8 code points; ZWNJ preserved 0/1 |
| P3 | fa | as P1 | `میخواهم` (ZWNJ deleted) | WER 1 S; CER 1 D; ZWNJ preserved 0/1 |
| P4 | fa | `کتاب` (U+06A9 …) | `كتاب` (Arabic Kaf U+0643) | raw CER 1 S; `fa-eval-v1` CER 0 (Kaf mapped) |
| P5 | fa | `یک` with Farsi Yeh U+06CC | same word with Arabic Yeh U+064A | raw CER 1 S; `fa-eval-v1` CER 0 |
| P6 | fa | `۱۲` (U+06F1 U+06F2) | `12` (Latin) | `fa-eval-v1` does **not** fold digits [Verified-in-repo, spec §6]: CER 2 S; reported also as digit-form mismatch |
| P7 | fa | `سلام` | `سلام` preceded by U+200F (RLM) | raw CER 1 I; `fa-eval-v1` CER also 1 I, because it does **not** strip bidi marks [Verified-in-repo, `design/specs/persian-benchmark-and-validation.md` §6]. Production `persian_text.py` would not remove this mark either: its strip covers only embeddings/overrides U+202A-U+202E and isolates U+2066-U+2069, not RLM/LRM [Verified-in-repo, `src/yazses/postprocess/persian_text.py:58`]. Any change is a new normaliser id |
| H1 | zh | `我们` (U+6211 U+4EEC, Simplified) | `我們` (U+6211 U+5011, Traditional) | as-typed CER 1/2; script-normalised CER 0 |
| H2 | zh | `你好。` (U+3002) | `你好.` (U+002E) | punctuation-removed CER 0; raw CER 1 S. NFKC does **not** fold U+3002 to U+002E, but does fold full-width U+FF0C to U+002C [Verified locally 2026-11-06: CPython `unicodedata` (Unicode 15.0.0) maps `"。，"` to `"。,"` under NFKC] — so punctuation must be removed by an explicit rule, never by relying on NFKC |
| H3 | zh | `二十` | `20` | CER 2 S; counted also as numeral-form mismatch; no numeral folding in the primary metric |
| H4 | zh-en | `我用 Python 写` | `我用Python写` | CER 0 (whitespace deleted); MER 0 (tokens: 我/用/Python/写 on both sides) |
| H5 | zh-en | as H4 | `我用 派森 写` | MER 1 S + 1 I over 4 tokens; `transliteration_rate` 1/1 English tokens (base note §6) |
| D1 | hi | `कि` (U+0915 U+093F) | `क` | code-point CER 1 D over 2; grapheme CER 1 S over 1 cluster |
| D2 | hi | `क्ष` (U+0915 U+094D U+0937) | `क` | grapheme count of the reference is 1 under GB9c-aware data, 2 otherwise: the row must record which (§2) |
| D3 | hi | Whisper `BasicTextNormalizer` on `किताब` | — | must not split the word at U+093F; if it does, the normaliser is rejected for `hi` (base note §5 [Assumption] made testable) |
| T1 | ta | `கா` (U+0B95 U+0BBE) | `க` | grapheme CER 1 S over 1 cluster |
| T2 | ta | Whisper `BasicTextNormalizer` on `தமிழ்` | — | as D3 for Tamil |
| E1 | any | non-empty | empty string | CER/WER = 1.0 (all deletions); row `status` = `ok`, never dropped |
| E2 | any | empty reference | non-empty | per-cell rate is `null` (zero denominator, as `fa-en-cs-v1`), insertions counted in the pooled numerator |

Expected numbers for P2/P3 assume Levenshtein with unit costs and the tie-break in §4.

## 4. Code-switch error attribution (closes base note §6, line 83)

Per-language rates depend on the alignment, and unit-cost Levenshtein often has several optimal
alignments. To make per-language numbers reproducible [Assumption]:

1. **Tokenise** per §2, then tag each token by script (`fa-en-cs-v1` tags: `fa`/`en`/`mixed`/
   `neutral`, extended with `zh` and `hi` by the same rule). The tag is a script proxy, not
   language identification.
2. **Align** with unit costs and a fixed tie-break: prefer match, then substitution, then
   deletion, then insertion, scanning from the end of both sequences. Pin the library and version
   that produce the alignment; if it cannot honour the tie-break, record its own and do not
   compare across libraries.
3. **Attribute:** a match, substitution or deletion belongs to the **reference** token's tag; an
   insertion belongs to the **hypothesis** token's tag; a `neutral` insertion (digits,
   punctuation that survived) goes to an `unattributed` bucket that is reported, never dropped.
4. **Denominator:** reference tokens of that tag. Per-language rates therefore do not sum to MER
   (insertions and `unattributed`), and the report says so.
5. **Script mismatch:** a substitution whose reference tag differs from the hypothesis tag is
   counted once in the reference language's errors and once in `transliteration_rate` (base note
   §6); it is not double-counted in MER.

## 5. Native-review gate for evaluation artefacts

**What exists:** product-facing native review only. Chinese phrase/usability review needs an
independent native reviewer for Simplified and for Traditional
(`design/chinese/2026-10-29-validation-and-release-gates.md:85-93`); Persian usability testing asks
for at least three native speakers (`design/specs/persian-benchmark-and-validation.md:271-287`);
localisation pages have a reviewer column (`docs/localization/STATUS.md`). None of these covers the
artefacts an accuracy number is computed **from**. Because a reference with a wrong orthographic
choice turns a correct hypothesis into an error, those artefacts need their own gate. [Verified-in-repo for what exists; Assumption for the gate]

### 5.1 Artefacts that need native review before a number is quoted

| Artefact | Why a non-native check is not enough | Minimum review [Assumption] |
| --- | --- | --- |
| Prompt sets / fresh-slice prompts (base note §9) | naturalness, register, unintended offensive or identifying content | 1 reviewer; 2 for a set backing a public number |
| Reference transcripts of consented recordings | spelling convention (ZWNJ, Yeh/Kaf, Simplified/Traditional, Devanagari vs romanised) decides the score | 2 independent reviewers; disagreements adjudicated and logged |
| Reference script/convention policy per corpus (FLEURS `transcription` vs `raw_transcription`, MUCS script, CV `fa` ZWNJ absence) | a policy choice, not a fact in the data | 1 reviewer signs the written policy before scoring |
| Evaluation normaliser rules (`fa-eval-v1` mappings, Han script mapping, digit policy, `ё` folding) | a rule can silently erase a meaningful distinction | 1 reviewer per language signs the rule list and the §3 vectors |
| Code-switch category and script-tag adjudication (loanwords, brand names, transliterations) | the tag decides which language an error is charged to | 1 reviewer; a disputed token goes to `mixed`, not to a guess |
| Error-category adjudication on a sample of hypotheses ("acceptable variant" vs error) | only a fluent reader knows whether two spellings are both standard | 2 reviewers, blind to engine identity; report agreement (Cohen's kappa) with n |

### 5.2 Rules

1. **Who counts.** A reviewer self-describes competence; it is never inferred from name, location,
   handle or history (rule already in `design/chinese/human-validation-data-protocol.md:74`).
   Machine translation, an LLM, synthetic text or an English maintainer's intuition never counts as
   a reviewer (`design/chinese/2026-10-29-validation-and-release-gates.md:10`). The contributor who
   wrote a prompt set may not be its only reviewer.
2. **What reviewers see.** Text only by default: invented prompts, public-corpus references, and
   hypotheses produced on public or synthetic audio. A hypothesis of a consented speaker is shown
   only if that speaker's consent covers it (the `fa-en-cs-v1` §5 template is still DRAFT, so today
   it covers nothing). No audio is sent to a reviewer by the project.
3. **Blinding.** Adjudication sheets carry an opaque system id; the engine-to-id map is revealed
   after adjudication is frozen.
4. **Before scoring, not after.** References, normaliser rules and script policy are frozen and
   hashed (SHA-256) before the first hypothesis is scored. A later fix is a new artefact version
   and every affected number is re-scored and re-labelled, never patched.
5. **Record.** Each review leaves a row: artefact path, SHA-256, language/locale, reviewer
   pseudonym, self-stated competence, date, decision (`approved`/`changed`/`rejected`), count of
   changes, disagreement count. Pseudonyms only; legal names and emails are never required (as the
   Chinese release gates already say, `design/chinese/2026-10-29-validation-and-release-gates.md:93`).
6. **Effect of a missing review.** A cell whose artefacts lack a review row is labelled
   `exploratory` and cannot appear in `docs/`, a release note, a README or any support statement.
   This is the evaluation-side twin of the localisation rule that a `draft` page carries a visible
   banner.

### 5.3 Current status

No evaluation-artefact review record exists in the tree at `8a72bbc6` (grep for reviewer records
under `design/` finds only the product-facing gates above). Localisation reviewers listed in
`docs/localization/STATUS.md` reviewed translated pages, not evaluation references, and are not
evidence for this gate. Persian, Hindi and Simplified Chinese doc pages are themselves still
looking for reviewers there.

## 6. Recommendation

**Adopt** §2-§5 as an addendum to the base note (or fold them into it in a follow-up owned by its
author); **defer** every multilingual accuracy number until (a) one corpus per language clears
§1, (b) the §3 vectors pass on a public scorer, (c) §5 review rows exist. **Reject** quoting any
per-language rate from an unreviewed reference or an unpinned grapheme segmenter. [Assumption]

## 7. Open questions for the maintainer

1. Accept two-reviewer references (§5.1) as the bar for a public number, or one reviewer plus
   agreement on a double-reviewed sample?
2. `fa-eval-v1` keeps every bidi mark and production strips only U+202A-U+202E and U+2066-U+2069 (vector P7). Should a later evaluation normaliser version strip bidi controls, and if so which set (does it include RLM/LRM/ALM)?
3. Who owns folding this addendum into the base note?
4. The base note's §12 questions (AISHELL-1 licence, IndicVoices gating, CC BY-SA manifests,
   public scorer, consent template) still gate §1.

## Sources

- Base note and repository files as linked, read at `8a72bbc6` on 2026-11-06.
- Unicode Standard Annex #29, *Unicode Text Segmentation*, Unicode 18.0.0, revision 49,
  2026-09-01: <https://www.unicode.org/reports/tr29/> (read 2026-11-06 through a summarising
  fetcher; GB9c text and the revision note only).
- Corpus licences: as recorded in the base note §3 (read 2026-11-05); not re-read here.


---

## 8. December conformance and executable study specification (2026-12-09)

**Status:** Proposed, research only; not a new ADR, language-support claim, or implementation approval.
**Audited:** first at main `f15ca990` (2026-12-09), re-checked at main `ad0420a7` (2026-12-25).
Evidence labels: R = read in this repository, P = primary-source landing page, card or API read
2026-12-25 unless a row says otherwise, D = proposed, U = unknown. No audio, weights or dataset rows
were downloaded, no tests were run and nothing was measured.

### 8.1 Audit and division of responsibilities

- #793 owns strict expected-cohort/result identity, paired inference and latency. Its
  [December addendum](https://github.com/MSKazemi/yazses/blob/088481225264d479f3fe7ca1d098f01d4dea0c26/design/research/2026-11-03-pinned-offline-asr-evaluation-protocol.md#10-december-conformance-audit-and-next-implementation-slice-2026-12-08)
  is a review branch, not an accepted contract. Reuse its proposed counts-only projection;
  no second generic analyzer. ADR-033 stays Proposed. [R]
- #503 comments record MODEL-01 (Mandarin CER harness, PR #608, commit `bf8d0649`). Commit
  `ba8f0757` (2026-10-31) later moved the benchmark harness, its Persian and Mandarin metric
  modules, result archive and tests to the maintainer's private research repository, so they are
  absent from the current tree **on purpose**. The earlier public versions remain readable in git
  history at `ba8f0757^`, and `zh-eval-v1` and `fa-eval-v1` were read there on 2026-12-25 (§8.4).
  Whether to publish a scorer again is the maintainer's decision (base note §12 question 4).
  [Mandarin strategy](../chinese/model-strategy.md) and
  [Persian spec](../specs/persian-benchmark-and-validation.md) still state the metric intent. Do
  not reopen MODEL-01; #503 owns real Mandarin model comparisons. [R]
- [Historical Persian result CSV](../../huggingface/benchmarks/data/persian_asr.csv) holds Common
  Voice 10,559-item rows and FLEURS rows of both 50 and 871 items. Pins are incomplete:
  `model_revision` is filled only on the stock Common Voice `small` row and is blank on the
  fine-tuned and FLEURS rows. That `small` row has 75.58% normalized WER and 27.52% normalized CER,
  RTF 2.369 on 4 logical CPUs, dated 2026-10-06, with a reference ZWNJ count of zero. These are
  archived observations only; no claim that the cohort, weights or result are reproduced. The two
  corpora differ in orthographic convention (ZWNJ) and must not be pooled. [R]
- [Factory](../../src/yazses/stt/factory.py) checks engine/model/language compatibility,
  exposes resolved engine/fallback and wraps Persian normalization. Therefore a factory
  result may already be normalized, NOT decoder-raw. If no approved observation seam
  exposes raw text, label it unavailable, and do not infer raw CER from final text.
  [Persian normalizer](../../src/yazses/postprocess/persian_text.py) maps Yeh/Kaf/Alef
  Maksura, preserves valid interior U+200C, strips embedding/override/isolate controls
  even inside protected spans, but does not strip LRM/RLM in its stated control regex.
  Generic cleanup and command classification still need separate observation. [R]
- [Polyglot router](../../src/yazses/polyglot/router.py) is dormant without a configured
  adapter path; no adapter supplied in this research. Script tags are not LID or proof
  of bilingual ASR. Compare multilingual Whisper fixed-language vs auto, not an
  imaginary active Polyglot arm. #258 owns the accent-vs-switch scientific question;
  this design cannot settle it from unlike speakers/corpora. [R/D]
- [v2.48.0, 2026-11-02](../../docs/releases/v2.48.0.md) records non-Latin calculator
  replacement, dictionary false matches, regional-tag failure, Persian question-mark
  sentence boundaries and non-English meeting/file language mismatch. Re-test those
  behaviors as existing regressions, not feature requests. The #517
  [Persian injection matrix](../../docs/contribute/persian-injection-matrix.md)
  records 19 code-point exact fixtures on Windows 11 22H2 / YazSes 2.43.2 / Tk only;
  visual checks and Linux/macOS remain unverified there. The
  [Mandarin hardware matrix](../../docs/research/mandarin-platform/README.md)
  reports no submitted platform evidence. Use the existing harness and
  campaign tasks, not another injection implementation. [R]

### 8.2 Rights and leakage register: updated primary-source audit

Sources are landing pages, cards, abstracts and repository metadata, not full licence contracts or
downloaded artifacts. A release or revision identifies a candidate; an executable manifest still
requires SHA-256 of the local bytes. No acquisition or publication is authorized by this table.

| Candidate and pinned reference | Evidence and limitations | Decision |
| --- | --- | --- |
| [FLEURS, 70bb2e84b976b7e960aa89f1c648e09c59f894dd](https://huggingface.co/datasets/google/fleurs/tree/70bb2e84b976b7e960aa89f1c648e09c59f894dd) (head of `main`, 2026-05-15), [paper](https://arxiv.org/abs/2205.12446), `data/fa_ir` and `data/cmn_hans_cn` | CC BY 4.0; parallel read sentences, not spontaneous or switched. Record attribution/changes. Verify available group IDs, `raw_transcription` vs `transcription` and exact test manifest; parallel translated prompts are not independent language evidence. An earlier draft pinned `e0b1862d`, which still resolves but is not in the listed history of `main`; do not use it. | Adopt conditionally for matched monolingual checks; descriptive until group evidence clears. |
| [Common Voice Scripted Speech 28.0, Persian](https://mozilladatacollective.com/datasets/cmxnwxorm00fh07o0a1fs7a55), `cv-corpus-28.0-2026-12-04`, released 2026-12-14 ([changelog](https://github.com/common-voice/cv-dataset/blob/main/datasets/scripted-speech/CHANGELOG.md)) | CC0-1.0, 10.53 GB; the page forbids attempting to identify speakers and forbids re-hosting or re-sharing. 27.0, the previous candidate, now shows "Dataset removed" (no reason seen), so do not plan on an old release staying available. The 28.0 changelog reports that vote-counting fixes moved clips out of validated (5.6 h for `fa`), so splits and hours are not comparable with older releases. Verify terms, split membership and clip dates per release. Do not upload hashes/IDs or derived row-level exports without rights approval. A new packaging date is not a new recording date. | Conditional local-only independent read-speech comparison; no account signup/download here. |
| [Neyshekar v6.0](https://huggingface.co/datasets/shekar-ai/Neyshekar/tree/781130530b8e229699122d4eba89721d1e5e521a) (revision `781130530b8e229699122d4eba89721d1e5e521a`), released 2026-09-01; [author page](https://amirivojdan.com/projects/neyshekar/), [paper](https://arxiv.org/abs/2609.14542) | CC0 1.0; the card asks users not to try to identify contributors and the author page prohibits it. Predefined per-speaker splits and `speaker_id`: train 58,244 clips / 134 speakers, validation 1,886 / 26, test 2,149 / 30 (3.88 h). The author says the May 2026 v4 snapshot had misaligned audio-transcript pairs and was replaced by v4.1, so do not mix releases. Validate actual splits, token totals, text overlap, text review and file hashes; 30 meets the proposed speaker floor, not proof of adequate power. Recording dates and training exposure are not proved. | Prioritize v6.0 as the local Persian test after rights and integrity checks; resolves the earlier *missing split documentation* only, not the inferential gate. |
| [AISHELL-1 SLR33](https://www.openslr.org/33/), 2017, 14.5 GiB data archive | Publisher page lists Apache-2.0 and academic-use wording. 400 speakers across accent areas overall, not assumed in test. Separate LDC distribution has separate terms; do not conflate. | Defer pending owner/rights clarification; record exact archive digest. |
| [ASCEND](https://huggingface.co/datasets/CAiRE/ASCEND), [revision history](https://huggingface.co/datasets/CAiRE/ASCEND/commits/main), revision `737e9800ae31be9932ba8464c80366559bd28424`, 2024-07-16; [LREC June 2022](https://aclanthology.org/2022.lrec-1.788/) | Dataset CC BY-SA 4.0 (paper's licence is not dataset's). 10.62 h spontaneous zh/en, paper reports 23 bilingual speakers; card IDs reach 26. 8:1:1 split is not proof of speaker-disjointness; check actual unique speakers/sessions. ShareAlike obligations on adapted material, no corpus exports. Prior #503 ASCEND probe means known development exposure; quarantine previously used IDs or treat whole source exploratory if IDs unrecoverable. | Conditional local exploratory zh-en; not sufficient for speaker-level inference. |
| [Perle-ai ASR Code Switch](https://huggingface.co/datasets/Perle-ai/ASR_Code_Switch), [fa-en file tree](https://huggingface.co/datasets/Perle-ai/ASR_Code_Switch/tree/main/data/persian_english), revision `1cc5950241e02500c43e39e8f37cce93c2dca5fb`; [authors, 2026-05-18](https://arxiv.org/abs/2605.19069) | Newly identified since November note; MIT label, 300 selected fa-en items per paper, single train split in card, no verified speaker/session groups. Selection depends on commercial LLM difficulty scores; model-selection bias and underlying voice/text rights unresolved. Do not inspect sample transcripts in cloud, invoke their scoring APIs or infer that MIT metadata licenses every recording. Full immutable revision/date and origin/consent need verification. | Defer; promising fa-en diagnostic only if rights cleared and group/contamination audit passes. Never call it independent held-out evidence merely because authors call it a benchmark. |
| [PartAI PSRB](https://huggingface.co/datasets/PartAI/PSRB/blob/main/README.md), 2025 card | Research/education-only terms; collected media (news, shows, podcasts etc.); upstream anonymization claim is not permission or independent check. | Reject for initial permissive suite. |
| [PARSA-Bench](https://huggingface.co/datasets/MohammadJRanjbar/PARSA-Bench), 2026 card | CC BY-NC-SA 4.0 (repository tag; access is gated and the card was not re-read 2026-12-25). Read 2026-12-09: mixes CV/ParsVoice, synthetic and web excerpts; switch detection is not ASR transcription. | Reject for initial suite; no duplicate sampling or web-audio scraping. |
| [FarsDat ELRA-S0112 v1.0](https://catalogue.elra.info/en-us/repository/browse/ELRA-S0112/), available since 2001-07-10 | Paid, distinct end-user/commercial terms. | Defer; no purchase. |
| Original synthetic strings | No source utterances, identities or recordings; use repository-compatible licence or owner-approved CC0 dedication, no external TTS. | Adopt now as text-only conformance fixtures, never human/acoustic accuracy evidence. |

Freeze local corpus archive and file digests, exact manifest, licence/terms snapshot and review
date before any measurement. For Whisper, [Radford et al., ICML July 2023](https://proceedings.mlr.press/v202/radford23a.html)
describes large-scale weak supervision on internet audio. The complete training inventory is not
established here. Every old public-corpus cell is potential pretraining exposure unless stronger evidence is
available; a later release alone does not clear exposure (particularly Common Voice repackaging).

Before locking a cohort: remove identical PCM hashes and duplicate source IDs; quarantine
near-duplicate normalized references across development/test and datasets (parallel translated
prompts tracked by shared concept group, not counted as independent). Group by speaker/session
and prompt family; if any known overlap exists, hold out the entire connected group, log exclusion
counts before scoring. Use official test splits and dev-only calibration; never tune vocabulary,
prompt, normalizer, route threshold or model on test. Fresh original text-only cases are leakage
resistant only for testing text conformance; future fresh synthetic audio needs separately approved
local TTS, voice-model rights and reproducibility. No participant recruitment or consent activation.

### 8.3 Executable comparison matrix (proposed; no runs)

| Cell | Cohort / condition | Primary; secondary |
| --- | --- | --- |
| FA-R1 | Neyshekar v6.0 test, separately formal/informal as tagged; no inferred accent | fa-eval-v1 WER; raw CER, normalized CER, ZWNJ/technical exactness |
| FA-R2 | FLEURS fa_ir official test; CV v28.0 test separately if permitted | same metrics, per-corpus reference policy |
| ZH-R1 | FLEURS cmn_hans_cn test; separate Simplified and Traditional delivery targets | punctuation-aware CER (§2; new profile ID, see §8.4); raw, punctuation-stripped and script-normalized CER |
| ZH-CS | ASCEND approved held-out subset or exploratory if exposure unresolved | MER (Han character / Latin word); per-script errors, English-token preservation, switch metrics |
| FA-CS | existing fa-en-cs-v1 six categories; synthetic text first; Perle only if cleared | MER whitespace units; FA CER, English exact tokens, boundary and transliteration diagnostics |
| TECH | original fa/en and zh/en technical prompts, short commands as literal text, versions, paths and symbols | protected-span exact match, separate case/digit/punctuation and script fidelity |
| DELIVERY | fixed synthetic input through existing injection harness; two local receiving apps per backend | code-point equality, visual bidi, target/focus and command disposition |
| NEG | generated silence/empty text (if separately approved), unsupported .en+fa/zh, missing input/model, invalid fallback/timeout, focus lost | explicit outcome/coverage and zero unintended side effects |

Start stock multilingual `small` CPU int8. Exact baseline candidate verified on the
[Systran tree](https://huggingface.co/Systran/faster-whisper-small/tree/536b0662742c02347bc0e980a01041f333bce120):
`536b0662742c02347bc0e980a01041f333bce120`, MIT label, about 486 MB
download, same revision recorded in historical CSV. Actual local weight/tokenizer/config digests
are **unknown**, mandatory before a run. Compare multilingual base, small and optionally
medium/large-v3-turbo/large-v3 only once each exact converted checkpoint revision, licence,
fit and capability are approved. Reuse #503 promotion rule; no new model recommendation.
English-only models are negative guards, not language candidates. Defer Qwen3-ASR-0.6B,
specialized Persian conversions and adapter training to respective model issues pending immutable
weight licence/training inventory, hardware and packaging. No vendor leaderboard comparison.

Lock at main `ad0420a7` (Git blob SHA `1749fd764ffe64341737697c031bc8baa4d452fa`,
not the required SHA-256): faster-whisper 1.2.1, CTranslate2 4.8.1, PyAV 18.1.1,
huggingface-hub 1.23.0, JiWER 4.0.0, opencc-python-reimplemented 0.1.7,
whisper-normalizer 0.1.15, NumPy 2.4.6, psutil 7.2.2, regex 2026.6.28. These are
observed resolution entries, not verified installation or full transitive rights clearance.
Primary references: [Whisper v20250625](https://github.com/openai/whisper/tree/v20250625)
MIT code/weights; [faster-whisper v1.2.1](https://github.com/SYSTRAN/faster-whisper/tree/v1.2.1)
MIT; [CTranslate2 v4.8.1 (2026-07-03)](https://github.com/OpenNMT/CTranslate2/releases/tag/v4.8.1)
and [licence](https://github.com/OpenNMT/CTranslate2/blob/master/LICENSE) MIT;
[JiWER 4.0.0](https://github.com/jitsi/jiwer/blob/master/pyproject.toml) Apache-2.0;
[OpenCC reimplementation 0.1.7 (2023-02-11)](https://pypi.org/project/opencc-python-reimplemented/0.1.7/)
Apache metadata; it chooses first conversion when ambiguous. Pin exact installed dictionary
files and conversion direction (s2t/t2s), inspect wheel licence and all transitive package licences
(e.g. native PyAV/FFmpeg build) before distributing anything. No runtime dependency additions.

Proposed controlled settings: same signed-off snapshot, PCM 16 kHz mono float32 input
derived deterministically from pinned source, actual source/decoded PCM hashes, same segmentation,
beam 5, temperature 0 (no fallback sampling), condition_on_previous_text false, task transcribe,
no external prompt/vocabulary/adapter/translation, no hidden language-changing fallback. Fixed
fa/zh vs auto on identical mixed clips; evaluate separately and log actual language. If product
defaults differ, separate product-profile arm with all effective settings recorded, not silently
mixed. Record postprocessor and command settings, VAD and streaming on/off, thread counts
(1 and 4 where available), actual compute type and load path. Compare all arms on exact locked
manifest; seeded speaker-stratified pilot (up to 200 clips, max 30 per speaker selection cap for
pilot only), then complete official test sets where feasible. Pilot estimates descriptive; no
selecting easy clips after decoding. Repeat three fresh processes on each target, log all failures.
The existing #793 strict analyzer must reject mismatched cohort, unknown identity, missing rows
or incompatible metrics; successful empty hypotheses count all deletions, timeouts remain failures.

### 8.4 Four-stage scoring and text-delivery contract

Define A = decoder-raw (only if observed), B = language-normalized text, C = actual final
pre-injection payload after enabled generic postprocessing/command gate, D = actual receiving
application logical Unicode sequence. Capture boundary provenance separately from the result.
Compute A/ref, B/ref and C/ref on the same spoken reference only where comparable; also
score C against a frozen written target (ITN or punctuation may intentionally differ from spoken
reference). D/C is delivery integrity, not WER. When commands legitimately prevent delivery,
mark outcome `held` or `no_delivery`, not empty text success; unintended command or focus
change is a failure. No terminal/shell commands executed; use isolated text receivers only.
Report first differing stage for every critical synthetic failure. If A cannot be observed,
report `unavailable` and don't attribute loss to ASR.

WER/CER/MER = (S+D+I)/N pooled over reference units, no cap at 100%; raw exact code
points incl. spaces and punctuation; Persian primary WER whitespace splitting (ZWNJ inside),
CER code points incl. spaces/ZWNJ, fa-eval-v1 only documented canonical mappings, NFC,
whitespace (as the historical `fa-eval-v1` module did, which also kept bidi marks and digit forms).
Protect technical spans in written fidelity; separately test whether the frozen metric mapping
changes them. Raw Chinese CER incl. spaces as diagnostic; §2 Han whitespace-deleted
punctuation-aware primary and punct-stripped/script-folded views are separately named.
The historical `zh-eval-v1` is **not** that profile: its `punct` and `normalized` views also apply
NFC, fold full-width ASCII and four half-width CJK punctuation marks, **casefold Latin**, and delete
whitespace (`normalized` then drops punctuation). Keep that ID for that behaviour and give the
case-preserving profile proposed here a new, approved ID. In particular T03 below is an error in the
raw view and in the proposed profile, but scores 0 under `zh-eval-v1`. For mixed zh-en MER, split Han characters individually and Latin runs into
words even without adjacent spaces; preserve digits and punctuation as declared frozen units.
fa-en uses existing whitespace MER and tie rules. All scoring symmetric, case-sensitive unless
named separately; no global lowercasing, NFKC, numeral folding, phonetic transliteration or
whitespace removal in delivery score. Native reviewers freeze exact punctuation, neutral tokens
and accepted orthographic alternatives before scoring; version the whole tokenization algorithm.

Report aligned ZWNJ TP/FP/FN and precision/recall with null for undefined, exact protected
span count / expected count (case, order, multiplicity, punctuation), Yeh/Kaf mismatch counts,
Han target-script mismatch (don't count script-common characters as wrong), digit value and
digit form separately, and unexpected bidi controls by code point. Logical sequence equality
and human visual verdict remain separate. [UAX #15 rev 58, 2026-08-12](https://www.unicode.org/reports/tr15/tr15-58.html)
distinguishes NFC from compatibility forms; [UAX #9 rev 52, 2026-09-01](https://www.unicode.org/reports/tr9/tr9-52.html)
addresses display order. Pin actual Python unicodedata version, segmenter/dictionary file hashes
and exact rules; do not imply CPython implements Unicode 18 from citation alone.

For switches, the §4 script alignment is a reproducible proxy only; true language tags require
native adjudication, including loanwords and mixed-script tokens. Freeze aligned language spans
and boundary IDs independent of model, report matched switch boundaries / reference boundaries,
false boundaries and boundary precision/recall, exact minority-language tokens, direction of
switch, frequency (single, clause, rapid). Under a deletion or inserted span, count missed/extra
boundaries with frozen alignment; ambiguous ties use §4. If no reference tags, boundary scores
unavailable, not zero. To address #258 eventually: paired same-speaker matched topics,
durations, channel and reference lengths, monolingual L1 and L2 vs within-utterance switches,
self-declared accent groups only with consent; mixed-effects or speaker-block paired contrasts
with uncertainty. Public unrelated monolingual and mixed corpora cannot establish dominance
or causality. No human study authorized in this task.

### 8.5 Additional synthetic oracles (invented text only)

The earlier §3 vectors remain unchanged. The following add technical and postprocessor
attribution, not ASR results. Example strings are non-executable receiver text.
All exact comparisons are logical Unicode strings, with explicit escapes interpreted as
code points, not literal backslashes. Expected results are proposed invariants; run against
actual code before asserting existing behavior.

| ID | Input / output or fixture | Oracle |
| --- | --- | --- |
| T01 | `می\u200cخواهم Python 3.12` vs `میخواهم Python 3.12` | 1 deletion / 20 code points; 1 substitution / 3 whitespace words. ZWNJ recall 0, Python and 3.12 exact. |
| T02 | `کتاب API` vs `كتاب API` | raw 1 substitution / 8 code points; fa letter mapping removes this in normalized view; API exact. |
| T03 | `我用Python写` vs `我用python写` | Han+Latin MER 1 substitution / 4 tokens; CER 1 substitution / 9 code points; identifier failure despite same spoken name. |
| T04 | `版本 3.12` vs `版本 3.21` | raw 2 substitutions / 7 code points; technical span exact 0/1 (unit cost tie-break). |
| T05 | C=`我用 VS Code`; D=`我用 VS Code` | delivery exact, independent of unknown A/ref. |
| T06 | C=`می\u200cروم`; D=`میروم` | injection fail (U+200C missing, 1 D / 6 code points), not ASR error. |
| T07 | A=`كتاب`; B=C=D=`کتاب`, ref=`کتاب` | raw CER 1/4; normalized/final CER 0; delivery exact. |
| T08 | A=B=`سال 1403 - 1404`; C=`-1` | v2.48 calculator regression: fail semantic/critical-span preservation. Expected C not replaced by a scalar. |
| T09 | non-Latin pair `کتاب` vs `درخت` | do not score as perfect mishearing solely because ASCII phonetics empty; no unrelated dictionary replacement. |
| T10 | `fa-IR` and `zh-TW` capability checks | region aliases resolve supported language on multilingual model; .en plus either rejected/diagnosed, no English fallback counted as success. |
| T11 | `خوبی؟ بعداً` | sentence segmentation recognizes U+061F, no unintended cross-sentence deletion; classification tested in pure seam, never execute a command. |
| T12 | C=`/tmp/demo.py\nAPI_v2\n你好\nمی\u200cروم`; D with CRLF or different casing | delivery fail on any changed code point (explicit optional transport normalization is a separate profile). |
| T13 | A=`https://example.invalid/a\u202eb` | strip U+202E at production normalization where documented; no hidden override reaches C; raw error retained. Unexpected RLM/LRM reported separately, no global removal. |
| T14 | C=Simplified `我们`; D=Traditional `我們` | 1/2 delivery mismatch, even if script-folded CER=0. |
| T15 | no speech successful empty vs timed out vs wrong target | distinguish empty success, timeout and focus failure; no unintended injection; speech denominator unaffected per #793. |
| T16 | C=`👩‍💻`; D=`👩💻` | 1 deletion / 3 code points (ZWJ), visual and code-point integrity independent. |
| T17 | `این PR را merge کن`, `请 review 这个 PR` | original rapid-switch/technical reference; native review before acoustic use; no shell action and no inferred script=language tag. |

T01 exact reference length is 20 code points (8 for می‌خواهم, one separator, 6 for Python,
one separator, 4 for 3.12). T02 is 8; T03 is 9; T04 is 7. These arithmetic checks
are synthetic expectations, not claims the current repository implements the oracle.
Use rational counts rather than formatted percentages and keep inherited P1-H5 vectors.

### 8.6 Offline operation, cost and decision gates

Human operator separately prepares approved corpus/model snapshots and locked wheels in a
local workspace; never hand audio or reference transcripts to cloud agents. Run with local
absolute snapshot paths, HF_HUB_OFFLINE=1, HF_DATASETS_OFFLINE=1 where applicable, no
remote dataset code or remote inference, deny network at OS boundary and independently verify
zero attempted/actual egress (environment variables alone do not prove this). Missing files fail
closed, no fetch fallback. No personal data in logs, issue comments, screenshots or attachments.
Retain local raw evidence encrypted/access-controlled only with rights; synthetic-only counts
projection in this first slice. No publication or participant collection.

| Profile (proposal, existing hardware only) | Cost/limitation to record |
| --- | --- |
| Linux x86_64 4 logical cores / 8 GB | CPU int8 baseline first; actual model fit, system RAM headroom, cold/warm times; historical CV row demonstrates slow RTF on one host, not a budget guarantee. |
| Linux x86_64 8+ logical cores / 16 GB | X11 and GNOME/KDE Wayland separately; record actual injector, layouts, compositor, clipboard behavior, permissions; no automatic equivalence. |
| Windows x64, macOS Apple Silicon where available | Record exact OS/CPU/RAM/package, accessibility permissions, native input method, actual compute type, cold/warm, target apps; missing devices remain unverified. Do not buy hardware or switch to paid cloud. |
| Other architectures, GPU and Android | Out of initial comparison; separate future profile, no claims. |

Record p50/p95 decode, key-release-to-final-payload and key-release-to-receiver, streaming
first partial/stable final if enabled, RTF = decode wall seconds/audio seconds, cold load,
peak process-tree RSS with sampling method plus native high-water when supported, CPU
core-seconds = user+system CPU time including children, installed/cache bytes and energy
proxy (core-seconds; actual joules only if calibrated). Report timeouts/censoring and #793
minimum 20 completions for p95; no latency zero for missing stage. For planning only, 3.88 h
Neyshekar test × RTF 0.5/1/2 = 1.94/3.88/7.76 decode hours per arm/repeat, excluding
load, preparation, output and failures; no RTF prediction. 3 repeats × 3 arms at RTF 1 would
be 34.92 decode hours, so pilot and stop before large run if resource ceiling/rights unmet.
No monetary cost estimate without actual approved resources/tariffs. Pair on same host,
thread policy and sample order; measure each OS separately. Provisional stop: no swap/OOM
or sustained thermal throttling; report resource-limited skips, don't quietly substitute model.
Hardware-specific acceptable latency/RAM and practical quality margins need owner approval.

Pre-register counts, seed, profile, comparison direction and threshold; keep base note floors
30 speakers and 2,000 reference units per inferential cell, fa-en category floor 20 held-out
prompts, report n and group counts. Use #793 proposed paired speaker-block 10,000 resamples,
fixed seed and implementation, 95% delta intervals, no treating repeats as independent.
No population inference with unknown grouping, too few speakers, or unreviewed references.
Report raw and normalized micro scores, per-group distributions, macro diagnostics and
coverage; no pooled cross-language headline. For #503's >=20% relative CER improvement or
>=30% latency/core-cost reduction at non-inferior quality, confirm uncertainty, actual
noninferiority margin and full platform/weight gates with owner before promotion. Zero denominator
relative improvement undefined. Not an approved release threshold.

### 8.7 Review checklist and implementation handoff

Adopt (proposed): reuse frozen fa-eval-v1/fa-en-cs-v1 and historical zh views; extend
#793 strict cohort analyzer with multilingual metric/profile adapters and stage attribution;
adopt local text-only fixtures, conditional FLEURS/Neyshekar priority and existing #517/#503
validation lanes. Defer public corpus acquisition, real model runs, additional engines,
participant study, numerical quality decisions and any new language-support statement.
Reject silent normalizer changes, script-only accuracy claims, model fallback as success,
unlicensed audio, cloud transcript scoring, private-data uploads and publication.

Acceptance for research review (not implemented):
1. Maintainer and native reviewers approve corpus/reference policy, exact metric IDs,
   script/neutral rules and §3 + T01–T17 expected values; fix any contradictory legacy oracles
   in a new labelled profile, not retroactively. Rights ledger closed for any real data arm.
2. Strict analyzer conforms to #793 exact manifest membership, paired identity, coverage,
   failure/zero-denominator and counts-only export. No new generic analyzer in #797.
3. Every synthetic stage fixture is pass/fail with expected stage, code-point differences,
   preserved technical spans and command disposition; 100% exact delivery required on the
   synthetic required strings before claiming support for that backend/app/config. Visual
   verdict separately pending until reviewed on real hardware. No wrong-target or unintended
   command allowed.
4. Any future acoustic results include exact resolved immutable weights/config/dictionary
   hashes, runtime lock SHA-256, corpus archive/PCM/reference digests, reference units, groups,
   licence, seed, complete rows and failure reasons; all raw audio/text stays local. Refuse
   strict comparative report for any unresolved engine or missing cohort.
5. Native review record and #793 reproducibility gate accepted before any inferential claim.
   Report unknown/negative outcomes; no promotion/default change without separate decision.

Work packet, **only after human approval**: re-read AGENTS.md, #797, #793 and the two existing
language protocols. Ask the maintainer first whether to restore the metric modules from
`ba8f0757^` or write new ones, since they were moved out of this repository deliberately. Decide
whether to adapt the existing #793 synthetic analyzer or add tiny pure helper tests alongside it.
Proposed implementation slice is solely synthetic normalizer/tokenizer/alignment and stage-count
conformance with versioned profile manifests, no datasets/audio/weights, no runtime changes, no
config/CLI/IPC changes, no new dependencies, no new feature/ADR. Candidate paths after duplicate
audit: `scripts/asr_multilingual_metrics.py`, `tests/test_asr_multilingual_metrics.py` or existing
reviewed analyzer modules; paths are proposals, not existing files. Reuse the
`scripts/injectmatrix/` fixtures and `tests/test_injectmatrix.py` for model-free verification, not
real OS execution. Follow the project gates in AGENTS.md and report actual command outputs and
unresolved gates. #797 remains open.

**Unknowns:** actual local corpus revision/hash and licence/consent verification (including
Perle source rights and speaker groups, ASCEND prior IDs, CV restrictions, AISHELL wording);
parity of any new scorer with the historical modules (their normalizer rules were read, nothing was run); native review, #793 review status,
raw-stage observability, OS/app delivery and resource fit; no empirical model or language
ranking. This addendum advances the executable design and records current evidence,
not a new benchmark result.
