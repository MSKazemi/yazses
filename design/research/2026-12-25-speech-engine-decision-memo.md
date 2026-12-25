# Decision memo: speech engines, presets and engine advice (synthesis of #792 to #797)

**Date:** 2026-12-25
**Status:** Research synthesis (not a decision). Proposals only; every decision here is the
owner's. ADR-030 freeze unchanged. No code, default, dependency, config key or model pin changes.
**Tracking:** [NEXT-ASR-07 #798](https://github.com/MSKazemi/yazses/issues/798), parent
[#787](https://github.com/MSKazemi/yazses/issues/787). The default-engine decision stays in
[#645](https://github.com/MSKazemi/yazses/issues/645).
**Repository baseline:** `main` at `ad0420a7`.
**Method:** reading the notes listed in section 2. Nothing was installed, downloaded, run or
measured for this memo, and no upstream page was re-read. Every figure is copied from the note
or page named beside it.

## 1. Answer

The question in #798 is which candidate, if any, earns a supported optional backend, a better
preset, or a change to engine advice.

| Question | Proposed answer |
|---|---|
| A new supported optional backend? | **None.** No candidate runtime or model has a YazSes measurement. |
| A new default engine or model? | **No.** [ADR-034](../adr/adr-034-parakeet-recommendation.md) (Proposed) already says the evidence does not support it. |
| A better preset? | **Not yet.** `beam_size = 2` is the nearest candidate (section 4.2). The accepted [ADR-036](../adr/adr-036-speech-profiles.md) profiles need no change. |
| A change to engine advice? | **Possibly, and only for Parakeet:** ADR-034's B1 and B2, with the caveats in section 3. The decision belongs to #645. |
| What to fund first? | Identity checks in the evaluation harness. Until a run can show which weights, precision and device it used, later comparisons cannot be trusted. |

## 2. Inputs

The first column is on `main`. The December additions are on unmerged branches, so they are
linked by commit and can still change in review. "Re-checked" refers to the branch authors'
dates, not to this memo.

| Question | Note on `main` | December addition (unmerged) | What the addition changes |
|---|---|---|---|
| #792 provenance | [shipped runtimes and checkpoints](2026-11-06-offline-asr-runtime-and-provenance-audit.md), [candidate survey](state-of-the-art/2026-11-03-local-asr-runtime-provenance.md) | [`a8878230`](https://github.com/MSKazemi/yazses/blob/a887823046fbcb5f742bc4cd0a5bd66806f039df/design/research/2026-11-06-offline-asr-runtime-and-provenance-audit.md) section 4 | Unpinned Parakeet weights have moved; a failed INT8 load can leave a different precision under the same engine name; newer upstream releases; a candidate freeze |
| #793 protocol | [protocol](2026-11-03-pinned-offline-asr-evaluation-protocol.md), [ADR-033](../adr/adr-033-reproducible-asr-evaluation-gate.md) (Proposed) | [`bc3a6d63`](https://github.com/MSKazemi/yazses/blob/bc3a6d63790c8c76a21e8eadf0fd93f0b92d0811/design/research/2026-11-03-pinned-offline-asr-evaluation-protocol.md) section 10 | The harness is partly conformant; a strict analyzer is specified |
| #794 quantized models | [quantization note](2026-11-05-small-quantized-asr-models-and-gguf-runtimes.md) | [`5196fb2c`](https://github.com/MSKazemi/yazses/blob/5196fb2cde69543ddc5ed8d6737f51cde9f3ad21/design/research/2026-11-05-small-quantized-asr-models-and-gguf-runtimes.md) section 9 | `int8_float32` is probably not a separate CPU arm; file sizes and pins; same-checkpoint pairs and proposed thresholds |
| #795 accelerators | [accelerator note](2026-11-05-local-accelerator-backends-for-offline-asr.md) | [`61bca934`](https://github.com/MSKazemi/yazses/blob/61bca9349d04cda04cb42ea2fd14406525dab10b/design/research/2026-11-05-local-accelerator-backends-for-offline-asr.md) section 11 | Parakeet can be expected to use a GPU even with `device = "cpu"`; experimental MPS upstream; device-failure reporting partly fixed |
| #796 streaming | [assessment](2026-11-03-streaming-endpointing-and-commit-safety.md), [proposed boundary](2026-11-03-proposed-adr-streaming-delivery-boundary.md), [focus and caret packet](2026-11-06-streaming-commit-cancel-focus-policy.md) | [`1bd219e3`](https://github.com/MSKazemi/yazses/blob/1bd219e3fafbaa2e93f0852dcea33f2cfe9e3a07/design/specs/streaming-commit-replay-protocol.md) section 9 | Part of the replay plan is implemented; the oracle cannot certify a multi-burst session; the recording cap ends a capture without a release |
| #797 multilingual | [design](2026-11-05-multilingual-accent-and-code-switch-evaluation-design.md), [addendum](2026-11-06-multilingual-evaluation-protocol.md) | [`acd262ab`](https://github.com/MSKazemi/yazses/blob/acd262abfb62fe3d72c743541434517b687cae9d/design/research/2026-11-06-multilingual-evaluation-protocol.md) section 8 | A newer Persian test candidate with speaker splits; an executable matrix and stage-by-stage scoring |

Also used: [Moonshine v2 spike](2026-11-20-moonshine-v2-upgrade-spike.md),
[transcribe.cpp file tier (proposed)](2026-11-20-proposed-adr-transcribe-cpp-file-tier.md),
[decode latency](2026-11-20-dictation-latency-decode.md),
[landscape](2026-11-19-offline-voice-tech-landscape.md) and
[benchmarks](../../docs/benchmarks.md).

## 3. What the baseline evidence says

From [benchmarks](../../docs/benchmarks.md): 200 LibriSpeech utterances per split (read
audiobook speech), int8 on CPU, one 16-vCPU Xeon VM. These runs predate ADR-033 and do not
meet its gate.

| Engine / model | WER `test-clean` | WER `test-other` | RTF | Peak RSS | Weight download |
|---|---|---|---|---|---|
| `base.en` (default) | 4.01 % | 9.46 % | 0.042 | 342 to 344 MB | 145.2 MB |
| `small.en` | 2.66 % | 5.59 % | 0.092 | 618 MB | 483.5 MB |
| `parakeet-tdt-0.6b-v2` | 2.06 % | 2.88 % | 0.050 | not measured | 646 MB (INT8, 2026-12-25) |
| `moonshine/base` | 3.17 % | 8.04 % | 0.023 | not measured | 247 MB (FP32) |

WER and RTF are from the Xeon runs. Peak RSS is from a different machine (Ryzen 5 PRO 4650U,
module import plus one model, one short clip), so do not compare it across columns as one
experiment. Download sizes are host-published figures from the #794 addition.

Caveats that apply to any advice built on this table:

- **The Parakeet figure may describe weights a new user no longer gets.** The conversion
  repository changed its INT8 files on 2026-12-20 and 2026-12-23, and YazSes pins no revision.
  Neither set was compared (#792 and #794 additions).
- **An "INT8" Parakeet may not be INT8.** `stt/parakeet.py` falls back to default precision if
  the INT8 load fails, which also fetches about 2.5 GB instead of 646 MB.
- **A "CPU" Parakeet may not run on the CPU** when a CUDA or DirectML ONNX Runtime wheel is
  installed. Read from source by the #795 addition, not run.
- Parakeet v2 is English-only and ignores `initial_prompt`, so prompt-based vocabulary priming
  is lost (ADR-034).
- No committed measurement covers spontaneous speech, accents, names, code identifiers,
  silence, or release-to-final time for Parakeet.

## 4. Decision matrix

"Unmeasured" means no YazSes measurement exists. **Cost-weighted error** (errors scored by
consequence, [ADR-021](../adr/adr-021-invest-in-error-cost.md)) has not been measured for any
row, including the shipped default, so it has no column: it cannot separate candidates today.
**User demand** is also unestablished for every row. The notes cite no request that a specific
new engine, quantization or accelerator would answer;
[ADR-030](../adr/adr-030-agent-era-direction.md) describes demand for long, private dictation
into agents, which is not a request for a particular engine.

### 4.1 Engines, runtimes and models

| Candidate | Accuracy | Latency and memory | Portability | Dependency and licence | Verdict |
|---|---|---|---|---|---|
| Keep faster-whisper `base.en` int8 CPU | baseline (section 3) | baseline; encoder cost is nearly fixed per burst | Linux, macOS, Windows | base install | **Keep** |
| Parakeet v2, existing opt-in | better on read speech | RTF close to default; RSS and cold load unmeasured | optional extra | `onnx-asr`; CC BY 4.0 | **Keep opt-in.** Advice is #645's call |
| Parakeet v3, native runtime (NeMo-Speech.cpp, parakeet.cpp) | unmeasured | unmeasured | native binary per platform, not packaged | runtime Apache-2.0 / MIT; weights CC BY 4.0; notices unreviewed | **Research first** among new runtimes (#792); no integration |
| `moonshine-voice` (v2) | unmeasured here | unmeasured; streaming design | no Intel macOS wheel; macOS 15 floor on arm64 | MIT for the English models; changes the egress and manifest rows | **Defer** until the spike's measurement and platform checks |
| distil-small.en through the existing path | unmeasured | 332.3 MB weights, more than twice `base.en` | as faster-whisper | MIT | **Defer** |
| whisper.cpp, sherpa-onnx as ASR host | unmeasured | unmeasured | new adapter; native build for whisper.cpp | MIT / Apache-2.0; sherpa-onnx per-model licences unread | **Defer** |
| transcribe.cpp for finished files only | unmeasured | unmeasured; 1.5 to 1.6 GB for the Granite files | wheels for five targets; none for Windows ARM64, musl, FreeBSD | MIT runtime; Apache-2.0 models listed; pre-1.0 | **Defer.** Conditional proposal already written |
| Nemotron streaming 0.6B models | unmeasured | unmeasured | native runtime | NVIDIA Open Model License or OpenMDW-1.1, unreviewed | **Hold** for licence review |
| Nemotron 3.5 Transcribe 30B-A4B | unmeasured | about 20.5 GiB of files | not a laptop tier | OpenMDW-1.1 | **Reject** for the CPU-first baseline |
| Any accelerator backend | unmeasured | unmeasured | each vendor and OS differs | two CUDA wheels alone about 1.3 GB compressed, proprietary | **Defer**; reject auto-enable or mandatory |
| Cloud transcription | not assessed | not assessed | not assessed | breaks AGENTS.md rule 1 | **Reject** |

### 4.2 Presets (existing engines, no new code)

| Preset change | Evidence | Verdict |
|---|---|---|
| `beam_size` 2 as the `base.en` default | Benchmarks: paired, beam 2 and beam 5 differ by 0.000 points on clean audio. Latency note: saving was 6 to 20 % in one run and ranged from 7 % faster to 3 % slower in a second; some transcripts change by punctuation | **Candidate.** Needs a paired rerun on pinned inputs and release-to-text p95 |
| `cpu_threads` equal to physical cores | Faster in one run, mixed in another, one two-core machine | **Defer** until a second and third CPU |
| `without_timestamps` for dictation | 0 to 8 % across two runs; changed a word on one of three clips | **Defer** |
| Lower-precision pairs (Whisper `float32` control, Parakeet FP32, Moonshine int8 or 4-bit) | Sizes only; accuracy and RSS unmeasured | **Study**, after identity checks |
| Decode warm-up | Costs about 1.9 s, no measured benefit | **Reject** |
| Fallback or profile that turns on Parakeet | ADR-036 excludes it before the ADR-033 gate | **No change** |

### 4.3 Streaming and languages

These are not engine choices yet, and neither supports a claim today.

- **Streaming:** keep it off by default. A faster or append-only model does not make typing
  partials into another application safe. Silence must not end a held key.
- **Languages:** no new support claim. The #797 notes find no language with a public
  evaluation set and reviewed references that can back an inferential number.

## 5. Proposed ADR outline: "Speech-engine posture after the 2026 research round"

This is an outline inside a research note, not a numbered ADR. The owner may instead conclude
that ADR-033, ADR-034 and ADR-036 already cover it and no new record is needed. **That is the
recommendation here:** accept or reject those existing records first.

**Context.** Sections 3 and 4.

**Options.**

| Option | Content | Cost |
|---|---|---|
| **A. No-go** | Keep today's engines, defaults and advice. Run no study. Record the deferrals | None. The unpinned-weight, precision and device caveats remain unaddressed |
| **B. Evidence first** (proposed) | Accept ADR-033; build the strict analyzer; then run one small pilot | Maintainer review time and local model preparation; possibly an inconclusive result |
| **C. B plus Parakeet advice now** | ADR-034 B1 and B2 while the pilot is pending | Advice rests on read-speech figures from weights that may have changed |
| **D. Adopt a new backend now** | Add an engine or accelerator before measurement | Rejected: conflicts with ADR-030 and ADR-033 |

**Proposed decision (B).** No new engine, accelerator or default. New comparative claims pass
the ADR-033 gate. A candidate is reconsidered only when all of these hold:

1. Weights, conversion, precision, provider and runtime are identified, and a mismatch or
   fallback invalidates the arm.
2. Paired accuracy is non-inferior on a pinned cohort, with failures kept in the counts. The
   margins (ADR-033: +0.5 points WER, 20 % p95) are unapproved placeholders.
3. It improves something a user notices on named hardware: release-to-text time, memory,
   download, or a language.
4. Licence, platform coverage and egress are reviewed, and it stays an optional, lazily
   imported extra that is off by default.
5. ADR-030 permits the delivery work.

**No-go case.** If the pilot shows no gain on point 3, if identities cannot be attested, or if
nobody supplies the hardware or licence review, close with option A and record the negative
result. That is a complete outcome.

**Consequences.** Fewer candidates in flight. Upstream releases move faster than this process,
so pins in the research notes will age and must be refreshed before any run.

## 6. Delivery follow-ups (proposed; none filed or authorized)

In suggested order. Each needs its own authorization; `src/` changes are outside the research
class.

| # | Follow-up | Kind | Source |
|---|---|---|---|
| F1 | Strict synthetic result analyzer with identity and fallback rejection, extending the existing paired bootstrap | `scripts/` and tests | #793 section 10, #792 A0 |
| F2 | Make `device = "cpu"` mean CPU for Parakeet; show resolved device, compute type and precision in `status`; validate `[stt] device` | small `src/` fix | #795 section 11 |
| F3 | Decide whether a failed Parakeet INT8 load may fetch the FP32 model; relates to [ADR-035](../adr/adr-035-model-download-policy.md) | owner decision, then `src/` | #794 section 9 |
| F4 | First pilot, one of: same-checkpoint precision pairs (#794), or Parakeet v3 ONNX against NeMo-Speech.cpp (#792) | local run | section 7, decision 3 |
| F5 | Laptop measurement of Parakeet against `base.en`: WER, release-to-text, cold load, peak RSS | local run | ADR-034 |
| F6 | Separate dependency refresh (CTranslate2, ONNX Runtime, `onnx-asr`), one package at a time, never mixed into a model comparison | lock change | #792 section 4 |
| F7 | Staged mode with streaming: no external partials | safety fix | #796 |
| F8 | Synthetic multilingual scoring and delivery fixtures on top of F1 | `scripts/` and tests | #797 section 8 |

F2 and F7 address behaviour of the product today and do not depend on any engine choice.

## 7. Open owner decisions

1. **ADR-033:** accept it as the gate for new comparative claims? If so, are its margins
   starting values or left unset?
2. **#645 / ADR-034:** option A, B1, B1 and B2, or wider. Should the INT8 weight change hold
   any advice until Parakeet is measured again?
3. **First pilot:** #794's precision pairs (no new runtime) or #792's Parakeet v3 runtime
   comparison. This memo suggests the precision pairs first, because they need no native
   binary and vary one factor.
4. **Hardware:** which laptops count, and who runs them?
5. **F2, F3 and F7:** authorize as fixes under ADR-030?
6. **`beam_size = 2`:** worth a paired rerun?
7. **Streaming:** accept, change or reject the proposed delivery boundary and the focus and
   caret policy; say how the recording cap counts as a stop.
8. **Multilingual:** reviewers, corpus rights, and whether to publish a scorer again.
9. **The December branches:** review and merge them, after which the commit links in section 2
   can become relative links.
10. **A new ADR at all?** This memo proposes not.

## 8. Not verified

- No benchmark, install or download. Every accuracy, latency and memory cell is inherited.
- No upstream page was re-read for this memo, so releases, licences and file sizes are as
  accurate as the source note.
- Several source statements are inferences from reading code or metadata and are labelled so in
  their notes, including the `int8_float32` equivalence and Parakeet's provider selection.
- The December additions had not been merged, and this memo did not review them independently.
- Licence statements are engineering summaries, not legal advice.
