# Model provenance and compatibility inventory

Status: inventory dated 2026-10-28; read-only; not a recommendation to add any model.
"Offline and cache behaviour" and "Consent and fallback" were checked against the code
again on 2026-12-04, with no Hub or model page fetched.
Part of epic #692 / issue #694. Android pinning was done separately in #683 (closed as
completed on 2026-10-25, through PR #684); this document does not duplicate it.

## How to read this

- **Scope.** The speech-to-text, voice-activity, speaker, diarization, face and gaze
  models YazSes downloads, loads, lists in code, or names as a default, plus the models
  the project benchmarked, plus a short list of candidates for the camera/gaze, EMG and
  EEG research tracks. Some models YazSes can load have no row yet (see "Not verified").
  Nothing was downloaded as weights; Hub metadata and model cards were read through the
  public API and the raw README.
- **Revision (`sha`).** Hugging Face git commit at the head of `main` on the fetch date
  (2026-10-28). It is the commit that the repository pointed to when read. It is **not**
  a pin YazSes uses, and it will drift when the repository changes. Where the code pins
  nothing, the table says so.
- **Licence (as stated).** The value in the Hub metadata (`cardData.license` or the
  `license:` tag) and/or the licence text in the model card, quoted or closely
  paraphrased. "Not verified" means the licence was not read in this pass.
- **Used by YazSes.** Yes/no and `file:line` in this repository. "Listed" means the
  name appears in a lookup table but is not loaded by default. "Opt-in" means a config
  value or extra must be set before the code path runs.
- **Independently benchmarked by YazSes.** "Yes" means a file under `results/`
  records a measurement that names the model. Those files record the model name and,
  for Persian runs only, a `revision` field; most do not record the Hub repository or
  revision actually loaded, so they cannot be tied to a sha. "No" means no result file
  names the model.
- **Two different licences.** For each Whisper-family row, the conversion repository
  (what YazSes downloads) and the upstream original (what it was converted from) are
  listed separately (see Table A3).
- **Code facts.** Every "YazSes does X" statement cites `file:line`. Line numbers in
  Tables A and B, their notes, the verification log and the manifest's `code_refs` are
  for commit `4fda3403` on `main`; every repository file cited there is identical to
  `0e0dcfd1`, the commit the inventory was written against. Line numbers in "Offline and
  cache behaviour", "Consent and fallback", "Not verified", and any sentence marked
  `2d92613d`, are for commit `2d92613d` (2026-12-04).

## Machine-readable manifest

The tables below are also kept as data in [`model-manifest.json`](model-manifest.json),
shaped by [`model-manifest.schema.json`](model-manifest.schema.json) (one entry per table
row). Both are a read-only catalogue: the daemon never reads them, nothing downloads from
them, and they do not replace the application's download flow or Android's own checksums
(#683). Check them offline, with no network and no model load:

```sh
uv run python scripts/check_model_manifest.py
uv run python scripts/check_model_manifest.py --artifact-root <dir>   # also recompute sha256 of files already there
```

The check validates the schema, resolves `upstream_id` and every `code_refs` path and line in
this repository, and requires every Hub id, commit sha and hash in the manifest to be quoted in
this document, so a value cannot be added to the manifest without being added here first. A
value this document does not state is `unknown` in the manifest (licence `status`, revision
`kind`, artifact `sha256_status`, or the literal text `unknown`), never a guess. The manifest
states no fact that is not in this document; only the one recorded sha256 (the bundled Silero file)
can be re-verified against a file on disk, and only if that file is present. `code_refs` line
numbers are checked for existence only, not for meaning. `tests/test_model_manifest.py` imports no
decoder stack, so it also runs under the missing-dependency set `AGENTS.md` describes for FreeBSD
(`scripts/simulate-missing-deps.py`).

## Table A: models YazSes uses or lists

### A1. Whisper family, faster-whisper / CTranslate2 conversions (downloaded by YazSes)

YazSes resolves a short name through `WHISPER_MODELS` (`src/yazses/stt/download.py:47-67`),
which mirrors upstream `faster_whisper/utils.py:11-31` (verified against the installed
faster-whisper 1.2.1 in this worktree's environment). Every repository below is an
ordinary Hub model; none is gated. Every conversion repository declares `license: mit` in
its front matter; none has a licence section in the body, and each names its upstream
OpenAI or Distil-Whisper card as "the original model" (see Table A3).

| Model (YazSes name) | Original org/author | Official URL | Licence (as stated) and conditions | Immutable revision (sha, lastModified) | Runtime | CPU/GPU requirements | Intended use and limitations (as stated) | Used by YazSes | Independently benchmarked by YazSes |
|---|---|---|---|---|---|---|---|---|---|
| `Systran/faster-whisper-tiny` (`tiny`) | Converted by Systran from openai/whisper-tiny | https://huggingface.co/Systran/faster-whisper-tiny | mit (front matter). Body: none; links upstream card | `d90ca5fe260221311c53c58e660288d3deb8d356` (2023-11-23) | faster-whisper / CTranslate2 | not stated | not stated in the conversion card | Listed: `stt/download.py:64`; loaded only if `[stt] model = "tiny"` | No (only `tiny.en` measured) |
| `Systran/faster-whisper-tiny.en` (`tiny.en`) | Systran, from openai/whisper-tiny.en | https://huggingface.co/Systran/faster-whisper-tiny.en | mit (front matter) | `0d3d19a32d3338f10357c0889762bd8d64bbdeba` (2023-11-23) | faster-whisper / CTranslate2 | not stated | not stated in the conversion card | Listed: `stt/download.py:65`; named in `docs/models.md:90` | Yes: `results/wer.json` (laptop); `probes/wer-matrix.json`, `probes/wer-vm-clean.json`, `wer-test-other.json` (Xeon). Model name only, no repo or sha recorded |
| `Systran/faster-whisper-base` (`base`) | Systran, from openai/whisper-base | https://huggingface.co/Systran/faster-whisper-base | mit (front matter) | `ebe41f70d5b6dfa9166e2c581c45c9c0cfc57b66` (2023-11-23) | faster-whisper / CTranslate2 | not stated | not stated in the conversion card | Listed: `stt/download.py:48` | Yes, multilingual Persian runs: `results/persian-fleurs-test50-base.json`, `persian-fleurs-test871-base.json` (these record `revision: null`) |
| `Systran/faster-whisper-base.en` (`base.en`) | Systran, from openai/whisper-base.en | https://huggingface.co/Systran/faster-whisper-base.en | mit (front matter) | `3d3d5dee26484f91867d81cb899cfcf72b96be6c` (2023-11-23) | faster-whisper / CTranslate2 | not stated | English only (`en` tag); card does not state limitations | **Yes, default**: `src/yazses/config.py:43` (`model: str = "base.en"`); mapping `stt/download.py:49`; `docs/models.md:15`, `:24` | Yes: `wer.json` (laptop); `probes/wer-matrix.json`, `probes/wer-vm-clean.json`, `wer-test-other.json`, `probes/decode-determinism-base.en-*.json` |
| `Systran/faster-whisper-small` (`small`) | Systran, from openai/whisper-small | https://huggingface.co/Systran/faster-whisper-small | mit (front matter) | `536b0662742c02347bc0e980a01041f333bce120` (2023-11-23) | faster-whisper / CTranslate2 | not stated | not stated in the conversion card | Listed: `stt/download.py:62` | Yes, Persian runs: `persian-fleurs-test50-small*.json`, `persian-fleurs-test871-small*.json`. `persian-cvfa-test10559-small.json` records `revision: 536b0662742c02347bc0e980a01041f333bce120`, which equals this sha |
| `Systran/faster-whisper-small.en` (`small.en`) | Systran, from openai/whisper-small.en | https://huggingface.co/Systran/faster-whisper-small.en | mit (front matter) | `d1d751a5f8271d482d14ca55d9e2deeebbae577f` (2023-11-23) | faster-whisper / CTranslate2 | not stated | English only | Listed: `stt/download.py:63`; `docs/models.md:92` | Yes: `wer.json` (laptop); `probes/wer-matrix.json`, `probes/wer-vm-clean.json`, `wer-test-other.json`, `probes/decode-determinism-small.en-*.json` |
| `Systran/faster-whisper-medium` (`medium`) | Systran, from openai/whisper-medium | https://huggingface.co/Systran/faster-whisper-medium | mit (front matter) | `08e178d48790749d25932bbc082711ddcfdfbc4f` (2023-11-23) | faster-whisper / CTranslate2 | not stated | not stated in the conversion card | Listed: `stt/download.py:60` | Yes, Persian: `persian-fleurs-test50-medium.json` |
| `Systran/faster-whisper-medium.en` (`medium.en`) | Systran, from openai/whisper-medium.en | https://huggingface.co/Systran/faster-whisper-medium.en | mit (front matter) | `a29b04bd15381511a9af671baec01072039215e3` (2023-11-23) | faster-whisper / CTranslate2 | not stated | English only | Listed: `stt/download.py:61` | Yes: `probes/wer-matrix.json`, `wer-test-other.json`, `probes/decode-determinism-medium.en-*.json` |
| `Systran/faster-whisper-large-v1` (`large-v1`) | Systran, from openai/whisper-large (v1) | https://huggingface.co/Systran/faster-whisper-large-v1 | mit (front matter) | `b07c8d4be0be90092aa01a29c975077acb8d15c9` (2023-11-23) | faster-whisper / CTranslate2 | not stated | not stated in the conversion card | Listed: `stt/download.py:56` | No |
| `Systran/faster-whisper-large-v2` (`large-v2`) | Systran, from openai/whisper-large-v2 | https://huggingface.co/Systran/faster-whisper-large-v2 | mit (front matter) | `f0fe81560cb8b68660e564f55dd99207059c092e` (2023-11-23) | faster-whisper / CTranslate2 | not stated | not stated in the conversion card | Listed: `stt/download.py:57` | No |
| `Systran/faster-whisper-large-v3` (`large-v3`, alias `large`) | Systran, from openai/whisper-large-v3 | https://huggingface.co/Systran/faster-whisper-large-v3 | mit (front matter). Upstream card says apache-2.0 (Table A3) | `edaa852ec7e145841d8ffdb056a99866b5f0a478` (2023-11-23) | faster-whisper / CTranslate2 | not stated | not stated in the conversion card | Listed: `stt/download.py:55` and `:58` | Yes: `probes/wer-matrix.json`, `wer-test-other.json`, `wer-vm-clean.json` (English); `probes/largev3-instability-*.json`. No repo or sha recorded |
| `Systran/faster-distil-whisper-large-v2` | Conversion of distil-whisper/distil-large-v2 | https://huggingface.co/Systran/faster-distil-whisper-large-v2 | mit (front matter); upstream distil card mit | `fe9b404fc56de3f7c38606ef9ba6fd83526d05e4` (2024-05-09) | faster-whisper / CTranslate2 | not stated | English only (per upstream card, Table A3) | Listed: `stt/download.py:50` | No |
| `Systran/faster-distil-whisper-large-v3` | Conversion of distil-whisper/distil-large-v3 | https://huggingface.co/Systran/faster-distil-whisper-large-v3 | mit (front matter); upstream mit | `c3058b475261292e64a0412df1d2681c06260fab` (2024-03-25) | faster-whisper / CTranslate2 | not stated | English only (per upstream card) | Listed: `stt/download.py:51` | No |
| `Systran/faster-distil-whisper-medium.en` | Conversion; upstream named by repository name (card not read) | https://huggingface.co/Systran/faster-distil-whisper-medium.en | mit (front matter); upstream mit | `80ddfce281f77766d8943d63109199fc8145dfa5` (2024-01-19) | faster-whisper / CTranslate2 | not stated | English only | Listed: `stt/download.py:53` | No |
| `Systran/faster-distil-whisper-small.en` | Conversion of distil-whisper/distil-small.en | https://huggingface.co/Systran/faster-distil-whisper-small.en | mit (front matter); upstream mit | `ef77d90526ccd62cde3808ee70626a01e5cf83e4` (2024-01-22) | faster-whisper / CTranslate2 | not stated | English only | Listed: `stt/download.py:54` | No |
| `distil-whisper/distil-large-v3.5-ct2` (`distil-large-v3.5`) | distil-whisper (Hugging Face) | https://huggingface.co/distil-whisper/distil-large-v3.5-ct2 | mit. Card: "inherits the MIT license from OpenAI's Whisper model" | `9793ccc07920e0f830e1dba0343efcdf0ef8c903` (2025-03-19) | faster-whisper / CTranslate2 | not stated | English only (`en` tag) | Listed: `stt/download.py:52` | No |
| `mobiuslabsgmbh/faster-whisper-large-v3-turbo` (`turbo`, `large-v3-turbo`) | Requested id is a Mobius Labs repo. **The API call returned HTTP 307 to `dropbox-dash/faster-whisper-large-v3-turbo`**; the content read is at the redirect target | https://huggingface.co/dropbox-dash/faster-whisper-large-v3-turbo (redirect from the id in code) | mit (front matter, redirect target). Card: conversion of openai/whisper-large-v3-turbo | `0a363e9161cbc7ed1431c9597a8ceaf0c4f78fcf` (2025-11-05), read at the redirect target | faster-whisper / CTranslate2 | not stated | not stated in the conversion card | Listed: `stt/download.py:59` and `:66` | Yes, Persian only: `persian-fleurs-test871-large-v3-turbo.json` (`revision: null`) |

Notes on A1:

- **Whisper large-v3 benchmarks** read the English figures from result files that use the
  model name `large-v3`; the repository actually loaded in those runs is not recorded.
- **The `mobiuslabsgmbh` redirect.** The id in `stt/download.py:59` and `:66` (and in
  upstream faster-whisper 1.2.1) is answered by the Hub with a redirect to a different
  owner. Whether the redirect is permanent, and whether the content is identical, is not
  verified. YazSes does not pin the revision, so a future content change would be picked
  up silently on the next fresh download.

### A2. Speech-to-text engines other than faster-whisper

| Model | Original org/author | Official URL | Licence (as stated) and conditions | Immutable revision (sha, lastModified) | Runtime | CPU/GPU requirements | Intended use and limitations (as stated) | Used by YazSes | Independently benchmarked by YazSes |
|---|---|---|---|---|---|---|---|---|---|
| NVIDIA Parakeet TDT 0.6B v2 (`nemo-parakeet-tdt-0.6b-v2`, YazSes name) | NVIDIA | https://huggingface.co/nvidia/parakeet-tdt-0.6b-v2 | cc-by-4.0. Card: "GOVERNING TERMS: Use of this model is governed by the CC-BY-4.0 license" (line 179) | `ae9ad07059c7c739ffaf932226a8fe64ae2620b0` (2026-06-29) upstream NeMo repo | Upstream is NeMo (`.nemo`). YazSes loads via `onnx-asr` (see the ONNX note below) | Card: "designed to run on NVIDIA GPU-accelerated systems" (line 229); "At least 2GB RAM for model to load" (line 350); supported GPU microarchitectures and Linux listed (lines 338-346). No CPU-only figure stated | "Designed for high-quality English transcription" (line 161). Limitations: "Transcripts may be not 100% accurate. Accuracy varies based on language and characteristics of input audio" (line 512) | **Opt-in** engine: `src/yazses/stt/parakeet.py:39` (`DEFAULT_MODEL`); load at `parakeet.py:164` and `:173` (`onnx_asr.load_model`), wrapped by `load_cache_first` at `parakeet.py:194`. Name also in `language/capability.py:51-54` (`ENGINE_DEFAULT_MODELS`) and `:178` | Yes: `probes/wer-matrix.json`, `wer-test-other.json`, `probes/wer-vm-clean.json` (Xeon). Model name only |
| ONNX conversion of Parakeet TDT 0.6B v2 (candidate source of the ONNX files) | Converter account `istupakov` (not the original author), for `onnx-asr` | https://huggingface.co/istupakov/parakeet-tdt-0.6b-v2-onnx | cc-by-4.0; `base_model: nvidia/parakeet-tdt-0.6b-v2` | `0bbb45a3365852604aef28b538a8f066f4ccaa85` (2026-02-17) | onnx-asr / ONNX Runtime | not stated | Inherits the upstream card (not separately read) | **Not verified** as the repository YazSes downloads. The code names only the alias `nemo-parakeet-tdt-0.6b-v2` and `onnx-asr` is not installed in this worktree, so the alias-to-repo mapping was not inspected | No (not benchmarked as this repo) |
| NVIDIA Parakeet TDT 0.6B v3 (`nemo-parakeet-tdt-0.6b-v3`) | NVIDIA | https://huggingface.co/nvidia/parakeet-tdt-0.6b-v3 | cc-by-4.0 (line 812) | `541d1f99c6b0c3cd0b11a95167540bb8edefd82b` (2026-08-05) | NeMo; safetensors; GGUF variant also listed on the Hub | "Designed for high-throughput speech-to-text" (line 789); hardware statements not read in full | Multilingual (25 European languages per card, line 794) | **Listed only**: `language/capability.py:89` (source) and `:182` (table row). Not the engine default. No code path loads it by default | No (no result file names v3) |
| UsefulSensors Moonshine (now `moonshine-ai/moonshine` on the Hub) | Useful Sensors (card: "Useful Sensors developed the models") | https://huggingface.co/moonshine-ai/moonshine (the id in code, `UsefulSensors/moonshine`, redirects here) | mit (front matter). Redirect target | `48b4e427b587bcf67797a5be706d6ddc4a298149` (2025-11-30) | `useful-moonshine-onnx` (ONNX Runtime) | not stated numerically. Card says intended for platforms "severely constrained in memory capacity and computational resources" (intent, not a figure) | English only; tiny and base are English-only (table, card line 23-24). "prone to generating repetitive texts" (line 58) | **Opt-in** engine: `src/yazses/stt/moonshine.py:46` (`DEFAULT_MODEL = "moonshine/base"`); load at `moonshine.py:131-147`. The installed package downloads from the id `UsefulSensors/moonshine` with `hf_hub_download` and **no revision**: `.venv/lib/python3.14/site-packages/moonshine_onnx/model.py:5-9`, package version 20251121 | Yes: `probes/wer-matrix.json` (tiny 4.20, base 3.17), `wer-test-other.json`, `probes/wer-vm-clean.json`. Model name only |
| SpeechBrain ECAPA-TDNN speaker encoder (`speechbrain/spkrec-ecapa-voxceleb`) | SpeechBrain team; architecture Desplanques et al. (Interspeech 2020, card citation) | https://huggingface.co/speechbrain/spkrec-ecapa-voxceleb | apache-2.0 (front matter and metadata) | `0f99f2d0ebe89ac095bcc5903c4dd8f72b367286` (2025-02-18) | SpeechBrain (PyTorch) | not stated in card (card gives a GPU option, `run_opts={"device":"cuda"}`, line 80) | Trained on VoxCeleb. "The SpeechBrain team does not provide any warranty on the performance achieved by this model when used on other datasets" (line 104-106) | **Optional** (`voiceprint` extra, `pyproject.toml:214`): `src/yazses/voiceprint/ecapa.py:28-29` with `load_cache_first`; default backend value `src/yazses/config.py:788` (`"ecapa"`). The feature is off by default (see "Consent and fallback") | No (only log files mention speechbrain: `probes/logs/x86-*.log`) |
| pyannote speaker diarization pipeline 3.1 (`pyannote/speaker-diarization-3.1`) | pyannote (Hugging Face organisation) | https://huggingface.co/pyannote/speaker-diarization-3.1 | mit (Hub metadata). **Gated** (`gated: auto`); the model card body returned HTTP 401 without a token and was not read | `84fd25912480287da0247647c3d2b4853cb3ee5d` (2024-05-10) | pyannote.audio (PyTorch) | not stated (not read) | not read | **Opt-in** (`[recimport] backend = "pyannote"`, `src/yazses/config.py:1762` comment; `src/yazses/recimport/pyannote_backend.py:70`, `:196`, `Pipeline.from_pretrained(..., token=...)`). Requires accepted conditions (`pyannote_backend.py:162-163`) | No |
| pyannote segmentation 3.0 (`pyannote/segmentation-3.0`) | pyannote | https://huggingface.co/pyannote/segmentation-3.0 | mit (Hub metadata). Gated (`auto`); body returned HTTP 401 | `e66f3d3b9eb0873085418a7b813d3b369bf160bb` (2024-05-10) | pyannote.audio | not stated (not read) | not read | Loaded by the pyannote pipeline (`pyannote_backend.py:76` comment: "the pipeline loads both"). Its weights, converted, are also the default sherpa segmentation model (next row) | No, as the pyannote runtime. The sherpa conversion is benchmarked (below) |
| sherpa-onnx pyannote segmentation 3.0 ONNX (`sherpa-onnx-pyannote-segmentation-3-0.onnx`) | k2-fsa (sherpa-onnx), converting pyannote segmentation 3.0 | Release asset: https://github.com/k2-fsa/sherpa-onnx/releases/download/speaker-segmentation-models/sherpa-onnx-pyannote-segmentation-3-0.tar.bz2 (not a Hub repository) | **Not verified** for the conversion. Upstream pyannote segmentation 3.0 is mit per Hub metadata. sherpa-onnx code is Apache-2.0 (`LICENSE` fetched) | Not a commit. Tag-based URL (`speaker-segmentation-models`); no checksum in code. HEAD returned HTTP 200 on 2026-10-28; `Content-Length` not reported | sherpa-onnx (ONNX Runtime, no torch) | not stated | not stated | **Default** diarizer backend: `src/yazses/config.py:1762` (`backend: str = "sherpa"`); URL `src/yazses/recimport/download.py:22-24`; filename `src/yazses/recimport/diarizer.py:18` | Yes: `results/diarization-ami16_corpus-der.json` (backend recorded as "sherpa-onnx (pyannote segmentation-3.0 + 3D-Speaker ERes2Net)"); `diarization-ami16_corpus-maxspk4.json`, `probes/ami16-shipped.json`, `probes/ami-der.json` |
| 3D-Speaker ERes2Net base, zh-cn ONNX (`3dspeaker-eres2net-base.onnx`) | 3D-Speaker project (repository `modelscope/3D-Speaker`). Variant name in URL: `zh-cn` | Release asset: https://github.com/k2-fsa/sherpa-onnx/releases/download/speaker-recongition-models/3dspeaker_speech_eres2net_base_sv_zh-cn_3dspeaker_16k.onnx (not a Hub repository; tag spelled `recongition` in the URL) | **Not verified** for the weights. 3D-Speaker repository code licence: Apache-2.0 (`LICENSE` fetched, `raw.githubusercontent.com/modelscope/3D-Speaker/main/LICENSE`) | Not a commit. Tag-based URL; no checksum in code. HEAD returned HTTP 200 on 2026-10-28 | sherpa-onnx | not stated | not stated | **Default** diarizer embedding model: `src/yazses/recimport/download.py:26-28`; `src/yazses/recimport/diarizer.py:19` | Yes: `diarization-ami16_corpus-der.json`, `centroid-merge-ami16_corpus-*.json`, `probes/embmodel-test.json` (compares ERes2Net, CAM++ and WeSpeaker variants) |
| Silero VAD, faster-whisper bundled (`silero_vad_v6.onnx`) | Silero Team (`snakers4/silero-vad`, named in `faster_whisper/vad.py:13` comment) | Bundled in the faster-whisper package; no Hub repo fetched | **Not verified** in this pass (licence of the Silero model was not read; faster-whisper package metadata says MIT) | Not a Hub commit. File in the worktree environment: SHA-256 `4cbf549b8326f60f80f2536d9eefeb450a9abe83365a098031c89719f1be17d2`, 1,245,151 bytes (faster-whisper 1.2.1) | ONNX Runtime via faster-whisper | not stated | not stated | **Yes, used**: speech detector for file import (`src/yazses/recimport/audio_io.py:152-160`, `faster_whisper.vad`), and also for the dictation speech check, on by default (see "Consent and fallback"). No download: the file ships in the package | No measurement file names this VAD model. `results/platform-resolution.json` mentions silero in a resolution context only |
| Silero VAD, `silero-vad` package (optional) | Silero Team | Package `silero-vad` (PyPI); not fetched | **Not verified** | Not fetched | `load_silero_vad(onnx=True)` | Per the project's own docstring (`src/yazses/meeting/silero_vad.py:5-8`, measured by the project 2026-08-23): pulls torch and torchaudio, about 3 GB. Not re-measured here | not stated | **Opt-in** (`[meeting] vad_backend = "silero"`, default `calibrated`): `src/yazses/meeting/silero_vad.py:41-46`; `src/yazses/config.py:1834`; `pyproject.toml:321-322` | No |
| MediaPipe FaceLandmarker, float16 bundle (`face_landmarker.task`) | Google (MediaPipe) | https://storage.googleapis.com/mediapipe-models/face_landmarker/face_landmarker/float16/1/face_landmarker.task (`src/yazses/gaze/download.py:27-29`) | **Not verified.** No licence or terms page was read | Not a Hub commit. Versioned path `float16/1`; no checksum in code. HEAD on 2026-10-28: HTTP 200, `Content-Length: 3758596`, `ETag` (MD5, hex) `b0e7274907a1644404fef66b28dd6d85`, `Last-Modified: Wed, 03 May 2023`. File not downloaded, so the hash was not recomputed | MediaPipe Tasks (Python), CPU path | not stated in code or read docs | not read | **Opt-in** (gaze/perception features, both off by default: `src/yazses/config.py:585-586` and `:653`; other camera features reach it too, see "Consent and fallback"): `src/yazses/gaze/download.py:121-130` (fetch once to the user cache, `MIN_MODEL_BYTES`), used by `src/yazses/gaze/mediapipe_backend.py:27-37` and `src/yazses/perception/mediapipe_backend.py:110-120`. At `2d92613d`, `yazses facegesture calibrate` also fetches it, with `[facegesture]` off (`src/yazses/cli.py:6705-6741`) | No (no result file names `face_landmarker`) |
| L2CS-Net (gaze backend `l2cs`, manual install) | Ahmednull/L2CS-Net (named as base model of the LiteRT conversion in Table B); upstream authors not verified here | Not fetched | **Not verified** | Not fetched | PyTorch, via the `l2cs` package | not stated | not stated | **Opt-in**, manual install only: `src/yazses/gaze/l2cs.py:18` (`from l2cs import Pipeline`), `:25` (`weights=None`, comment says the package resolves its bundled ResNet). `src/yazses/gaze/factory.py:12-14` | No |

Notes on A2:

- **Parakeet ONNX mapping.** `src/yazses/stt/parakeet.py` never names a Hub repository;
  it passes the alias to `onnx_asr.load_model`. The `onnx-asr` package is not installed
  in the worktree environment, so which repository it fetches, and at which revision, was
  **not verified**. The conversion card (`istupakov/...`) shows the same alias in its
  example, which suggests the alias belongs to `onnx-asr`, but that is inference from the
  card, not from the library source.
- **Moonshine revision.** The package fetches `UsefulSensors/moonshine` by subfolder
  (`onnx/merged/base/float`, `model.py:5-9`). Because the id is a redirect, the
  repository being read is `moonshine-ai/moonshine`; the file tree was not compared
  against the `onnx/merged/base/float` files that the package uses.

## Table A3: upstream originals (for provenance; not downloaded by YazSes)

| Upstream | Official URL | Licence as stated on the Hub card | Revision (sha) | What the card says about use or limits | Relation to the conversion in Table A1 |
|---|---|---|---|---|---|
| OpenAI Whisper code | https://github.com/openai/whisper | MIT License, "Copyright (c) 2022 OpenAI" (`LICENSE` fetched 2026-10-28) | GitHub repository (not pinned here) | not in scope of the card | The code. The weights are separate (next rows) |
| `openai/whisper-tiny` | https://huggingface.co/openai/whisper-tiny | apache-2.0 (Hub metadata) | `169d4a4341b33bc18d8881c4b69c2e104e1cc0af` | not read in full; the large-v3 card is representative | Upstream of `Systran/faster-whisper-tiny`. The Systran card says `mit` |
| `openai/whisper-tiny.en` | https://huggingface.co/openai/whisper-tiny.en | apache-2.0 | `87c7102498dcde7456f24cfd30239ca606ed9063` | not read in full | Upstream of `Systran/faster-whisper-tiny.en`. Systran says `mit` |
| `openai/whisper-base` | https://huggingface.co/openai/whisper-base | apache-2.0 | `e37978b90ca9030d5170a5c07aadb050351a65bb` | not read in full | Upstream of `Systran/faster-whisper-base`. Systran says `mit` |
| `openai/whisper-base.en` | https://huggingface.co/openai/whisper-base.en | apache-2.0 | `911407f4214e0e1d82085af863093ec0b66f9cd6` | not read in full | Upstream of `Systran/faster-whisper-base.en` (default). Systran says `mit` |
| `openai/whisper-small` | https://huggingface.co/openai/whisper-small | apache-2.0 | `973afd24965f72e36ca33b3055d56a652f456b4d` | not read in full | Upstream of `Systran/faster-whisper-small`. Systran says `mit` |
| `openai/whisper-small.en` | https://huggingface.co/openai/whisper-small.en | apache-2.0 | `e8727524f962ee844a7319d92be39ac1bd25655a` | not read in full | Upstream of `Systran/faster-whisper-small.en`. Systran says `mit` |
| `openai/whisper-medium` | https://huggingface.co/openai/whisper-medium | apache-2.0 | `abdf7c39ab9d0397620ccaea8974cc764cd0953e` | not read in full | Upstream of `Systran/faster-whisper-medium`. Systran says `mit` |
| `openai/whisper-medium.en` | https://huggingface.co/openai/whisper-medium.en | apache-2.0 | `2e98eb6279edf5095af0c8dedb36bdec0acd172b` | not read in full | Upstream of `Systran/faster-whisper-medium.en`. Systran says `mit` |
| `openai/whisper-large` (v1) | https://huggingface.co/openai/whisper-large | **Not verified** (not fetched) | not verified | not verified | Upstream named by `Systran/faster-whisper-large-v1` |
| `openai/whisper-large-v2` | https://huggingface.co/openai/whisper-large-v2 | apache-2.0 | `ae4642769ce2ad8fc292556ccea8e901f1530655` | not read in full | Upstream of `Systran/faster-whisper-large-v2`. Systran says `mit` |
| `openai/whisper-large-v3` | https://huggingface.co/openai/whisper-large-v3 | apache-2.0 (front matter, line 112 of the README) | `06f233fe06e710322aca913c1bc4249a0d71fce1` | Intended users: AI researchers. Caution against surveillance and "subjective classification" (line 499). Not recommended for high-risk domains (line 499). Repetition loops may occur (line 517). No minimum CPU or RAM stated; GPU speed-ups only (lines 306-459) | Upstream of `Systran/faster-whisper-large-v3`. **Licence mismatch**: Systran says `mit`, the upstream card says `apache-2.0` |
| `openai/whisper-large-v3-turbo` | https://huggingface.co/openai/whisper-large-v3-turbo | mit (Hub metadata) | `41f01f3fe87f28c78e2fbf8b568835947dd65ed9` | not read in full | Upstream of `dropbox-dash/faster-whisper-large-v3-turbo` (the redirect target). Both say mit: **matches** |
| `distil-whisper/distil-large-v2` | https://huggingface.co/distil-whisper/distil-large-v2 | mit | `97d2c8f9cae1b0f6c8fc2e173495ee4cedc05843` | not read in full; the Parakeet-v2-style CC licence does not apply here | Upstream of `Systran/faster-distil-whisper-large-v2`. Both mit: matches |
| `distil-whisper/distil-large-v3` | https://huggingface.co/distil-whisper/distil-large-v3 | mit | `8031d2e6ce6631b7fc45629dddfc00271116d981` | not read in full | Upstream of `Systran/faster-distil-whisper-large-v3`. Matches |
| `distil-whisper/distil-large-v3.5` | https://huggingface.co/distil-whisper/distil-large-v3.5 | mit | `728a7691f3ff1d3d971528d3203a6e9559165d41` | not read in full | Upstream of `distil-whisper/distil-large-v3.5-ct2`. The ct2 card cites MIT inherited from OpenAI Whisper (line 65). Matches on the field |
| `distil-whisper/distil-medium.en` | https://huggingface.co/distil-whisper/distil-medium.en | mit | `6e61418885eaf4d5cc9f64e508e80ac5b4c052b7` | not read in full | Upstream of `Systran/faster-distil-whisper-medium.en` (matched by repository name; the Systran card was not read) |
| `distil-whisper/distil-small.en` | https://huggingface.co/distil-whisper/distil-small.en | mit | `9e4a67ca4569c30be43a3fe7fba1621e504f0093` | not read in full | Upstream of `Systran/faster-distil-whisper-small.en` |

Observation for the record: for the non-distil Whisper family, the code is MIT (OpenAI),
the upstream weights cards are Apache-2.0, and every Systran conversion card says MIT.
The conversion card's licence field does not match its upstream card. This document does
not decide which licence governs the weights; it records what the cards say.

## Table A4: benchmarked by YazSes, not used at runtime

| Model | Official URL | Licence (as stated) | Revision (sha) | Benchmark file | Note |
|---|---|---|---|---|---|
| `steja/whisper-small-persian` (fine-tune, converted to CTranslate2 int8 for the benchmark) | https://huggingface.co/steja/whisper-small-persian | apache-2.0 (Hub metadata) | `8c600b6b69f552730abab77a6a46311d673ea584` (2024-11-28); the MANIFEST says `rev 8c600b6b`, which is a prefix of this sha | `results/persian-cvfa-test10559-steja-small.json`, `persian-fleurs-test871-steja-small.json` | Not in `WHISPER_MODELS`; not shipped as a default; the conversion was done for the benchmark only |

## Table B: candidates, NOT used, NOT recommended

Candidate - requires licence review and independent benchmark; no evidence of fitness.
A Hub model existing is not evidence of accuracy or licence suitability. Model cards are
self-reported; none of the figures below was reproduced.

| Track | Candidate (Hub id) | Licence field | Revision (sha, 2026-10-28) | Status and reason |
|---|---|---|---|---|
| Camera/gaze | `litert-community/L2CS-Gaze360-LiteRT` (base model Ahmednull/L2CS-Net) | mit | `f0c19a658e0a67c913e5704b051378200021e85d` | Candidate - requires licence review and independent benchmark; no evidence of fitness. Upstream L2CS-Net licence not verified. On-device timings are the publisher's own |
| Camera/gaze | `BcantCode/GazeInceptionLite` | mit | `89bf6c3a4ad1313bfdc5346f6dd5bab036029b3c` | Candidate - requires licence review and independent benchmark; no evidence of fitness. Card says "clinical validation needed" and "requires separate face/eye detection" |
| Camera/gaze | `Skulleton12/mediapipe-face-landmarker` (a `face_landmarker.task` re-upload) | apache-2.0 | `e8098a34013a130b8d8c88de0772f162b450dfad` | Candidate - requires licence review and independent benchmark; no evidence of fitness. Card has no provenance text. The file size equals the Google asset's `Content-Length` (3,758,596 bytes); the hash was not compared |
| Camera/gaze | `jkyy/actb-face-landmarker` (a `face_landmarker.task` re-upload) | apache-2.0 | `20cb28de63b6989ad8b3e6692ec4e15b9513d424` | Candidate - requires licence review and independent benchmark; no evidence of fitness. Card (in Chinese) says the weights were re-hosted from Google's MediaPipe release under Apache-2.0; this is a third-party statement and was not checked against Google. Same size and LFS SHA-256 as the row above |
| EEG | `braindecode/eegpt-pretrained` | bsd-3-clause | `e41cb3ae2ce4fd9eb736862292c91f8128d15618` | Candidate - requires licence review and independent benchmark; no evidence of fitness. Pretrained EEG model for `braindecode`; no EEG task, electrode set or accuracy was checked |
| EMG | `braindecode/VEMG2Pose-emg2pose` | cc-by-nc-sa-4.0 | `12043578f59ad21c206aa3229196d1736da0ff70` | Candidate - requires licence review and independent benchmark; no evidence of fitness. Card: weights are Meta's, under CC BY-NC-SA 4.0 (non-commercial, share-alike); UmeTrack labels CC BY-NC 4.0 (lines 35-38) |

Search results with no relevant hit: `openseeface` returned 0 models (search API, 2026-10-28), so
**none identified** for OpenSeeFace. EEG and EMG keyword searches returned many unrelated
hits (for example GGUF language models for "em" in German), which were not padded into the
table.

## Offline and cache behaviour

Line numbers in this section are for `2d92613d`.

- **Where models live.** The Hub cache is `HF_HUB_CACHE`, else `HF_HOME/hub`, else
  `$XDG_CACHE_HOME/huggingface/hub` (default `~/.cache/huggingface/hub`).
  `src/yazses/stt/download.py:151-169` (`hub_cache_dir`). `docs/models.md:108-109` says the
  same path on Linux, macOS and Windows. MediaPipe and sherpa files are not in the Hub
  cache (see below).
- **Default engine.** `src/yazses/config.py:23` (`engine = "faster-whisper"`) and
  `src/yazses/config.py:43` (`model = "base.en"`).
- **Whisper load, cache first.** `src/yazses/stt/faster_whisper.py:41-45` calls
  `WhisperModel(..., local_files_only=True)` first. If that raises, it logs "not in the
  local cache; downloading it once" (line 64) and calls `WhisperModel` again with network
  access (line 67); an unsupported `compute_type` is raised without that second call
  (lines 58-61). Failures of the second call become `ComputeTypeUnsupportedError`,
  `DeviceUnavailableError` or `ModelUnavailableError` (lines 68-90). The docstring
  (`faster_whisper.py:15-36`) records a measured hang on a cached model when the hub was
  consulted on every start.
- **Explicit download.** `src/yazses/stt/download.py:285-298` (`download_stt_model`) calls
  `faster_whisper.utils.download_model(name)` **without a `revision` argument**
  (`stt/download.py:296`). faster-whisper 1.2.1 defaults `revision` to `None`
  (`faster_whisper/utils.py:54`), which resolves to the repository's default branch at the
  time of download.
- **No revision pins anywhere in the loaders.** Searched `src/yazses/stt`,
  `src/yazses/recimport`, `src/yazses/gaze`, `src/yazses/perception`,
  `src/yazses/voiceprint`, `src/yazses/meeting`, `src/yazses/models`,
  `src/yazses/facegesture` and `src/yazses/system/hfcache.py` for `revision`, `checksum`
  and `sha256`: no model loader passes a revision or checks a hash (the hits are comments,
  the cache-folder scan in `stt/download.py`, and hashes of screen and camera
  identifiers). Hub loads are therefore floating. The sherpa and MediaPipe URLs are
  versioned by tag or path but carry no hash.
- **Parakeet.** `src/yazses/stt/parakeet.py:152-196`. `onnx_asr.load_model` has no offline
  switch (comment at `parakeet.py:188-193`), so the whole load is wrapped in
  `load_cache_first` (`parakeet.py:194-196`). No revision argument (`parakeet.py:164`,
  `:173`).
- **Moonshine.** `src/yazses/stt/moonshine.py:131-152` wraps the load in `load_cache_first`.
  That load runs at the first decode (`moonshine.py:175`), not when the engine is built
  (`moonshine.py:79-86` only imports the package). The installed package's download
  (`moonshine_onnx/model.py:2-11`, `hf_hub_download` of `UsefulSensors/moonshine`) passes
  no revision.
- **Shared mechanism.** `src/yazses/system/hfcache.py:140-175` (`load_cache_first`). It
  first runs the load with `HF_HUB_OFFLINE=1` (`cache_first`, lines 86-137). On failure it
  logs and retries online (lines 168-175). If the user already set offline mode, there is
  one attempt only (lines 166-167). The flag is process-global during the load (module
  docstring, `hfcache.py:33-36`). A caller that also names its model (ECAPA, pyannote) has
  the retry decided by `models/registry.ensure_model` (ADR-035; `hfcache.py:162-165`,
  `:186-218`), at policy `auto`, which downloads; for these two the single attempt in
  offline mode is at `hfcache.py:192-208`.
- **Gated pyannote.** `src/yazses/recimport/pyannote_backend.py:85-88` (token env names),
  `:115-119` (`token=True` uses the stored login), `:167-173` (the user must accept the
  conditions on both repositories), `:287-295` (load through `load_cache_first`).
- **ECAPA.** `src/yazses/voiceprint/ecapa.py:27-37`, through `load_cache_first`.
- **Sherpa diarization (default).** Models are not fetched by the diarizer at run time.
  `src/yazses/recimport/diarizer.py:30-37` (`model_dir`, from the platform data directory
  `diarization/`, or `[recimport] model_dir`). `SherpaDiarizer` raises `FileNotFoundError`
  when the files are missing (`diarizer.py:91-95`) and points at
  `yazses transcribe --download-models`. The download itself is
  `src/yazses/recimport/download.py:32-57`, using `urllib`, no checksum.
- **MediaPipe FaceLandmarker.** `src/yazses/gaze/download.py:121-141` fetches once into the
  user cache (`model_dir`, `gaze/download.py:42-45`), through a `.part` file and with a minimum
  size of 1,000,000 bytes (`MIN_MODEL_BYTES`, `gaze/download.py:39`). A truncated transfer is
  rejected when `Content-Length` disagrees (`gaze/download.py:112-115`). No checksum. Three
  backends call it: `src/yazses/gaze/mediapipe_backend.py:65`,
  `src/yazses/perception/mediapipe_backend.py:120`,
  `src/yazses/facegesture/backend.py:797-799`. The fetch uses `urllib`, so
  `HF_HUB_OFFLINE` does not govern it.
- **Silero (faster-whisper bundled).** No download; the ONNX file ships in the package
  (`faster_whisper/assets/silero_vad_v6.onnx`). `src/yazses/recimport/audio_io.py:138-183`
  (`holds_no_speech`).
- **Silero (optional package).** The `src/yazses/meeting/silero_vad.py:7-9` docstring says
  the wheel carries the ONNX and no model is downloaded. Not verified (package not
  installed).
- **Repository-level rule.** `AGENTS.md` (Non-negotiable rule 1) requires that outbound
  network paths are registered and classified in ADR-019. The MediaPipe fetch has a row
  there (`design/adr/adr-019-egress-inventory-and-escalation.md:40`), and the loaders that
  ask a library for a model by name are listed from line 280. Only those parts of the ADR
  were read.

Corrected on 2026-12-04: the earlier text of this section had line numbers that no longer
matched; did not mention the compute-type and device errors, that Moonshine loads at the
first decode, or that ECAPA and pyannote go through `ensure_model`; omitted the
face-switch caller of the MediaPipe fetch; and placed the "one outbound path" remark in
`gaze/mediapipe_backend.py` (it is in
`src/yazses/perception/mediapipe_backend.py:102-106`).

## Consent and fallback

Established by reading the code at `2d92613d`. No download or failure was exercised.

For all families:

- **No download-policy setting.** The inventoried fetches that go through
  `models/registry.ensure_model` (ECAPA, pyannote, MediaPipe) pass `auto`
  (`src/yazses/system/hfcache.py:44-47`, `src/yazses/gaze/download.py:133-140`). The
  Whisper, Parakeet, Moonshine and sherpa paths do not call it.
- **Enabling a feature is not a question.** `yazses features enable <name>` writes the
  config and installs missing packages without asking for confirmation
  (`src/yazses/cli.py:2736-2745`, `:2789-2844`; the Windows add-on route does ask before
  fetching a package add-on, `cli.py:2910-2912`). A size note is printed only when
  packages are missing (`cli.py:2802-2814`). The command does not fetch model weights
  itself.
- **Offline switch.** With `HF_HUB_OFFLINE=1`, `load_cache_first` makes one attempt
  (`hfcache.py:166-167`; for ECAPA and pyannote, which name their model,
  `hfcache.py:192-208`). It cannot govern the MediaPipe or sherpa fetches (`urllib`).
- **"Off by default" is a statement about configuration, not about every command.** Some
  commands reach a model while the feature that owns it is off (next list).

### Commands that fetch a model while the owning feature is off

Each fetches only when the model is not already on disk.

| Command | Switch that is off or not read | What it can fetch |
|---|---|---|
| `yazses facegesture calibrate` | `[facegesture] enabled`: no check (`cli.py:6705-6741`) | MediaPipe FaceLandmarker |
| `yazses meeting recover <id>` | `[meeting] enabled`: no check (`cli.py:1056-1073`) | faster-whisper; pyannote when `[meeting] backend = "pyannote"` and `diarize` (default true) |
| `yazses transcribe` | `[recimport] enabled`: no check (`cli.py:9761-9810`) | faster-whisper; pyannote when diarization is on and `[recimport] backend = "pyannote"`; `--diarize` overrides `diarize = false` |
| MCP `transcribe` tool (`yazses mcp-server`) | Always offered, with no `[mcp]` switch (`mcp/server.py:242`); `[recimport] enabled`: no check (`:45-48`) | faster-whisper; pyannote as above, and the caller can pass `diarize` |
| `yazses tune` (`--retranscribe` is the default) | `[learning] enabled`: no check; the command needs an existing corpus file (`cli.py:9553-9585`) | faster-whisper `[learning] tune_model` (default `small.en`, `config.py:579`) |

`yazses transcribe --download-models` also runs with `[recimport]` off, but the download is
what was asked for. These refuse or build nothing while their feature is off:
`yazses gaze calibrate` and `yazses gaze measure` (`[gaze] enabled`;
`cli.py:7379-7387`, `:7873-7880`, `src/yazses/gaze/calibrate.py:33-38`), meeting start
(`core/daemon.py:9125-9127`), the ECAPA builder behind `yazses meeting enroll`,
`yazses enroll-voice` and transcript naming (`src/yazses/voiceprint/factory.py:54-55`),
and the daemon's gaze and face-switch builders (`gaze/factory.py:75-76`,
`core/daemon.py:2923-2924`).

### How the download routes were searched

A text search of `src/yazses` (and `scripts/`) at `2d92613d` for the download and load
calls (`ensure_model`, `ensure_face_landmarker`, `download_stt_model`, `download_model`,
`download_models`, `load_cache_first`, `WhisperModel(`, `from_pretrained`, `from_hparams`,
`hf_hub_download`, `snapshot_download`, `load_model(`, `load_silero_vad`, `urlopen`,
`urlretrieve`), for the factories (`build_engine`, `build_diarizer`, `build_embedder`,
`build_gaze`, `build_perception_source`, `build_tts`) and for direct construction of the
engine, diarizer, speaker-encoder and camera backend classes, followed by reading each
caller up to a command, a daemon builder, the MCP tool or the settings window. The
"Downloads when" lists below are what that search found. They are not proven exhaustive:
a text search can miss an indirect call, and what third-party libraries fetch on their own
was not inspected. Not included: developer scripts under `scripts/` that load models
(for example `bench-stt.py`, `bench-decode-latency.py`, `bench-pyannote-pipelines.py`),
the Android app, and the download routes of the models without a row (see "Not
verified").

### faster-whisper (default engine)

- **Downloads when** the model is not cached and one of these runs:
  - daemon start, for `[stt] model` (`src/yazses/core/daemon.py:2072-2073`); the same
    build runs again on a reload after `[stt] idle_unload_s` (default 0, `config.py:164`;
    `core/daemon.py:1756-1766`);
  - with `[latency] enabled` (off by default, `config.py:1855`), high load builds the
    light model in the background (`core/daemon.py:7924-7927`,
    `src/yazses/latency/pool.py:88-116`);
  - `yazses verify` (`src/yazses/cli.py:4272-4283`);
  - `yazses transcribe` (`cli.py:9849-9851`), which the settings window also runs for a
    file (`src/yazses/settingsui/files.py:36-51`);
  - `yazses meeting recover` (`cli.py:1073` to `src/yazses/meeting/recover.py:110`,
    `src/yazses/meeting/finalize.py:66` and `src/yazses/recimport/pipeline.py:140-141`);
  - the MCP `transcribe` tool (`src/yazses/mcp/server.py:34-48`, then
    `recimport/pipeline.py:140-141`);
  - `yazses tune --retranscribe`, which loads `[learning] tune_model`
    (`cli.py:9569-9585`);
  - a fallback from Parakeet, Moonshine or an unknown engine name
    (`src/yazses/stt/factory.py:81-131`);
  - on request: `yazses model download <name>` (`cli.py:8458-8500`), `yazses language set`
    (`cli.py:507-514`, `src/yazses/language/service.py:464-467`) and a language change in
    the settings window.

  `transcribe`, `meeting recover` and the MCP tool always use faster-whisper, whatever
  `[stt] engine` says: the model is the section's `model`, else `[stt] model`, with
  `base.en` in place of a Parakeet or Moonshine name
  (`src/yazses/stt/decoder_settings.py:120-132`). A meeting recorded by the daemon uses
  the daemon's already built engine (`core/daemon.py:9161`).
- **Asked?** Not at daemon start, and not by `verify`, `transcribe` (from a terminal or
  the settings window), `meeting recover`, `tune`, the MCP tool, a fallback or the latency
  governor: the first use downloads without a prompt. At daemon start a desktop
  notification announces it (`core/daemon.py:1279-1320`) unless offline mode is set or
  `[stt] model` is already cached. The user is asked by `yazses language set` (a question
  about the whole plan; `--yes` skips it, and `--no-download` refuses a missing model;
  `cli.py:469-475`, `:498-505`) and by the settings window when a language profile needs a
  model (default answer No; `src/yazses/settingsui/app.py:1904-1923`,
  `settingsui/language_view.py:73-84`). `yazses model download <name>` is itself the
  request.
- **Offline or failed.** `ModelUnavailableError` (`stt/faster_whisper.py:68-90`), with no
  further retry (`src/yazses/stt/errors.py:278-282`) and no substitute model. The daemon
  stays up in the ERROR state and reports why (`core/daemon.py:1037-1046`, `:1105-1131`);
  `transcribe` exits 1 (`cli.py:9858-9865`); `meeting recover` exits 1 and keeps the
  recording (`cli.py:1072-1081`); the latency governor keeps the loaded model
  (`latency/pool.py:123-131`). With offline mode set, the second `WhisperModel` call is
  still made; YazSes relies on `huggingface_hub` to refuse the network (not tested here).
- **Upstream edge case.** If a model directory has no `tokenizer.json`, faster-whisper
  1.2.1 fetches the `openai/whisper-tiny` (or `.en`) tokenizer, a call that does not
  receive `local_files_only` (`faster_whisper/transcribe.py:700-708`).

### Parakeet

- **Downloads when** `[stt] engine = "parakeet"`
  (`yazses features enable stt-parakeet`, `src/yazses/system/features.py:175-176`) and the
  engine is built with no cached weights (`stt/parakeet.py:84-85`). It is built only
  through `build_engine` (`stt/factory.py:76-80`): at daemon start, on an idle-unload
  reload, by the latency governor and by `yazses verify` (cites as for faster-whisper).
  `transcribe`, `meeting recover` and the MCP tool do not use it.
- **Asked?** No prompt. The feature text, echoed on enable, says it "Downloads the model
  (~600 MB) on first use" (`system/features.py:472-479`); someone who edits the config by
  hand does not see it. The daemon's download notification looks at `[stt] model` with the
  Hub-cache rule for speech models, not at the files `onnx-asr` loads
  (`core/daemon.py:1297-1305`, `stt/download.py:260-282`), so it does not reliably report
  this download. Which cache folder `onnx-asr` creates was not verified.
- **Offline or failed.** Cache attempt, then one online attempt (`hfcache.py:166-175`). If
  loading fails, or `onnx-asr` is missing, YazSes **falls back to faster-whisper** with a
  logged warning (`src/yazses/stt/factory.py:81-97`, `:135-158`), replacing a Parakeet
  model name with the Whisper default (`stt/factory.py:281-298`). That fallback may itself
  need a download and can end in the ERROR state. A language the engine cannot do is
  refused before loading, with no fallback (`stt/factory.py:71-75`).

### Moonshine

- **Downloads when** `[stt] engine = "moonshine"`
  (`yazses features enable stt-moonshine`, `system/features.py:179-180`) and the **first
  audio is decoded** (`stt/moonshine.py:131-152`, `:175`) by an engine from `build_engine`
  (`stt/factory.py:98-102`): the daemon's (including after an idle-unload reload or in the
  latency governor) or the one `yazses verify` builds (`cli.py:4281-4283`). `transcribe`,
  `meeting recover` and the MCP tool do not use it.
- **Asked?** No prompt. The feature text does not mention a download
  (`system/features.py:480-486`), and no desktop notification is tied to the Moonshine
  weights. Two messages can still appear. The daemon's start-up notice checks
  `[stt] model` whatever the engine (`core/daemon.py:2072`, `:1297-1318`). With
  `[stt] model = "moonshine/..."` it treats the name as a Hub id
  (`stt/download.py:139-141`) and looks for that repository's cache folder (`:271-281`),
  while the installed package downloads `UsefulSensors/moonshine`. So, by reading the
  code, unless offline mode is set or that folder (or a local path of that name) exists,
  "YazSes is downloading its speech model" is sent at daemon start even when the weights
  are cached, and nothing is downloaded at that moment. With another `[stt] model`
  value, the notice is about that name, not the Moonshine checkpoint in use. Separately,
  when the cache-only attempt at the first decode fails, `load_cache_first` writes an INFO
  log line ending "downloading it once" (`hfcache.py:171-183`).
- **Offline or failed.** A missing package is caught at construction and falls back to
  faster-whisper (`stt/factory.py:98-118`). A failed **weight download is not covered by
  that fallback**, because it happens at the first decode: the burst fails and is reported
  as a pipeline error (`core/daemon.py:6317-6339`), and the next decode tries again.

### ECAPA speaker encoder (SpeechBrain)

- **Downloads when** `[voiceprint] enabled = true` (off by default, `config.py:872`;
  backend `ecapa`, `:873`; `src/yazses/voiceprint/factory.py:52-75`) and the encoder is
  built with no cached weights: at daemon start (`core/daemon.py:2318-2324`),
  `yazses meeting enroll` (`cli.py:1304`), `yazses enroll-voice` (`cli.py:6600`), or a
  diarized `yazses transcribe` with `name_from_voiceprints` (default true), including one
  the settings window runs (`cli.py:9874-9876`, `:10001-10022`; the encoder is built
  before the stored voiceprint is read). `meeting recover` and the MCP tool build no
  encoder (`meeting/recover.py:110-114`, `mcp/server.py:48`).
- **Asked?** No prompt once the feature is on (`voiceprint/ecapa.py:19-37`).
- **Offline or failed.** In offline mode there is one cache attempt
  (`hfcache.py:192-208`). The builder logs a warning and returns nothing
  (`voiceprint/factory.py:69-75`); voiceprint-dependent features stay dormant
  (`core/daemon.py:2325-2333`).

### pyannote (gated, optional diarizer)

- **Downloads when** `backend = "pyannote"` is set, diarization is on and one of these
  runs: `yazses transcribe` (with `--diarize` or `[recimport] diarize`; also from the
  settings window) or the MCP tool (`src/yazses/recimport/pipeline.py:163-164`);
  `yazses meeting recover`, which reads `[meeting]` and does not require
  `[meeting] enabled` (`cli.py:1073`, `meeting/recover.py:110`, `meeting/finalize.py:66`,
  `recimport/pipeline.py:163-164`); or meeting start, which does require it
  (`core/daemon.py:9125-9127`, `:9157-9166`; the stop pass builds the diarizer again if
  that build returned nothing). Defaults: `[recimport] diarize` false and backend `sherpa`
  (`config.py:1959`, `:1962`); `[meeting] enabled` false, `diarize` true, backend `sherpa`
  (`:2007`, `:2017`, `:2020`).
- **Asked?** The user must first install the extra by hand (`pyproject.toml:345-347`),
  accept the conditions on both repositories and supply a token
  (`recimport/pyannote_backend.py:167-173`). After that the download has no prompt
  (`pyannote_backend.py:287-295`). YazSes disables the library's telemetry
  (`pyannote_backend.py:96-106`, `:268`).
- **Offline or failed.** In offline mode there is one cache attempt
  (`hfcache.py:192-208`). An access failure is turned into instructions
  (`pyannote_backend.py:157-174`). The diarizer builder logs a warning and returns nothing,
  so the result is a transcript without speaker labels
  (`src/yazses/recimport/factory.py:199-223`). No switch to sherpa.

### sherpa-onnx diarization models (default diarizer)

- **Downloads when** the user runs `yazses transcribe --download-models`
  (`cli.py:9694-9696`, `:9765-9777`). A diarized run does not download them
  (`cli.py:9713-9716`).
- **Asked?** The command is the request; there is no further prompt.
- **Offline or failed.** The download command reports "Model download failed" and exits 1
  (`cli.py:9765-9777`). The fetch sets no timeout or checksum, and the speaker model is
  written straight to its final name (`recimport/download.py:47`, `:55-57`). A diarized run
  without the files gives a transcript without speaker labels, with a warning
  (`recimport/factory.py:218-223`).

### MediaPipe FaceLandmarker

- **Downloads when** a camera backend is built, `face_landmarker.task` is absent and no
  `model_path` override is set. The camera features are off by default (`config.py:628`,
  `:709`, `:770`, `:1607`, `:2438`), but that does **not** cover
  `yazses facegesture calibrate`:
  - **`yazses facegesture calibrate`, with the feature off.** It has no `enabled` check
    (`cli.py:6705-6741`; `_camera_guard`, `cli.py:7079-7112`, only stops the command when
    a running daemon holds the camera). With `mediapipe` installed, the model absent and
    `[facegesture] model_path` empty, it downloads from Google without asking
    (`src/yazses/facegesture/backend.py:785-799`), before the camera is opened or any
    Enter prompt (`cli.py:6740-6749`, `:6773-6776`).
  - `yazses gaze calibrate`, which requires `[gaze] enabled` (`cli.py:7379-7387`) and also
    installs missing gaze packages unasked (`cli.py:7392-7399`).
  - `yazses gaze measure`, which requires `[gaze] enabled` and a saved calibration
    (`cli.py:7873-7899`).
  - The daemon with gaze routing configured and calibrated (`core/daemon.py:3787-3873`).
  - The daemon's face switch, when `[facegesture] enabled` and it keeps its own camera
    (`core/daemon.py:2923-2924`, `facegesture/backend.py:371-376`).
  - The shared perception source used by perception, head pointer or camera gestures,
    which builds its model when the first consumer takes the camera rather than at start
    (`core/daemon.py:3994-4041`).
- **Asked?** **No, and nothing says it is happening.** The fetch has no log line or
  notification, and its optional `echo` message is passed by none of the three callers
  (`gaze/download.py:121-141`). The gaze and face-switch feature texts do not mention a
  download (`system/features.py:1146-1155`).
- **Offline or failed.** The fetch raises (`gaze/download.py:135-140`). Gaze is not built
  (`src/yazses/gaze/factory.py:113-123`), the perception source reports failure and its
  features stay dormant (`src/yazses/perception/source.py:637-685`), the face switch
  continues without a model (`facegesture/backend.py:807-810`), and
  `facegesture calibrate` exits 1 (`cli.py:6742-6748`). No setting forbids the fetch. For
  an air-gapped machine, place the file in the model directory (`gaze/download.py:42-45`)
  or set `[gaze] model_path` (`config.py:630`; the face switch and its calibration read
  `[facegesture] model_path`, `facegesture/backend.py:797`).

### L2CS-Net

- **Downloads when:** not established. It needs a manual package install
  (`pyproject.toml:378-384`), `[gaze] enabled` and `[gaze] backend = "l2cs"`; it is built
  only by `build_gaze` (`gaze/factory.py:75-76`, `:110-112`: the daemon, `gaze calibrate`
  and `gaze measure`). YazSes fetches nothing itself and passes `weights=None`
  (`src/yazses/gaze/l2cs.py:53-57`); what the `l2cs` package then does was not verified
  (not installed).
- **Offline or failed.** If the backend cannot be built, gaze stays off
  (`gaze/factory.py:113-123`).

### Silero VAD

- **Bundled copy (faster-whisper).** No download and nothing to ask. It is used by the
  dictation speech check, **on by default** (`config.py:480`,
  `core/daemon.py:5227-5236`, `src/yazses/audio/speech_presence.py:55-57`), by file import
  and the meeting post-pass, including `meeting recover` (`recimport/pipeline.py:148-157`),
  and by `yazses verify` (`cli.py:4285-4296`). If the
  detector cannot run it answers "unknown" and processing continues
  (`recimport/audio_io.py:182-183`).
- **`silero-vad` package.** Used only with the `silero` extra (`pyproject.toml:358`) and
  `[meeting] vad_backend = "silero"` (default `calibrated`, `config.py:2034`). YazSes
  starts no download (per the docstring cited above). If it cannot load, meetings use the
  calibrated gate (`meeting/silero_vad.py:54-61`, `src/yazses/meeting/vad.py:38-61`).

### Memory and CPU assumptions

- **Measured by the project** for `tiny.en`, `base.en` and `small.en` only, int8 on CPU,
  copied here and not re-measured. On an AMD Ryzen 5 PRO 4650U: 165 / 202 / 384 MB after
  load and 272 / 344 / 618 MB peak (`docs/models.md:23-31`). On an Intel Core i7-1370P:
  285 / 370 / 712 MB peak (`docs/how-to/low-ram-models.md:12-26`). These are footprints,
  not minimum requirements, and no model revision is recorded for them.
- **Stated by a model card:** "At least 2GB RAM" for Parakeet, in a GPU-oriented card
  (Table A2).
- **Not stated** for the other models. Closing the gap needs either a statement in the
  model card of the exact revision, or a YazSes measurement committed under `results/`
  that records peak resident memory, CPU model, thread count, compute type, runtime
  version and model revision or file hash.

## Verification log

All requests were GET (or HEAD where marked). No Hugging Face token was used. No upload
or write request was made. Status is the HTTP status observed on 2026-10-28.

Hugging Face public API (`/api/models/<id>`), 200 unless noted:

- `Systran/faster-whisper-tiny`, `-tiny.en`, `-base`, `-base.en`, `-small`, `-small.en`, `-medium`, `-medium.en`, `-large-v1`, `-large-v2`, `-large-v3`, `faster-distil-whisper-large-v2`, `faster-distil-whisper-large-v3`, `faster-distil-whisper-medium.en`, `faster-distil-whisper-small.en`: all 200.
- `distil-whisper/distil-large-v3.5-ct2`: 200.
- `mobiuslabsgmbh/faster-whisper-large-v3-turbo`: **307** (redirect); followed to `dropbox-dash/faster-whisper-large-v3-turbo`: 200.
- `UsefulSensors/moonshine`: **307** (redirect); followed to `moonshine-ai/moonshine`: 200.
- `nvidia/parakeet-tdt-0.6b-v2`: 200. `nvidia/parakeet-tdt-0.6b-v3`: 200.
- `istupakov/parakeet-tdt-0.6b-v2-onnx`: 200.
- `speechbrain/spkrec-ecapa-voxceleb`: 200.
- `pyannote/speaker-diarization-3.1`: 200 (metadata). `pyannote/segmentation-3.0`: 200 (metadata).
- `openai/whisper-large-v3`: 200. `openai/whisper-tiny`, `-tiny.en`, `-base`, `-base.en`, `-small`, `-small.en`, `-medium`, `-medium.en`, `-large-v2`, `-large-v3-turbo`: 200 (metadata).
- `distil-whisper/distil-large-v3`, `-distil-large-v2`, `-distil-large-v3.5`, `-distil-small.en`, `-distil-medium.en`: 200 (metadata).
- `litert-community/L2CS-Gaze360-LiteRT`, `BcantCode/GazeInceptionLite`, `jkyy/actb-face-landmarker`, `Skulleton12/mediapipe-face-landmarker`, `braindecode/eegpt-pretrained`, `braindecode/VEMG2Pose-emg2pose`: 200.
- `Skulleton12/mediapipe-face-landmarker?blobs=true`, `jkyy/actb-face-landmarker?blobs=true`: 200 (file size and LFS SHA-256 of `face_landmarker.task`).
- `steja/whisper-small-persian`: 200.
- Hugging Face search: `api/models?search=gaze`, `face+landmarker`, `openseeface`, `eeg`, `emg`; `api/datasets?search=eeg`, `emg`: all 200.

Hugging Face raw model cards (`/<id>/raw/main/README.md`):

- Systran (15 repos), `distil-whisper/distil-large-v3.5-ct2`, `nvidia/parakeet-tdt-0.6b-v2`, `nvidia/parakeet-tdt-0.6b-v3`, `istupakov/parakeet-tdt-0.6b-v2-onnx`, `speechbrain/spkrec-ecapa-voxceleb`, `openai/whisper-large-v3`: 200.
- `mobiuslabsgmbh/faster-whisper-large-v3-turbo`: 307, followed to `dropbox-dash/...`: 200.
- `UsefulSensors/moonshine`: 307, followed to `moonshine-ai/moonshine`: 200.
- `pyannote/speaker-diarization-3.1`, `pyannote/segmentation-3.0`: **401** (gated; not read).
- `Skulleton12/mediapipe-face-landmarker`, `jkyy/actb-face-landmarker`, `litert-community/L2CS-Gaze360-LiteRT`, `braindecode/VEMG2Pose-emg2pose`, `braindecode/eegpt-pretrained`, `BcantCode/GazeInceptionLite`: 200.

Other hosts:

- `https://raw.githubusercontent.com/openai/whisper/main/LICENSE`: 200 (MIT License, Copyright 2022 OpenAI).
- `https://raw.githubusercontent.com/k2-fsa/sherpa-onnx/master/LICENSE`: 200 (Apache License 2.0; code licence, not model licence).
- `https://raw.githubusercontent.com/modelscope/3D-Speaker/main/LICENSE`: 200 (Apache License 2.0; code licence, not model licence).
- `HEAD https://storage.googleapis.com/mediapipe-models/face_landmarker/face_landmarker/float16/1/face_landmarker.task`: 200, `Content-Length: 3758596`, `ETag` `b0e7274907a1644404fef66b28dd6d85`, `Last-Modified: Wed, 03 May 2023 18:02:21 GMT`.
- `HEAD https://github.com/k2-fsa/sherpa-onnx/releases/download/speaker-segmentation-models/sherpa-onnx-pyannote-segmentation-3-0.tar.bz2`: 200 (after redirects).
- `HEAD https://github.com/k2-fsa/sherpa-onnx/releases/download/speaker-recongition-models/3dspeaker_speech_eres2net_base_sv_zh-cn_3dspeaker_16k.onnx`: 200 (after redirects).

Local (no network) checks in the worktree:

- `faster_whisper/utils.py` `_MODELS` (faster-whisper 1.2.1 in `.venv`) compared with `src/yazses/stt/download.py:47-67`: same keys and repository ids (19 keys each; identical key set and repository ids).
- `faster_whisper/assets/silero_vad_v6.onnx`: SHA-256 and size recorded above.
- `.venv/lib/python3.14/site-packages/moonshine_onnx/model.py`: repository id and file layout.

## Not verified

- **Parakeet ONNX source.** Which repository `onnx-asr` fetches for `nemo-parakeet-tdt-0.6b-v2`, and at which revision. `onnx-asr` is not installed in this worktree.
- **Moonshine redirect.** Whether `UsefulSensors/moonshine` → `moonshine-ai/moonshine` is permanent, and whether the `onnx/merged/base/float` files are unchanged since the package was released.
- **`mobiuslabsgmbh` redirect.** Same questions for `mobiuslabsgmbh/faster-whisper-large-v3-turbo` → `dropbox-dash/...`.
- **Gated pyannote model bodies.** Model card text (intended use, limits, hardware) of `pyannote/speaker-diarization-3.1` and `pyannote/segmentation-3.0` was not read (HTTP 401 without a token). Only Hub metadata (MIT, gated) was read.
- **Licence of sherpa-hosted conversions.** The sherpa-onnx segmentation 3.0 and 3D-Speaker ERes2Net `.onnx` files: licence of the weights not read; only the code licences were fetched.
- **MediaPipe FaceLandmarker licence and hash.** Google's terms for the `.task` file were not read. The file was not downloaded, so its SHA-256 and MD5 were not recomputed; only the HTTP headers were recorded.
- **Silero VAD licence.** Not read. The `silero-vad` package was not installed or fetched.
- **L2CS-Net.** Upstream origin, weights, licence and revision were not verified; the `l2cs` package was not installed.
- **Upstream `openai/whisper-large` (v1), and the full text of most upstream Whisper cards.** Only licence fields and selected sections were read.
- **Parakeet, Moonshine, ECAPA hardware figures for CPU.** Not stated in the cards read; no CPU figure is given here.
- **Consent and failure behaviour at run time.** Read from the code at `2d92613d`, not exercised. `onnx-asr`, `speechbrain`, `pyannote.audio`, `silero-vad`, `l2cs`, `mediapipe` and `sherpa-onnx` were not installed, so what those libraries fetch or send on their own was not inspected.
- **Redistribution of the bundled Silero file.** The manifest records `redistributed_by_yazses: false` for it; that has not been confirmed. `NOTICE:23-30` says the Windows and macOS bundles redistribute faster-whisper, and the snap (`snap/snapcraft.yaml:160`, a Python part) and the container image (`packaging/docker/Dockerfile:59-65`) install YazSes with its dependencies, which include the faster-whisper package that carries `silero_vad_v6.onnx` in the worktree environment. No built artifact was inspected for the file, and the Silero model licence has not been read. This needs a licence reading before "licence verified for redistributed weights" can be claimed. The Windows spec also collects the `onnx_asr` data files (`packaging/windows/yazses.spec:68-69`); their contents were not inspected.
- **Models without a row.** The Kokoro read-back voice (`src/yazses/tts/download.py:21`), the GGUF language models (`src/yazses/commands/model_manager.py:56`, `:66`) and the Resemblyzer weights of the alternative voiceprint backend (`src/yazses/voiceprint/factory.py:63-66`) are not inventoried, and their download routes were not swept.
- **Benchmark-to-revision link.** Result files record model names, not Hub repositories or revisions, except the Persian `cvfa-small` file (see Table A1). Benchmarked numbers cannot be tied to a sha.
- **Candidate fitness.** None of the Table B candidates was run, benchmarked or validated; their card figures are self-reported.
- **EEG and EMG search coverage.** Keyword searches only; not a survey.
