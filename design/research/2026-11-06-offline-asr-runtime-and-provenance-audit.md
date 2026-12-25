# Research: shipped offline ASR runtimes and checkpoints: versions, licences and revision pinning

**Status:** Research note (not a decision). ADR-030 freeze unchanged; no default, dependency, pin or engine is changed and no new engine is proposed.
**Issue:** [NEXT-ASR-01 #792](https://github.com/MSKazemi/yazses/issues/792); parent [#787](https://github.com/MSKazemi/yazses/issues/787); numeric claims belong to [#793](https://github.com/MSKazemi/yazses/issues/793).
**Snapshot:** YazSes `main` at `4695e49adb368c048f156b9aff4a9d079d6260db`; upstream metadata read **2026-11-06**.
**Complements, does not repeat:** the [2026-11-03 runtime/provenance snapshot](state-of-the-art/2026-11-03-local-asr-runtime-provenance.md), which surveys *candidate* runtimes (NeMo-Speech.cpp, parakeet.cpp, Moonshine Voice) and the Parakeet v2/v3 and Nemotron licences. This note covers what that one did not: the **versions YazSes actually resolves today** for its four shipped ASR packages, compared with the current upstream release, and the **exact checkpoint each shipped engine downloads** with its licence and whether it is pinned to a revision. [`docs/models.md`](../../docs/models.md) states that it does not record these details.
**Not done:** no model or wheel was installed or run and no benchmark was taken. This note contains no WER, latency or memory numbers. Upstream metadata was read through the public PyPI JSON API, the Hugging Face model API, the GitHub REST API and one PyPI source distribution (onnx-asr 0.12.0), which was unpacked and read.

## Evidence labels

- **[Fact]**: read directly from a primary source (YazSes source at the snapshot, `uv.lock`, the PyPI/Hub/GitHub API response, the published sdist or wheel) on the date above. Upstream values can change after that date.
- **[Vendor claim]**: an upstream statement about its own software that YazSes has not tested.
- **[Theory]**: an inference from facts, not checked by running anything.
- **[Unverified]**: open, with what would settle it.

## 1. Packages: declared floor vs locked vs current upstream

| Package | How YazSes gets it | Floor in `pyproject.toml` | Resolved in `uv.lock` | Current on PyPI (upload date) | Licence (PyPI metadata) | Delta |
|---|---|---|---|---|---|---|
| `faster-whisper` | base dependency | `>=1.2.1` | 1.2.1 | **1.2.1** (2025-10-31) | MIT | none |
| `ctranslate2` | transitive, through faster-whisper (`ctranslate2<5,>=4.0`) | none of its own | 4.8.1 | **4.8.5** (2026-11-02) | MIT | 4 patch releases behind |
| `onnx-asr` | `parakeet` extra, `onnx-asr[cpu,hub]` | `>=0.12` | 0.12.0 | **0.12.0** (2026-07-15) | MIT | none (unreleased `main` work below) |
| `useful-moonshine-onnx` | `moonshine` extra | `>=20251121` | 20251121 | **20251121** (2025-11-21) | MIT | none |
| `onnxruntime` | transitive (onnx-asr, useful-moonshine-onnx, faster-whisper); declared directly in the `tts`, `silero` and `all` extras | `>=1.27.0`; `>=1.23.2,<1.24` on Intel macOS | 1.28.0; 1.23.2 on Intel macOS | **1.31.1** (2026-10-26) | MIT | 3 minor releases behind (Intel macOS cap is deliberate) |

All values in this table are **[Fact]**. Sources: the `[[package]]` entries in `uv.lock`; `pyproject.toml` lines 70, 201–208 and 287–301; and `https://pypi.org/pypi/<name>/json` for each package. The licences are PyPI's `license` / `license_expression` fields, not a reading of each project's LICENSE file. The installed `.venv` dist-info for faster-whisper, ctranslate2 and useful-moonshine-onnx reports the same versions and the same MIT licence. onnx-asr is not installed in the base venv.

Notes on the deltas:

- **ctranslate2 4.8.1 → 4.8.5.** The v4.8.5 release notes are **[Vendor claim]**. Their new features cover "Drama 3" prompt caching and voice cloning. The fixes are CUDA FP16/BF16 attention precision, a caching-allocator shutdown crash, and an eole converter fix ([release page](https://github.com/OpenNMT/CTranslate2/releases/tag/v4.8.5)). **[Theory]** None of these targets the CPU int8 Whisper path YazSes uses by default. **[Unverified]** I did not read the 4.8.2–4.8.4 notes. Before calling the lag harmless, read them and run the full suite on a refreshed lock.
- **onnxruntime 1.28.0 → 1.31.1.** **[Fact]** 1.31.1 still declares `requires_python >=3.11`, so the project's Python floor does not block it. The Intel macOS cap below 1.24 is documented in `pyproject.toml`: upstream stopped publishing an x86_64 macOS wheel after 1.23.0. That cap is a compatibility pin, not a lag. **[Unverified]** Whether anything in this lock holds the other platforms at 1.28.0, or the lock simply has not been refreshed. Running `uv lock --upgrade-package onnxruntime` in a throwaway checkout would answer it. That step is the coordinator's or owner's, because workers may not change `uv.lock`.
- **onnx-asr, unreleased.** **[Fact]** On `main`, commit [`6e63052`](https://github.com/istupakov/onnx-asr/commit/6e63052eb760) (2026-10-21, "Add subfolder and revision support for model loading") adds `revision=` and `subfolder=` keywords to `onnx_asr.load_model`. **[Fact]** The released 0.12.0 sdist's `load_model` (`src/onnx_asr/loader.py:306`) has neither keyword, and it has no `offline=` either. Its resolver supports offline mode internally (`resolver.py:48–77`), but `load_model` does not pass it through. That matches the `stt/parakeet.py` comment that "`onnx_asr.load_model` exposes no offline switch", and it is why YazSes wraps the load in `system/hfcache.load_cache_first`.
- **useful-moonshine-onnx dependencies.** **[Fact]** Its PyPI `requires_dist` and the `uv.lock` entry both list `huggingface-hub`, `librosa`, `numba`, `onnxruntime` and `tokenizers`. The comment above the `moonshine` extra (`pyproject.toml:295`) says "onnxruntime + tokenizers only — no torch, no numpy ceiling". The "no torch" part holds. The "only" part does not: librosa and numba come in as well. That is a comment correction for whoever owns `pyproject.toml`; this note does not change it.

## 2. Checkpoints the shipped engines actually download

| Engine (config value) | YazSes default name | Hub repository the library resolves | Hub commit at read (last modified) | Model-card licence | Pinned to a revision by YazSes? |
|---|---|---|---|---|---|
| `faster-whisper` | `base.en` (`stt/decoder_settings.py:40`) | `Systran/faster-whisper-base.en` (`stt/download.py:49`; faster-whisper's own `utils._MODELS` has the same mapping) | `3d3d5dee26484f91867d81cb899cfcf72b96be6c` (2023-11-23) | MIT | **No** |
| `parakeet` | `nemo-parakeet-tdt-0.6b-v2` (`stt/parakeet.py:39`) | `istupakov/parakeet-tdt-0.6b-v2-onnx` (onnx-asr 0.12.0 `resolver.py:29`), an ONNX conversion whose card names `base_model: nvidia/parakeet-tdt-0.6b-v2` | `0bbb45a3365852604aef28b538a8f066f4ccaa85` (2026-02-17); base model `ae9ad07059c7c739ffaf932226a8fe64ae2620b0` (2026-06-29) | CC-BY-4.0 (conversion and base) | **No** |
| `moonshine` | `moonshine/base` (`stt/moonshine.py:46`) | `UsefulSensors/moonshine`, subfolder `onnx/merged/base/float` (hard-coded in `moonshine_onnx/model.py`, 20251121). The Hub API now answers `Temporary Redirect … /api/models/moonshine-ai/moonshine` | `48b4e427b587bcf67797a5be706d6ddc4a298149` (2025-11-30, at `moonshine-ai/moonshine`) | MIT | **No** |

Every cell is **[Fact]**: commit hashes, dates and licences come from `https://huggingface.co/api/models/<repo>` (the `sha`, `lastModified` and `license:` tag / `cardData.license`). The commit hash is the repository's **head** on the read date, not necessarily the commit an existing user's cache holds.

Points that follow from the table:

1. **No shipped checkpoint is pinned. [Fact]** `stt/faster_whisper.py`, `stt/parakeet.py`, `stt/moonshine.py` and `stt/download.py` never pass a revision, so every first download takes the repository's default branch. Cache-first loading (`system/hfcache.py`) then keeps whatever was fetched. **[Theory]** Two users who installed on different dates can therefore run different weights under the same engine name with no visible signal. The risk differs by engine. The Systran repo has not changed since 2023. The Parakeet conversion repo changed in February 2026 and its NVIDIA base in June 2026. Moonshine's repo has changed owner.
2. **What each library allows today. [Fact]** faster-whisper 1.2.1 `WhisperModel` accepts `revision=` (`faster_whisper/transcribe.py:632`). onnx-asr 0.12.0 `load_model` does not (it is unreleased on `main`). useful-moonshine-onnx 20251121 calls `hf_hub_download` with no revision and exposes no parameter for one. So of the three shipped engines, only the Whisper path can be revision-pinned without upstream changes. **[Theory]** Pinning in the product is a behaviour change: existing caches would need a migration story, and choosing a revision is a maintainer decision. It is **not proposed here**. The low-cost step that stays in scope is for the [#793](https://github.com/MSKazemi/yazses/issues/793) evaluation manifest to record the resolved snapshot commit and file digests per run. The 2026-11-03 note already requires that.
3. **The Moonshine repository redirect. [Fact]** A request to `UsefulSensors/moonshine` is redirected to `moonshine-ai/moonshine`. **[Unverified]** Whether `huggingface_hub.hf_hub_download`, at the version in the lock (1.23.0), follows that redirect for file downloads in a fresh cache, and whether an existing cache stored under the old repo name keeps working, has not been tested. A download test in an isolated `HF_HOME` would settle both. If the Hub ever drops the redirect, `stt-moonshine` first-time setup breaks with no change on YazSes's side.
4. **The Whisper weight licence is stated two ways upstream. [Fact]** The Systran conversion card says MIT. The `openai/whisper-base.en` Hub card carries an `apache-2.0` tag. The [openai/whisper GitHub repository](https://github.com/openai/whisper) LICENSE is MIT (GitHub licence API, `spdx_id: MIT`). **[Unverified]** Which statement governs the weights is a legal question, not an engineering one. YazSes does not redistribute weights, because the user's machine downloads them from the Hub, so this only matters if bundling weights is ever proposed.
5. **The Parakeet weights are CC-BY-4.0. [Fact]** Both the conversion and the NVIDIA base model are CC-BY-4.0, which requires attribution. **[Theory]** YazSes does not redistribute them, so it has no attribution duty today. The research page `docs/research/voice-control.md` already labels Parakeet "CC-BY-4.0". Any future bundling or mirroring would need an attribution notice; see the requirements table in the 2026-11-03 note.

## 3. What this changes, and for whom

No product change is proposed and no engine is recommended. Items for the coordinator or owner, all outside this note's write scope:

| # | Item | Kind | Who |
|---|---|---|---|
| 1 | Refresh `uv.lock` for `ctranslate2` (4.8.1 → 4.8.5) and `onnxruntime` (1.28.0 → 1.31.1, except the Intel macOS fork) under the "latest stable" dependency rule, then run the full suite and the FreeBSD missing-deps simulation | lock refresh | coordinator / owner |
| 2 | Correct the `moonshine` extra comment (`pyproject.toml:295`): the package also pulls `librosa`, `numba` and `huggingface-hub` | comment | owner of `pyproject.toml` |
| 3 | Re-check onnx-asr after its next release: if `load_model(revision=...)` ships, Parakeet becomes pinnable. Re-read `stt/parakeet.py`'s "no offline switch" comment against that release | watch | #792 / #798 |
| 4 | Test the Moonshine Hub redirect in an isolated `HF_HOME` (section 2, point 3) | test (needs network, in a sandbox) | maintainer |
| 5 | Record the snapshot commit and file digests per run in the #793 evaluation manifest | protocol | #793 |

## Sources (all read 2026-11-06)

- PyPI JSON: [faster-whisper](https://pypi.org/project/faster-whisper/), [ctranslate2](https://pypi.org/project/ctranslate2/), [onnx-asr](https://pypi.org/project/onnx-asr/), [useful-moonshine-onnx](https://pypi.org/project/useful-moonshine-onnx/), [onnxruntime](https://pypi.org/project/onnxruntime/). Read through `https://pypi.org/pypi/<name>/json`.
- [CTranslate2 v4.8.5 release](https://github.com/OpenNMT/CTranslate2/releases/tag/v4.8.5).
- [onnx-asr repository](https://github.com/istupakov/onnx-asr), its [tags](https://github.com/istupakov/onnx-asr/tags) (latest `v0.12.0`) and [commit 6e63052](https://github.com/istupakov/onnx-asr/commit/6e63052eb760). The onnx-asr 0.12.0 sdist on PyPI was read for `loader.py` and `resolver.py`.
- Model cards: [Systran/faster-whisper-base.en](https://huggingface.co/Systran/faster-whisper-base.en), [openai/whisper-base.en](https://huggingface.co/openai/whisper-base.en), [istupakov/parakeet-tdt-0.6b-v2-onnx](https://huggingface.co/istupakov/parakeet-tdt-0.6b-v2-onnx), [nvidia/parakeet-tdt-0.6b-v2](https://huggingface.co/nvidia/parakeet-tdt-0.6b-v2), [moonshine-ai/moonshine](https://huggingface.co/moonshine-ai/moonshine) (formerly `UsefulSensors/moonshine`).
- [openai/whisper repository](https://github.com/openai/whisper), licence via the GitHub REST API.
- YazSes at `4695e49a`: `pyproject.toml`, `uv.lock`, `src/yazses/stt/{faster_whisper,parakeet,moonshine,download,decoder_settings}.py`, `src/yazses/system/hfcache.py`, `docs/models.md`. Also the installed `faster_whisper` 1.2.1 and `moonshine_onnx` 20251121 sources in the project venv.

## 4. December evidence refresh and candidate freeze proposal (2026-12-08, re-checked 2026-12-25)

**Status:** Research only; no runtime installation, model download, benchmark, dependency
update, redistribution, engine/default change or accepted ADR. Repository baseline:
`80906807a417e93e7ad1f37707c616d35744bfa6`. This dated addendum supersedes the version comparison in section 1 for
this snapshot, not the historical evidence. Coordinates #792, #793, #794, #795,
#796, #797, #798 and #645. The existing [candidate survey](state-of-the-art/2026-11-03-local-asr-runtime-provenance.md)
and [Moonshine spike](2026-11-20-moonshine-v2-upgrade-spike.md) remain canonical for their
original scopes. No duplicate integration proposal is needed.

### 4.1 Locked packages and upstream deltas

The following locked versions were read from the current `uv.lock`; they are resolution
records, not proof of installation on a particular device. Upstream values are what the
PyPI JSON API returned on 2026-12-25. No new dependency is required for this research.

| Package | Locked on baseline | Upstream release evidence (2026-12-25) | Action |
|---|---|---|---|
| faster-whisper | 1.2.1 | [1.2.1](https://pypi.org/project/faster-whisper/1.2.1/), 2025-10-31, is still the latest | Retain |
| CTranslate2 | 4.8.1 | [4.9.5](https://pypi.org/project/ctranslate2/4.9.5/), 2026-12-24; 4.9.0 to 4.9.4 intervened (4.9.2 was latest on 2026-12-08) | Separate controlled dependency refresh candidate, not an automatic bump |
| onnx-asr | 0.12.0 | [0.13.0](https://pypi.org/project/onnx-asr/0.13.0/), 2026-12-11 | 0.13.0 has `load_model(revision=...)` in its [tagged loader](https://github.com/istupakov/onnx-asr/blob/v0.13.0/src/onnx_asr/loader.py); 0.12.0 does not. The [tagged usage page](https://github.com/istupakov/onnx-asr/blob/v0.13.0/docs/usage.md) says the argument is ignored for existing local files. Review as its own dependency task |
| useful-moonshine-onnx | 20251121 | [20251121](https://pypi.org/project/useful-moonshine-onnx/20251121/) is still the latest | Retain shipped path pending separate v2 spike |
| onnxruntime | 1.28.0; 1.23.2 Intel macOS | [1.32.0](https://pypi.org/project/onnxruntime/1.32.0/), 2026-11-13; Python >=3.11 | Review separately; keep Intel Mac compatibility constraint; verify platform wheel and dependent extras before changing locks |
| moonshine-voice | Not in lock | [0.1.6](https://pypi.org/project/moonshine-voice/0.1.6/), 2026-11-06; alpha classifier, no Intel Mac wheel and no sdist | Research only; preserve existing Moonshine and November migration gates |

CTranslate2 and ONNX Runtime package/release metadata do not establish that the newer
versions fix YazSes defects or improve dictation. Exact wheel hashes, supported
Python/OS/architecture intersections, intervening release notes, license notices,
and the existing suite must be reviewed in a separate, owner-approved dependency task.
Do not mix runtime upgrades with a model comparison: keep the old lock as control,
change one package at a time in a separate disposable environment, and compare the
same verified model and fixtures.

### 4.2 Candidate release identities and platform costs

The full commit SHAs below were resolved through the public GitHub
commit API for the named tags on 2026-12-08 and matched again on 2026-12-25. These are source identities, not a
claim that an inspected binary is reproducibly built from them. Release-asset
digests are published metadata; no archives were downloaded or locally hashed.

| Runtime / role | Release and immutable source commit | Observed distribution evidence |
|---|---|---|
| NVIDIA NeMo-Speech.cpp, first native comparator | [v0.3.1](https://github.com/NVIDIA/NeMo-Speech.cpp/releases/tag/v0.3.1), published 2026-12-02; [abb0523d8c9cd47737ebf0f6cbe389e5537ff0f8](https://github.com/NVIDIA/NeMo-Speech.cpp/commit/abb0523d8c9cd47737ebf0f6cbe389e5537ff0f8) | CPU archives for Linux x86_64/ARM64, macOS ARM64 **and x86_64**, Windows x86_64; macOS ARM64 Metal also listed. Archives do not include all necessary model weights. |
| mudler/parakeet.cpp, second native control | [v0.6.1](https://github.com/mudler/parakeet.cpp/releases/tag/v0.6.1), published 2026-10-07 UTC, assets on 2026-10-08; [5c9b0fbbd8e611d88e47d7e1ebae9bca9b447e8f](https://github.com/mudler/parakeet.cpp/commit/5c9b0fbbd8e611d88e47d7e1ebae9bca9b447e8f) | Linux CPU x86_64/ARM64, Intel macOS CPU, Apple Silicon Metal and Windows x86_64 CPU archives. Source, binary and model compatibility still untested. |
| Moonshine Voice, distinct streaming-system candidate | [v0.1.6 source](https://github.com/moonshine-ai/moonshine/commit/d8d8fa29d05ca67441a7719e70099f9f48917a93), tag resolved; PyPI release 2026-11-06 | Linux x86_64 glibc >=2.34, Linux ARM64 glibc >=2.31, macOS ARM64 >=15, Windows x86_64 wheels. No Intel macOS, Windows ARM64 or source distribution in that release. Wheel installability does not establish Python runtime support. |

For a controlled first Linux x86_64 CPU experiment, these specific release asset
identities are now recorded (not approved for installation):

| Asset | Bytes | SHA-256 from release API |
|---|---:|---|
| nemo-speech-0.3.1-linux-x86_64-cpu.tar.gz | 9620111 | 3613e32436ed8a760b6faafdb70121c53fe2a39341df33182fd946685d712e68 |
| parakeet-v0.6.1-bin-linux-cpu-x64.tar.gz | 2727511 | cce60d122ab72e1068cd0d164e54a21655a0b83f1b9c21befc20124f5a972c10 |

These are archive download sizes, **not installed footprint, RAM, model size or
performance**. Source-build comparators need separately pinned submodules, build
flags, toolchains and output digest; a native optimized build is not the same arm
as a distributed generic binary.

Tagged licence files, read on 2026-12-25:

- NeMo-Speech.cpp v0.3.1 [LICENSE](https://github.com/NVIDIA/NeMo-Speech.cpp/blob/v0.3.1/LICENSE): Apache-2.0.
- parakeet.cpp v0.6.1 [LICENSE](https://github.com/mudler/parakeet.cpp/blob/v0.6.1/LICENSE): MIT.
- Moonshine v0.1.6 [LICENSE](https://github.com/moonshine-ai/moonshine/blob/v0.1.6/LICENSE):
  **not uniformly MIT.** Code outside `core/third-party` is MIT, as are speech-to-text
  models by default. The legacy non-streaming non-English models it lists (Arabic,
  Japanese, Korean, Mandarin, Spanish, Ukrainian, Vietnamese) are under the Moonshine
  Community License, which restricts commercial use. Text-to-speech and
  grapheme-to-phoneme data have their own terms.

**[Unverified]** NOTICE, third-party notices and bundled binaries were not reviewed. Do that
before any execution or distribution decision. No model licence is inferred from a runtime
licence.

**Newer release since the proposal.** NeMo-Speech.cpp
[v0.4.0](https://github.com/NVIDIA/NeMo-Speech.cpp/releases/tag/v0.4.0) was published on
2026-12-24 (tag commit `0ebf18b708e45a699177cb90814f81217eb0e598`; Linux x86_64 CPU archive
8746220 bytes, SHA-256 `1cb7836283671914dc3148dba30ddf56a213a02309db26441856643fa4e82739`). Its notes say that `nemo-speech doctor` and the TTS
loaders previously could load a backend library from the working directory, and that
this is fixed. **[Theory]** Prefer v0.4.0 for a pilot, or never run a v0.3.1 binary from a
directory others can write to. The table above keeps v0.3.1 as the 2026-12-08 record;
moving the freeze is a reviewer's decision. v0.4.0 was not otherwise reviewed.

### 4.3 Model choices: distinguish a runtime from a new checkpoint

| Research arm | Architecture / model distinction | Licence and language evidence | Proposed decision |
|---|---|---|---|
| faster-whisper base.en (shipping control) | Whisper via CTranslate2 | English-only; conversion card MIT vs differing upstream weight-card statement recorded in November | Retain baseline; don't extrapolate to other languages |
| Parakeet TDT 0.6B v2 (shipping optional control) | FastConformer/TDT via onnx-asr/ONNX Runtime | English, conversion/base CC BY 4.0 per previous audit | Retain; prove actual precision and resolved checkpoint |
| Parakeet TDT 0.6B v3 (same-generation checkpoint across candidate runtimes) | Same v3 upstream checkpoint converted independently to ONNX/GGUF; v2 versus v3 is a different-model comparison | [NVIDIA v3 card](https://huggingface.co/nvidia/parakeet-tdt-0.6b-v3): CC BY 4.0, 25 listed European languages, including Italian; Persian and Mandarin absent | First **controlled native-runtime** comparison after parity/rights checks; not an English default switch |
| Nemotron English streaming 0.6B | Cache-aware FastConformer/RNNT, not Parakeet TDT; native encoder state reuse instead of repeated whole-window inference | [Model card](https://huggingface.co/nvidia/nemotron-speech-streaming-en-0.6b): NVIDIA Open Model License, March 2026 checkpoint distinct from January branch | Defer to separate streaming study #796 after terms and model revision review |
| Nemotron 3.5 ASR Streaming 0.6B | Multilingual cache-aware FastConformer/RNNT, independent model arm | [Model card](https://huggingface.co/nvidia/nemotron-3.5-asr-streaming-0.6b): OpenMDW-1.1, 40 advertised locales **but only 32 out-of-box** (19 transcription-ready + 13 broad-coverage; 8 adaptation-ready). Italian in ready tier, Mandarin in broad tier, Persian absent | Research with separate per-locale evidence; no blanket 40-language product claim, no fine-tuning or new integration |
| Moonshine Voice 0.1.6 | Distinct native library and model format/catalog; prior spike describes bundled ORT and CDN fetch | PyPI package MIT, checkpoint terms and individual hashes still separate | Defer runtime migration pending prior ABI/platform/egress gates; compare as system, not automatically a faster identical model |
| Nemotron 3.5 Transcribe 30B-A4B | Speech-language model (SALM/MoE), not the 0.6B streaming model. Added official GGUFs to NeMo-Speech.cpp index in v0.3.1 | [Official GGUF card](https://huggingface.co/nvidia/NVIDIA-Nemotron-3.5-Transcribe-30B-A4B-GGUF): OpenMDW-1.1; IQ4_NL decoder 19.0 GiB + encoder 1.6 GiB, **about 20.5 GiB** by exact byte count, before runtime/working memory; optional draft extra | Reject for current modest-CPU dictation baseline; defer as independent long-form research only if separately justified. No GPU purchase or cloud resource. |

The large model's CPU capability is a vendor statement, not an observed YazSes
result. Its file size alone makes it a different resource tier; memory mapping
does not imply that 20.5 GiB of files needs exactly 20.5 GiB resident RAM. The release
notes focus on the new SALM and GPU memory handling, so v0.3.1 is not evidence that
Parakeet's CPU recognition improved. No upstream leaderboard value is promoted
to a local result. Model cards describe coverage and licensing; neither proves
quality on YazSes workflows nor authorizes every distribution/use.

### 4.4 New blocker: same engine name, different actual precision

[Parakeet's loader](../../src/yazses/stt/parakeet.py) at the baseline reads
`compute_type`, requests `quantization="int8"` if appropriate, catches an exception,
then calls `onnx_asr.load_model(self._model_name)` with default precision. The log
warns on a successful default-precision load, but the engine and model identity
can remain unchanged. The [factory's engine description](../../src/yazses/stt/factory.py)
does not by itself prove which model artifacts or precision were selected.
This is reasonable as product availability behavior but invalidates a strict
benchmark arm described as INT8 if the actual artifacts are different or unknown.

There are therefore three independent identity layers:

1. Requested and actual **engine/backend** (factory fallback).
2. Requested and actual **checkpoint revision and conversion** (aliases, cache
   snapshots, tokenizer and decoder files).
3. Requested and actual **precision/provider** (quantization fallback and execution
   provider/device), not just an `int8` configuration string.

The previously recorded Hub commits in section 2 are dated observations only.
The [model manifest](../hci-huggingface/model-manifest.json) still distinguishes
observed revisions from actual pinning and contains entries whose artifact hashes
are not recorded. No production pin or manifest status is changed here. Model-file
hashes were not read; do not treat old head hashes as today's resolved weights.

**The unpinned Parakeet weights have since moved.** The
[conversion repository's history](https://huggingface.co/istupakov/parakeet-tdt-0.6b-v2-onnx/commits/main)
shows several commits after section 2's `0bbb45a3`, including "Update INT8 decoder
quantization" (2026-12-20) and "Fix INT8 accuracy on CPUs without VNNI" (2026-12-23). Its
head on 2026-12-25 was `13288b36e8b7a7e90d46f10cae60d9c5ec7b1d45`. The NVIDIA v2 base head
also moved, to `c00e38779b028d48624b08ab3d9909952db43901` (2026-11-19, a model-card
pointer to v3 by its commit title). **[Theory]** A fresh install and an older cache can
now hold different INT8 weights under the same engine and model name. **[Unverified]** The
files were not downloaded or compared, so neither the accuracy claim nor the size of the
difference is confirmed.

Cache-first is also not a universal offline guarantee. [Whisper loader](../../src/yazses/stt/faster_whisper.py)
first tries local files, then permits a download on relevant failure; [cache helper](../../src/yazses/system/hfcache.py)
uses Hub offline flags and can retry online when not explicitly offline. The
native runtime installer documentation describes automatic downloads for missing
indexed models. The [tagged install guide](https://github.com/NVIDIA/NeMo-Speech.cpp/blob/v0.3.1/docs/install.md)
says commands download missing indexed defaults on first use; it is documentation, not an
observation of the binary's behaviour.
Use only owner-approved preparation, a verified local model path, and independent
network isolation for a pilot. Do not start a server, use a hosted demo, or run
an installer from this document.

### 4.5 Prioritized experimental design and local handoff

The first action is an **identity/provenance proof**, not a new engine. This
avoids downloading three unrelated runtimes and multiple model families before
the basic measurement contract is trustworthy.

| Order | Experiment | Required evidence / falsifier |
|---|---|---|
| A0 | Synthetic provenance validator (#793 coordination) | Known matching artifact hashes pass; unknown actual precision, engine fallback, altered file, ambiguous cache snapshot, unexpected provider, absent revision or missing licence record blocks strict comparison. No weights needed. |
| A1 | Same checkpoint, same host, file-mode ONNX vs NeMo-Speech.cpp (Parakeet v3) | Reviewed exact upstream checkpoint, both conversion pipelines and hashes, equivalent vocabulary/decoder settings, input PCM hashes; CPU-only, fixed threads, locked test-clean/test-other cohort. If conversion or precision equivalence cannot be shown, call it a **system comparison**, not an isolated runtime speedup. |
| A2 | Optional parakeet.cpp third arm | Add only if A1 gives interpretable results or the alternate runtime answers a specific compatibility question; same upstream v3 identity and separately attested conversion. |
| A3 | Streaming study (#796) | Nemotron or Moonshine streaming only after licence and platform review; measure stable partials, revision/churn, final commit, pause behavior, duplicate suppression and no automatic submission. No inference from batch WER alone. |

Retain current Whisper/Parakeet v2/Moonshine control rows where appropriate.
Do not compare a cold process per file to a resident warmed engine. Use the
existing [benchmark protocol](2026-11-03-pinned-offline-asr-evaluation-protocol.md)
and #793's strict analysis work before comparative publication. Unsupported cells,
failed loads, precision changes, timeouts and negative results stay visible.

**Proposed work packet for Claude Code — A0 only, after human review:**

- Public repo YazSes, source issue #792, linked #793 and epic #787. No milestone
  or approved deadline; proposed P2 research-enabler. Reinspect current main and
  the reviewed #793 analyzer design before changing any paths.
- Do not create a second analyzer or independent model registry. Extend the
  proposed #793 evidence contract/validator with actual checkpoint file digest,
  conversion source/recipe digest, actual quantization and execution provider,
  binary/wheel identity, requested-versus-resolved mismatch categories, and
  explicit unknown state. Use counts-only synthetic fixture rows and fake local
  files in temporary directories, not speech, weights or cache directories.
- Acceptance tests: matching requested INT8 and attested INT8 artifact succeeds;
  requested INT8 plus default precision rejects strict comparison while retaining
  the diagnostic; correct alias with verified digest succeeds; same model name
  with changed hash rejects; unknown provider or missing revision rejects;
  distinct conversion hashes prevent a claim of exact runtime isolation unless
  reviewed equivalence is supplied; no fetch, socket or listening service.
- Keep production STT, config/CLI/IPC, locks, manifest approval flags, CI and
  packaging unchanged. No new runtime or dependency. A0 may be incorporated
  in the same reviewed #793 implementation slice rather than creating duplicate work.
- Evidence: run targeted new synthetic analyzer tests, existing
  `uv run python -m pytest tests/test_night_n13_bench_stt.py tests/test_bench_adapters.py -v`,
  full `uv run python -m pytest tests/ -v`, `uv run ruff check src tests scripts`,
  `uv run mypy src` and `uv run --group docs mkdocs build --strict` on the actual
  implementation head if approved. Follow AGENTS.md; report unrun gates, exact
  commit and results. Do not open an unreviewed PR, merge, publish, spend or download.
- A1 onward require separate owner approval for local provisioning, full licence
  and conversion review, actual immutable weights, platform compatibility and
  network isolation. No real benchmark was performed here.

**Recommendation:** adopt this source/provenance freeze for review; retain shipped
engines; investigate the small native Parakeet-v3 comparison first; defer streaming
and dependency refresh to distinct reviewed experiments; reject the 30B-A4B model
for the current CPU-first baseline. This is a research prioritization proposal,
not an ADR-030 exception or a new release promise.
