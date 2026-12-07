# Pre-publication security, privacy and licence inventory: live Hugging Face artifacts

**Status: BLOCKED until the owner approves in writing.** This is an inventory and a review aid.
It is not an approval, and it changes no flag in `huggingface/manifest.json`.
Drafted 2026-12-03; the revocation draft in section 4.1 was added on 2026-12-04. Scope: issue #726
(HF-010).

Scope: the four live destinations in `huggingface/manifest.json` (organization card, showcase,
benchmark dataset, demo Space), the Collection, and the personal `mskazemi` profile text (#726
names it; section 1.7). The synthetic static HCI Space (#693) is not live and is covered by its
own gate in section 2.1.

Evidence: a static reading of repository files, the offline preflight, and offline searches,
all done on 2026-12-03 (section 4.1 carries its own date). No Hub page was fetched and no Space was
run. Anything about the Hub's own behaviour is **NOT VERIFIED**.

## 0. Sign-off (open)

| Item | State |
|---|---|
| Owner approval, organization card | OPEN (what happens to the existing `yazses` card and Collection, `HF_LAUNCH_STATUS_MATRIX.md` section 1) |
| Owner approval, showcase | OPEN |
| Owner approval, benchmark dataset | OPEN |
| Owner approval, hosted demo Space (hosted-audio policy, section 2.2) | OPEN |
| Owner approval, Collection | OPEN (which Collection is canonical) |
| Owner approval, personal `mskazemi` profile text (section 1.7) | OPEN (draft only; not a manifest destination) |
| Owner approval and live check, revocation and rollback draft (section 4.1) | OPEN (drafted 2026-12-04; not tried on the Hub) |
| Reviewer name and date | OPEN. Not filled in by this document |
| Overall release | **BLOCKED** until the owner approves each artifact in writing |

**Manifest approvals:** the owner set `owner_approved: true` in `huggingface/manifest.json` for the
organization card, showcase, benchmark dataset, demo Space and the Collection (commit `3d3042e8`).
That approval predates #726 and does not record the #726 privacy and licence sign-off, which stays
open above. This document does not change the flags. See section 6 for what `--require-approved`
checks.

## 1. Per-artifact review

### 1.1 Organization card, Space `yazses/README` (manifest `org-card`)

- **Files (preflight plan, 2026-12-03):** `README.md`, 6116 bytes, from `huggingface/organization/`.
- **Data handled:** none. Static text.
- **Network and egress:** the page has no script. Its links are for a visitor to follow. The
  preflight checks that external links use HTTPS and do not point at a local or private address.
- **Retention:** none on the YazSes side. Hugging Face's own practice: NOT VERIFIED.
- **Secrets:** none found by the preflight secret scan (values are never printed by that scan).
- **Licence:** `apache-2.0` in the front matter, matching the README's licence statement.
- **Attribution:** the card names SYSTRAN for the faster-whisper models and links the source.
- **Ownership:** #715 decided on the personal account `mskazemi`, and says not to create a YazSes
  organization as a prerequisite or silently. This card already exists under `yazses`; what happens
  to it is open.
- **Owner:** OPEN.

### 1.2 Showcase Space `mskazemi/yazses-showcase` (manifest `showcase`)

- **Files (preflight plan):** `README.md` (775 B), `index.html` (12206 B), `styles.css` (7430 B),
  `assets/logo.svg` (1095 B), `assets/settings-window.png` (109023 B).
- **Data handled:** none. The page processes no audio and has no form.
- **Network and egress:** no resource is loaded from another server when the page opens. The page
  has no script, iframe or image or stylesheet from elsewhere: its stylesheet, icon, logo and
  screenshot are files in the Space (`<link>` and `<img>` tags in `index.html`). The preflight's
  remote-load scan passed. `HF_PRIVACY_PREPUBLISH.md` records the showcase's static check in the
  "A3 (showcase)" line of its 2026-11-06 re-check table.
  The page has outbound links that transmit nothing until a visitor follows them.
- **Images:** `settings-window.png` is a screenshot of the desktop app's Features window. Looked at
  on 2026-12-03: it shows the app's interface, with no personal data or file paths visible. Its
  file metadata (for example text chunks) was NOT CHECKED.
- **Logo:** `assets/logo.svg` is byte-identical to `contrib/icons/yazses.svg` (compared 2026-12-03).
- **Retention:** none on the YazSes side. Hub behaviour: NOT VERIFIED.
- **Secrets:** none found by the preflight.
- **Licence:** `apache-2.0` in the front matter.
- **Attribution:** links the source and the demo. The screenshot is of YazSes.
- **Owner:** OPEN.

### 1.3 Benchmark dataset `mskazemi/yazses-benchmark-results` (manifest `benchmarks`)

- **Files (preflight plan, 17 files):** `README.md` (18460 B); 14 CSV files in `data/`;
  `data/export-metadata.json` (79300 B); `data/SHA256SUMS` (1321 B).
- **Data handled, per the card:** measured results (error rates, real-time factors, latency,
  memory, diarisation error, command accuracy). The card says it holds no audio, no transcripts and
  no corpus text. Each row also carries a `machine` description (CPU model, logical CPUs, RAM, OS),
  a source file name and its SHA-256.
- **Items for the owner to review:**
  1. `data/export-metadata.json` has an `excluded` list of archive paths with the reason each was
     left out. The paths show the layout of the private archive. Read in part only (the first
     entries); NOT REVIEWED line by line. Owner decision whether that is acceptable to publish.
  2. The `machine` fields describe the hosts the measurements ran on, with CPU model, logical CPUs,
     RAM and OS. The card's section 6 names three: an Intel Core i7-1370P laptop and two virtual
     machines (Intel Xeon Platinum 8573C and AMD EPYC). A search on 2026-12-03 found no hostname
     field in the data. Owner decision whether these descriptions are acceptable to publish.
  3. The `argv` column replaces home directories with `$HOME` (per the card). The preflight's
     home-path scan passed.
- **Network and egress:** none from the content.
- **Retention:** none on the YazSes side. Hub behaviour: NOT VERIFIED.
- **Secrets:** the preflight's secret scan passed (tokens, keys, credentials in URLs, home paths).
- **Export check:** the manifest declares no `export_check` for this destination, so the preflight
  runs no check that the tables match the archive. The exporter named in #722 is not in `scripts/`.
  Whether the committed tables match the archive today is NOT VERIFIED.
- **Licence:** `cc-by-4.0` in the card front matter. Owner confirmation OPEN.
- **Third-party corpora:** the card names LibriSpeech, Google FLEURS, Mozilla Common Voice and the AMI
  Meeting Corpus as sources. `huggingface/benchmarks/README.md` section 12 records their licences as
  stated there: LibriSpeech CC BY 4.0, Google FLEURS CC BY 4.0, Common Voice `fa` CC0 1.0, AMI CC BY.
  Those are the card's statements, not checked against the upstream sources. The card asks readers
  to cite them.
- **Attribution:** the card gives a BibTeX entry for the paper and cites the software's concept DOI.
- **Manifest evidence:** "14 configs, 18 files" on 2026-10-28. The repository upload set is 17 files.
  The eighteenth is not identified (NOT VERIFIED).
- **Owner:** OPEN.

### 1.4 Hosted demo Space `mskazemi/yazses-offline-transcription-demo` (manifest `demo-space`)

The hosted-audio policy for this Space is in section 2.2. This section reviews the code.

- **Updated 2026-12-07:** the files, data-handled, dependencies, limits and hardware-note bullets
  describe the code on the branch that restricts which containers are opened (#718). The live Space
  has not been compared with it: NOT VERIFIED.
- **Files (sizes measured 2026-12-07):** `README.md` (4587 B), `app.py` (7648 B),
  `requirements.txt` (807 B), `validation.py` (20158 B), all in `huggingface/space-demo/`.
- **Data handled:** the visitor's recording or upload (audio). The transcript goes back to the
  visitor. The code writes no audio or transcript to disk, a database or a log. It does read the
  uploaded file: `validation.py` checks that it exists, its extension and size, reads its leading
  bytes (past any ID3 tag) to identify the container, reads its header for a declared length
  (`wave`, or PyAV), and decodes it with PyAV up to the 60 s limit to measure it, counting samples
  and keeping no audio; it then decodes the whole file again into memory (`decode_upload`), and
  `app.py`, which also calls `os.path.getsize` on it, gives those samples to `model.transcribe`.
  faster-whisper is not given the path.
- **Network and egress from the code:**
  1. On the first request that passes the upload and length checks, the Space loads the `base.en` model through
     faster-whisper (`WhisperModel(MODEL_NAME, ...)` in `app.py`). The repository maps `base.en` to
     `Systran/faster-whisper-base.en` in `src/yazses/stt/download.py` (line 49). If the model is not
     already cached on the server, the library fetches it from the Hub at run time. That download is
     done by the library, not by code in this repository, and was not observed.
  2. `app.py` and `validation.py` contain no other network call (a search on 2026-12-03 found no
     `requests`, `urllib` or `socket` use in either file).
  3. Gradio's own network traffic is outside the repository: NOT VERIFIED.
  4. The page's links (GitHub, arXiv, the documentation site) are for a visitor to follow.
- **Logging and analytics:** `analytics_enabled=False` is set. `app.py` has no `print` call and no
  logger (both are checked by tests in `tests/test_hf_space_demo.py`). Gradio's own logs: NOT VERIFIED.
- **Retention of uploads:** Gradio keeps recordings and uploads in a temporary cache on the server.
  `app.py` passes `delete_cache=(600, 600)`. The README reads this as: check every 10 minutes, delete
  files older than 10 minutes. `docs/hugging-face.md` (lines 55-56) states the worst case: a recording
  can stay in that cache for up to about 20 minutes. Gradio's exact behaviour is NOT VERIFIED here.
  The README's wording depends on it.
- **Removal of the upload after decoding:** `validation.py` defines `safe_cleanup`, which deletes a
  file inside a temporary directory. It is tested, but **no code in `app.py` calls it.** A search over
  the repository on 2026-12-03 found calls to the function only in `tests/test_hf_space_demo.py`. The name
  itself also appears in `validation.py` (the definition). A dysfluency evaluation script uses different
  identifiers that share the text (`safe_cleanups`, `safe_cleanup_yield_nonfluent`) and does not call it.
  None of these is `app.py`. So removal relies on the Gradio cache sweep above.
- **Secrets:** `app.py` and `validation.py` read no environment variable and no token (a search on
  2026-12-03). The preflight secret scan passed. Whether the Space settings hold any secret: NOT
  VERIFIED.
- **Dependencies:** `requirements.txt` lists `faster-whisper>=1.2.1`, `av>=15,<19` and `gradio>=6.22.0`,
  with no URL, path or pip option. `app.py` imports `spaces`, which `requirements.txt` does not list,
  and the repository does not say where it comes from (NOT VERIFIED). `validation.py` also imports
  `numpy`, which is not listed and is expected to arrive with faster-whisper.
- **Limits (enforced in code, 2026-12-07):** 60 seconds, 25 MB, six extensions (WAV, FLAC, MP3, OGG,
  M4A, WebM). `transcribe` in `app.py` applies them in this order, all before the model is loaded or
  given any audio:
  1. `check_upload`: the file exists, has an accepted extension, is not empty and is at most 25 MB.
     Nothing is decoded.
     Then `check_container`: the file's own bytes must identify one of the single-file containers
     behind those six names, or it is refused without being opened as media. Every later open names
     that demuxer, so FFmpeg does not guess a format, and any attempt to open another file or an
     address is refused (`_open_upload`).
  2. Header gate (`wav_duration_seconds`, else `container_duration_seconds`, then
     `check_declared_duration`): a declared length over 60 s is refused, and so is a file with no
     declared length that is over 512 KiB (`MAX_UNKNOWN_DURATION_BYTES`). Nothing is decoded. A
     declared length is the file's own claim and does not admit a file by itself.
  3. Bounded decode (`check_decoded_duration`, `decoded_seconds_up_to_limit`), on every upload that
     passed step 2: PyAV decodes frame by frame, integer samples are counted, and decoding stops at
     the first frame that takes the total over 60 s. As `faster_whisper.audio.decode_audio` does, it
     ignores metadata that is not valid UTF-8, and an invalid-data error is not a failure: PyAV's
     frame iterator ends after raising it, so only the audio decoded before it is measured. It
     refuses a file that is over the limit, has no audio, cannot be read, changes sample rate part
     way, or cannot be measured because PyAV is missing.

  After `model.transcribe` returns, `info.duration` is checked against the limit once more. An
  accepted file is therefore decoded twice. Step 3 sets no time or memory limit of its own: its work
  is bounded by the audio limit and the 25 MB cap. It was tested with synthetic files only, and not
  on the Space. The queue holds at most 20 requests (`app.py`).
- **Hardware note (`app.py` lines 77-81):** the model runs on CPU int8, not CUDA. The Space runs on
  ZeroGPU, and the `@spaces.GPU(duration=60)` decorator exists because ZeroGPU refuses to start a
  Space without one.
- **Licence:** `apache-2.0` in the README front matter for the Space's code. faster-whisper (MIT) and
  PyAV (BSD-3-Clause) are recorded in `NOTICE`. Gradio and `spaces` are NOT RECORDED in the repository.
- **Model licence (affects the model the Space loads):** the Systran conversion card for `base.en`
  declares `mit`, while the upstream `openai/whisper-base.en` card declares `apache-2.0`
  (`design/hci-huggingface/model-provenance.md`). That mismatch is recorded there. Owner decision OPEN.
- **Attribution:** the README names faster-whisper (CTranslate2), links the source and the paper, and
  gives a BibTeX entry. It does not name SYSTRAN, and neither does `app.py`. Owner decision whether
  to add it.
- **Owner:** OPEN. See section 5 for the open questions.

### 1.5 Collection (manifest `collection`)

- **Items:** one paper (2607.28878), one demo Space, one showcase Space, one dataset, and three
  upstream Systran models (tiny.en, base.en, small.en).
- **Data handled:** none. Each item's note is at most 500 characters (checked by the preflight).
- **Network, retention, secrets:** none on the YazSes side.
- **Manifest flag:** `owner_approved: true`, set by the owner; it is not the #726 sign-off (section 0).
- **Owner:** OPEN. The owner decision on the canonical Collection is open (`HF_LAUNCH_STATUS_MATRIX.md`
  section 1).

### 1.6 The JFK sample (not a Hub artifact, reviewed here for #726)

- **Files:** `data/librispeech-sample/jfk.wav` (352078 B) and `data/librispeech-sample/jfk.txt`
  (105 B). Both are tracked in git (checked 2026-12-03).
- **Hub use:** none. `data/` is outside the upload root `huggingface/` (preflight), no manifest
  destination lists these files, and no file under `huggingface/` mentions "jfk" (a search on
  2026-12-03). The demo Space does not use the clip.
- **Origin recorded:** `scripts/download-sample.py` fetches `samples/jfk.wav` from the
  `ggerganov/whisper.cpp` repository on GitHub and writes the reference text. The script has no
  licence statement.
- **Rights recorded:** `design/research/2026-11-20-dictation-latency-decode.md` says the clip is
  "public domain, 11 s". `CHANGELOG.md` (the entry that names the JFK sample),
  `docs/releases/v2.43.2.md` (line 34, "a public-domain speech sample"),
  `src/yazses/audio/speech_presence.py` (lines 17 and 38) and `tests/test_speech_presence.py`
  (line 14) also call the sample public domain. These are repeated statements, not a licence. No
  licence file or upstream licence text for the clip was found in the repository. **NOT VERIFIED.**
  The claim has not been checked against the upstream source.
- **Decision:** nothing in this inventory uploads the clip. Any future upload needs a separate owner
  decision and a verified licence.

### 1.7 Personal profile `mskazemi` (issue #726 names it; not a manifest destination)

- **Source:** the draft `HF_PROFILE_TEXT.md` (#717). It is not in `huggingface/manifest.json`, so
  `scripts/hf_preflight.py` does not plan or upload it. The preflight does check its proposed text
  offline (#723; the rules and their limits are in `huggingface/README.md`). Nothing in this section
  was checked against the Hub profile page.
- **Data handled:** none. Static text: a short bio and an About text. It names no personal contact
  detail; the contact email in `CITATION.cff` is not copied.
- **Network and egress:** the About text contains the URLs of GitHub, the paper and the demo Space.
  A link transmits nothing until a visitor follows it. How the Hub renders them: NOT VERIFIED.
- **Demo disclosure:** the draft says the hosted demo processes audio on Hugging Face infrastructure
  and points to the desktop app for private use. Keep that sentence wherever the demo is linked.
- **Ownership:** the personal `mskazemi` account, as recorded in #715 on 2026-10-29 (issue #726 and
  #717 both cite this). The paste-ready text (sections 1 and 2 of the draft) does not name any
  organization.
- **Owner:** OPEN. The owner approves the wording (`HF_PROFILE_TEXT.md`, section 9). Profile field
  limits and the Hub's rendering: NOT VERIFIED.

## 2. Two policies, kept apart

### 2.1 Synthetic demo (static HCI lab, #693): not live

- **Source:** `examples/hci-hf-lab/`. Governed by `design/hci-huggingface/HF_PRIVACY_PREPUBLISH.md` (#701).
- **Scope:** synthetic fixtures only. No camera, microphone or other sensor. The page makes no
  network call (static checks in that document, rows A1 to A4). No real participant data.
- **Status: BLOCKED.** That document's release gate is BLOCKED until the owner reviews the static
  demo, the publication playbook and the model provenance, accepts each open row in writing, and
  decides ADR-030 alignment. None of those is recorded as done.
- This policy does **not** apply to the hosted audio preview in section 2.2. Issue #726 says the
  #701 policy must not be read as approving real audio.

### 2.2 Hosted audio preview (demo Space): real visitor audio

- **Scope:** a visitor's microphone recording or upload leaves the visitor's computer and is
  processed on Hugging Face infrastructure. The Space's own documentation says so, and the
  desktop app does not do this.
- **What the code does (fact):**
  - shows the hosted-processing notice above the recorder and uploader (`PRIVACY_NOTICE` in
    `app.py`, rendered before the audio input; test `test_privacy_notice_renders_above_the_audio_input`);
  - (2026-12-07, code on the #718 branch; live Space NOT VERIFIED) enforces the 25 MB and extension
    limits before decoding; refuses, without opening it as media, a file whose bytes are not an
    accepted single-file audio container; refuses from the header, without decoding, a declared length over 60 s or
    an undeclared length in a file over 512 KiB; then decodes every remaining upload up to the 60 s
    limit and refuses it, before the model, if it is longer or cannot be measured (section 1.4);
  - sets analytics off, and writes no audio or transcript itself;
  - sets a Gradio cache sweep with `delete_cache=(600, 600)`.
- **What the code does not do (fact):**
  - it has no consent step before recording or upload beyond the notice (no checkbox or
    acknowledgement in `app.py`);
  - it does not call `safe_cleanup` after a decode;
  - the text in `app.py` states no retention period; the README describes the cache sweep.
- **Open owner decisions (questions, not requirements this inventory asserts):**
  1. Whether a consent or acknowledgement step is required before recording or upload. OWNER DECISION OPEN.
  2. Whether `safe_cleanup` should run after each decode, or whether the Gradio cache setting is
     enough. OWNER DECISION OPEN. The README's retention wording depends on the answer.
  3. What Hugging Face itself logs and keeps for Space traffic. NOT VERIFIED. The README already says it
     makes no promise about this. Whether the page should say more is an owner decision.
  4. Whether the wording of the notice matches the owner's intent, including the text "This is a hosted
     demonstration. Audio submitted here is processed on Hugging Face infrastructure." OWNER DECISION OPEN.
- **Cost limits:** #718 says never to buy hardware for this Space, and #715 says no billing or paid
  compute without owner approval. The free-resources rule in `design/hci-huggingface/HF_PUBLICATION.md`
  section 2 is limited to "any HCI artifact", and that playbook says it does not describe the existing
  product pages (section 7).
- **Status: BLOCKED** until the owner answers items 1 to 4 and signs off.

## 3. Licences and attribution, summary

| Item | Licence as stated in the repository | Gap or conflict |
|---|---|---|
| Organization card, showcase, demo code | `apache-2.0` (front matter; README states Apache-2.0) | The `LICENSE` file is present. Its text was not compared. |
| Benchmark dataset | `cc-by-4.0` (card front matter) | Owner confirmation OPEN. The corpus licences the card states are in the corpora row below. |
| Systran `base.en`, `tiny.en`, `small.en` conversions | `mit` on the Systran cards | Upstream `openai/whisper-*.en` cards say `apache-2.0`. Recorded in `model-provenance.md`. Owner decision OPEN. No model is re-uploaded. |
| faster-whisper, PyAV | faster-whisper MIT, PyAV BSD-3-Clause, both in `NOTICE` | Recorded; upstream licence text not compared |
| Gradio, `spaces` | NOT RECORDED in the repository | NOT VERIFIED |
| Benchmark corpora (LibriSpeech, FLEURS, Common Voice `fa`, AMI) | LibriSpeech CC BY 4.0, FLEURS CC BY 4.0, Common Voice `fa` CC0 1.0, AMI CC BY (`huggingface/benchmarks/README.md` section 12) | Card's statement; not checked upstream |
| JFK sample | "public domain" (stated in the files listed in section 1.6) | NOT VERIFIED. Not uploaded. |

## 4. Rollback and credential revocation

- **Rollback:** as in `HF_LAUNCH_STATUS_MATRIX.md` section 6. That section is drafted from
  `HF_PUBLICATION.md` section 6 and is not reviewed.
- **Credentials:** the publish workflow uses GitHub OIDC and Hugging Face Trusted Publishers, with no
  stored token (`huggingface/README.md`; the workflow's header). The preflight's secret scan covers the
  files in the upload set and the proposed profile text (section 1.7), not the whole repository.
- **Revocation:** drafted in section 4.1 on 2026-12-04. It needs owner approval and a live check.

### 4.1 Revocation and rollback procedure (DRAFT, not approved, not tried on the Hub)

**Status: DRAFT. OWNER APPROVAL OPEN. LIVE CHECK OPEN.** Drafted 2026-12-04 from repository files
at `d7e59bef` and revised the same day, with read-only GitHub API reads of the environment (table
below). Nothing was revoked, removed or changed on the Hub or on GitHub, and no Hub page was read.
Every Hub-side step is **NOT VERIFIED**.

**Credentials the repository records**

| Credential or trust | What the repository says | Source |
|---|---|---|
| Publish workflow token | No stored Hub token. Only the `publish` job has `id-token: write`. `hf auth token` exchanges the GitHub OIDC identity for a token that the workflow header describes as valid for one hour and scoped to one Hub repository, one upload step per destination. The command's standard output is discarded | `.github/workflows/huggingface-publish.yml` (header and `publish` job); `tests/test_hf_publish_workflow.py` (`test_no_secret_or_static_token_is_used`, `test_the_exchanged_token_is_never_printed`) |
| Trusted Publisher on each Hub repository | Added on the repository's Settings, Trusted Publishers, with the claims repository `MSKazemi/yazses`, ref `refs/heads/main` and a `workflow_ref` starting `MSKazemi/yazses/.github/workflows/huggingface-publish.yml@`. Recorded as set (undated) on `mskazemi/yazses-showcase` and `mskazemi/yazses-benchmark-results`; not recorded for `yazses/README` or the demo Space | Workflow header; `huggingface/README.md` step 2; `manifest.json` `oidc_publisher` |
| GitHub environment `huggingface-publish` | A read-only GitHub API check on 2026-12-03 showed a required reviewer and a `main`-only deployment policy. A read on 2026-12-04 showed one listed reviewer, `can_admins_bypass: true` and `prevent_self_review: false`: administrators can bypass the required reviewer, and the setting that prevents a reviewer from approving their own run is off. **The approval is therefore not absolute.** The branch policies read the same day listed one branch, `main`. Neither a bypass nor a self-approval was tried | `HF_LAUNCH_STATUS_MATRIX.md` section 4, row #724 (2026-12-03); `gh api repos/MSKazemi/yazses/environments/huggingface-publish` and the same path with `/deployment-branch-policies` (both read only, 2026-12-04) |
| Local credential for the Collection | `scripts/hf_collection.py --apply` uses a credential `huggingface_hub` can find: `HF_TOKEN` or `hf auth login`. This path is separate from the publish workflow. Whether such a credential exists, where, and with what scope: NOT VERIFIED | `scripts/hf_collection.py` (docstring) |
| Secrets in a Space's own settings | NOT VERIFIED | Section 1.4 records this for the demo Space; there is no record for the other Spaces |

**Steps (proposed order; the owner decides)**

1. **If `main`, the workflow file or the GitHub side is in doubt, remove the publishing trust before
   anything else.** The manifest flags of step 4 cannot be trusted then: they live in the
   repository, whoever can change `main` can set them back, and the preflight that reads them runs
   only because the workflow file calls it. The owner removes the GitHub Actions publisher from each
   affected Hub repository, or from all of them if the scope is unknown. The repository records where
   a publisher is added (step 2 of `huggingface/README.md`), not how one is removed: NOT VERIFIED.
   Whether removal ends a token that was already exchanged is also NOT VERIFIED; do not assume it
   does before the stated one hour has passed. Disabling the publish workflow in GitHub Actions is a
   further stop: NOT VERIFIED, because no repository file records how to do it or what it does to a
   waiting run, a run in flight or a re-run. It is a GitHub-side control, so it does not replace
   removing the publisher.
2. **Revoke an exposed token.** If a token that a person holds may have leaked (`HF_TOKEN`, or one
   saved by `hf auth login`), the account owner revokes it on the Hub before any cleanup. When step
   1 does not apply, this comes first; when both apply, do both before any repository work.
   `campaign/incident-response.md` gives the reason for a leaked credential: removing it from git
   does not un-leak it, and forks and caches persist. The repository records neither the address nor
   the steps of the Hub's token settings: NOT VERIFIED. Never quote the value in an issue, a pull
   request, a chat or a log.
3. **Hold publishing.** Start no new run of the publish workflow and do not approve one that waits
   on the `huggingface-publish` environment; reject it. **Do not use "Re-run jobs" on any earlier
   run of the publish workflow.** A re-run uses that run's original commit, where the approval flags
   may still be `true` (GitHub behaviour, NOT VERIFIED here; no repository record states it). Do not
   count on the environment approval alone: administrators can bypass it (table above). The
   workflow's concurrency setting (`cancel-in-progress: false`) does not cancel a run in flight, so
   cancelling one that is already uploading is a separate manual owner action, and the state it
   leaves on the Hub is NOT VERIFIED.
4. **Stop in the repository.** In a reviewed commit on `main`, set `owner_approved` to `false` for
   each affected destination in `huggingface/manifest.json`, and `collection.owner_approved` to
   `false` if the Collection or the local credential is involved. If the scope is unknown, set all
   of them. `scripts/hf_preflight.py --require-approved` then refuses the destination, and
   `scripts/hf_collection.py --apply` refuses the Collection. **These flags revoke nothing.** They
   act only on a checkout that contains the commit, and they do not stop the holder of a token from
   calling the Hub directly. Do not rely on them for a run that was started before the commit, or for
   a re-run of an earlier run (step 3).
5. **Check what changed.** Compare the files of each affected destination with the last reviewed
   commit. The workflow header says its pushes show on the Hub as an `[OIDC]` system user, and each
   upload step writes the commit message `Publish <destination> from MSKazemi/yazses@<short commit>`.
   How the Hub shows this: NOT VERIFIED. Whoever uploads can choose a message, so a matching message
   alone proves nothing. After a leaked token, files are not the only thing to check: see the list
   below the steps.
6. **Contain the content.** Follow `HF_LAUNCH_STATUS_MATRIX.md` section 6: set the artifact private
   first, or delete it if it should not exist, and treat anything already published as possibly
   copied. The publish workflow never deletes remote files, so uploading again does not remove a
   file that someone else added. Such a file has to be removed separately.
7. **Restore only on the owner's decision.** Create a new local credential only if
   `hf_collection.py --apply` is still needed; add the Trusted Publisher back with the claims above;
   set the flags back in a reviewed commit; run the workflow with `dry_run` at its default (`true`)
   before any real publish. **A dry run tests neither the restored publisher nor the flags.** It runs
   only the `validate` job, which has no `id-token` permission and exchanges no OIDC token; the
   `publish` job is skipped; and the preflight is called without `--require-approved`
   (`.github/workflows/huggingface-publish.yml`). Check a destination's flag offline with
   `scripts/hf_preflight.py --select <destination> --require-approved` on the restoring commit. That
   does not enforce `collection.owner_approved`, so read that flag in the manifest. In this workflow
   only a real publish exchanges a token with the restored publisher.
8. **Record it** in an issue: the date, what was exposed (never the value), what was revoked or
   removed, and what was compared.

**Checked locally on 2026-12-04** (base `d7e59bef`, offline; the manifest edit was reverted and not
committed): with all five `owner_approved` flags set to `false`,
`scripts/hf_preflight.py --select demo-space --require-approved` exited 1 ("owner_approved=false;
refusing"), `--select all-approved --require-approved` exited 1 ("no destination is both
owner_approved and live"), and `tests/test_hf_collection.py`, `tests/test_hf_preflight.py`,
`tests/test_hf_publish_workflow.py` and `tests/test_hf_space_demo.py` passed (552 tests).
`hf_collection.py --apply` was not run; its refusal is covered by
`test_apply_with_an_unapproved_collection_is_refused`.

**Live check still needed before this draft is relied on** (owner only, none done): the steps and
address for revoking a token; how to remove a Trusted Publisher; whether removal or revocation ends
an exchanged token early; how pushes and their author appear in a Hub repository's history; which
stored credentials exist; whether any Space holds a secret in its settings; which commit a re-run of
the publish workflow uses; and how to disable that workflow and what disabling stops.

**After a leaked token, also check on the Hub** (owner only, none done; how far a given token
reaches, and where the Hub shows each item, are NOT VERIFIED):

- **Collection contents.** Look for items, notes or description text that should not be there.
  `scripts/hf_collection.py` never removes an item: it reports an item the manifest does not mention
  and leaves it. Its default dry run reads the public Hub anonymously.
- **Visibility** of each repository and Collection.
- **Space secrets:** what each Space's settings hold, including anything added or changed.
- **Trusted Publisher list** of each repository, including unexpected additions.
- **Collaborators:** who can write to each repository and to the `yazses` organization.
- **New repositories** that should not exist, wherever the token could create them.

**Not addressed by this draft:** a compromise of a whole Hugging Face or GitHub account, as opposed
to one token. OPEN.

## 5. Open items and blockers

1. The #726 sign-off for each of the four live destinations, the Collection and the personal profile
   text. OPEN. The manifest's `owner_approved: true` flags predate it (section 0).
2. Ownership is decided (#715: personal account). Open: what happens to the existing `yazses` card and Collection.
3. Benchmark `excluded` path list in `export-metadata.json` (read in part only) and the `machine`
   descriptions (section 1.3). Owner review OPEN.
4. Benchmark export check: no `export_check` in the manifest, exporter not in `scripts/`. NOT VERIFIED.
5. Benchmark file count: manifest evidence says 18 files; the upload set has 17. NOT VERIFIED.
6. Demo: the live Space's code has not been compared with the repository. NOT VERIFIED.
7. Demo: `safe_cleanup` is not called by `app.py`. OPEN.
8. Demo: `import spaces` is not in `requirements.txt`. NOT VERIFIED.
9. Demo: consent step and notice wording (section 2.2). OWNER DECISION OPEN.
10. Model licence mismatch for the Systran conversions. OWNER DECISION OPEN.
11. JFK clip rights. NOT VERIFIED. No upload planned.
12. Hub-side logging and retention for Space and dataset traffic. NOT VERIFIED.
13. Screenshot metadata (`settings-window.png`). NOT CHECKED.
14. No browser network test of the live pages (row A11 in `HF_PRIVACY_PREPUBLISH.md`). OPEN.
15. Demo: on 2026-12-03, undeclared-length files up to 512 KiB reached the model's decoder before the
    60 s limit was applied; the owner decision was "accept, or tighten the pre-decode check". As of
    2026-12-04 the #718 branch proposes to answer it by tightening: every upload, including one that
    declares a short length, is measured by a bounded decode before the model (section 1.4). Owner
    decision OPEN until the owner merges it. Live Space: NOT VERIFIED.
16. Demo: a recording can stay in the Gradio cache for up to about 20 minutes (section 1.4). OWNER
    DECISION OPEN, together with item 2 of section 2.2.
17. Personal profile `mskazemi` (section 1.7): wording approval OPEN; not in the manifest, so the
    preflight does not upload it. Its check of the proposed text (#723) is not an approval.
18. Demo: the Space README does not name SYSTRAN (section 1.4). Owner decision OPEN.
19. Revocation and rollback procedure: drafted (section 4.1). Owner approval OPEN. The Hub-side steps
    are NOT VERIFIED and need a live check. A compromise of a whole account is not addressed.
20. GitHub environment `huggingface-publish`: administrators can bypass the required reviewer and
    `prevent_self_review` is off (read 2026-12-04, section 4.1). Owner decision OPEN: accept, or
    change the setting.

## 6. Checks behind this inventory (2026-12-03, offline)

- `scripts/hf_preflight.py --print-plan`: OK, 4 destinations, 0 warnings. The plan lists the upload-set
  files used in section 1.
- `--require-approved` (`scripts/hf_preflight.py`, `select_destinations`) only checks `owner_approved` and
  `status`. Those flags are `true` and `live` for the organization card, showcase, benchmark dataset and
  demo Space, and `owner_approved` is `true` for the Collection, so that option does not enforce the
  OPEN/BLOCKED state of this document.
- Read on 2026-12-03: `huggingface/manifest.json`; `huggingface/space-demo/app.py` and `validation.py`;
  `NOTICE` (faster-whisper, PyAV); `huggingface/benchmarks/README.md` sections 6 and 12; `CHANGELOG.md`,
  `docs/releases/v2.43.2.md`, `src/yazses/audio/speech_presence.py` and `tests/test_speech_presence.py`
  (JFK wording); `docs/hugging-face.md` lines 55-56; `huggingface/showcase/index.html` and `styles.css`
  (resource tags); the draft `HF_PROFILE_TEXT.md`.
- Searches over the repository: callers of `safe_cleanup` (`app.py` has none); environment, token and
  network use in `app.py` and `validation.py` (none); email addresses under `huggingface/` (none);
  hostname fields in the benchmark data (none); "jfk" under `huggingface/` (none).
- `git ls-files data/librispeech-sample`: the two JFK files are tracked.
- Byte comparison of `huggingface/showcase/assets/logo.svg` with `contrib/icons/yazses.svg`: identical.

## 7. Not done

- No Hub request, no Space run, no browser network test, and no reading of Hub or Gradio documentation.
- No approval is recorded here, and no manifest flag is changed.
