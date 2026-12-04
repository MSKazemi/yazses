# Hugging Face launch status matrix

Status: drafted 2026-12-03 for owner review. Documentation only.
Covers: issue #727 (HF-011), the "maintain a final status matrix" item of #715, and child
tasks #717 to #726. The parent is #715 (YazSes on the personal `mskazemi` Hugging Face account).

**No live check was done on 2026-12-03.** Every statement that something exists, or is live,
is the repository's own record with the date that record gives. Nothing here changes the Hub,
creates an account, organization, Space, Collection or repository, uploads a file, or approves
a publication. Hub facts can change; re-check a page before relying on it.

Updated 2026-12-04: added the personal Collection row in section 3 from records already in the
repository; edited the #717 and #721 rows in section 4 to refer to that Collection; added a pointer
to the revocation draft in section 6 and narrowed the repository-side stop there. No live check of
the Hub was made then either.

## 1. Ownership: decided, existing organization assets open

Ownership is decided (#715). **OWNER DECISION OPEN:** what happens to the existing `yazses` card and Collection.

- Issue #715 (decision recorded 2026-10-29): keep YazSes assets under the personal account
  `mskazemi`; do not create a YazSes organization as a prerequisite, or silently. A later explicit
  decision may allow one.
- `huggingface/manifest.json` marks the organization card Space `yazses/README` as `live`
  with `owner_approved: true`, and sets `collection.owner` to `yazses` with
  `owner_approved: true`. The owner set these flags in commit `3d3042e8`.
- `README.md` (line 125) says the project's Hugging Face organization is
  `huggingface.co/yazses`. `docs/hugging-face.md` says the same.
- `huggingface/README.md` (step 1 under "To bring a destination live") says the `yazses`
  organisation already exists.
- `design/hci-huggingface/HF_PUBLICATION.md` section 2 records that on 2026-11-05 the Hub's
  public API listed both the `yazses` Collection and a separate personal Collection, and that
  which one is canonical is an owner decision.

Until the owner decides what happens to them, every item owned by the `yazses` organization is
OWNER APPROVAL.

## 2. Status legend

| Status | Meaning in this matrix |
|---|---|
| COMPLETE VERIFIED | The repository records a dated check that the resource exists or behaves as stated. The date is given. It was not re-checked on 2026-12-03. |
| LOCAL READY | The file, code, card or test is in the repository and can be checked offline. Nothing about it is live. |
| OWNER APPROVAL | An owner decision or sign-off is needed and is not recorded, or the repository records a conflicting decision. |
| SERVICE BLOCKED | A Hub or GitHub setting is needed that the repository cannot make and that is not recorded as done. |
| DEFERRED | Not done in this work. No decision is implied. |

Rule used: nothing is COMPLETE VERIFIED unless the repository records a verification. An old
record is not a check made today.

## 3. Per-artifact status

| Artifact | Repository source | Manifest state | Repository record (date) | Status | Gap |
|---|---|---|---|---|---|
| Organization card, Space `yazses/README` | `huggingface/organization/README.md` (the only uploaded file) | `org-card`: live, `owner_approved: true`, `card_only` | No evidence field. `HF_PUBLICATION.md` section 2 lists it as live, checked 2026-11-05 | OWNER APPROVAL (OWNER DECISION OPEN) | Conflicts with #715 (section 1). Not re-checked today. |
| Showcase Space `mskazemi/yazses-showcase` | `huggingface/showcase/` (README.md, index.html, styles.css, assets/logo.svg, assets/settings-window.png) | `showcase`: live, `owner_approved: true` | Manifest evidence: "RUNNING, static, public on 2026-10-29 (renamed from showcase)". On 2026-12-03, `assets/logo.svg` was compared byte for byte with `contrib/icons/yazses.svg` and matched | COMPLETE VERIFIED (existence, 2026-10-29) | Keyboard, mobile, alt-text and motion checks from #719 are not recorded. |
| Demo Space `mskazemi/yazses-offline-transcription-demo` | `huggingface/space-demo/` (README.md, app.py, requirements.txt, validation.py) | `demo-space`: live, `owner_approved: true` | Manifest evidence: HTTP 200 on 2026-10-27 | COMPLETE VERIFIED (existence, 2026-10-27) | The live code has not been compared with the repository. It processes visitors' audio on Hugging Face infrastructure. See `HF_PREPUBLISH_INVENTORY.md`. |
| Benchmark dataset `mskazemi/yazses-benchmark-results` | `huggingface/benchmarks/` (README.md, 14 CSV files, export-metadata.json, SHA256SUMS) | `benchmarks`: live, `owner_approved: true` | Manifest evidence: public, 14 configs, 18 files on 2026-10-28 | OWNER APPROVAL (the privacy and licence sign-off of #726 is not recorded) | The manifest says 18 files. The upload set in the repository is 17 files. The extra file is not identified in the repository. The exporter named in #722 is not in `scripts/` (section 4). |
| Paper arXiv:2607.28878 on Hugging Face Papers | None (external) | Collection item, live | arXiv abstract page HTTP 200 on 2026-10-27. Hub papers API HTTP 200 on 2026-10-28 | COMPLETE VERIFIED (indexed, 2026-10-28). Author claim: NOT VERIFIED | See the companion file `HF_PAPER_CLAIM_STATE.md`. |
| Upstream models `Systran/faster-whisper-tiny.en`, `base.en`, `small.en` | None (upstream, not uploaded by YazSes) | Collection items, live | Hub API HTTP 200 on 2026-10-27 | COMPLETE VERIFIED (existence, 2026-10-27) | These are upstream repositories. Their licence declarations differ from the upstream cards; see `HF_PREPUBLISH_INVENTORY.md`. |
| Research Collection (`yazses` owner) | `manifest.json` `collection` block | Owner `yazses`, `owner_approved: true` | Both the `yazses` Collection and a personal one appeared in the public API on 2026-11-05 (`HF_PUBLICATION.md` section 2). No record of a personal YazSes Collection | OWNER APPROVAL (OWNER DECISION OPEN) | The personal Collection of #721 is not recorded as created. |
| Personal Collection "Agentic AI, HPC & Speech" (`mskazemi`; broader, not specific to YazSes) | None (external) | Not in the manifest | Seen in the Hub's public API under `mskazemi` on 2026-11-05 (`HF_PUBLICATION.md` section 2; `HF_PROFILE_TEXT.md` section 6). Its URL and items are not recorded | COMPLETE VERIFIED (existence, 2026-11-05). Any YazSes use: OWNER APPROVAL (OWNER DECISION OPEN) | Not the personal YazSes Collection of #721. Which Collection is canonical is an owner decision, and `HF_PUBLICATION.md` section 2 says no HCI Space or dataset may be added to either until then. Not re-checked since 2026-11-05. |
| Static HCI lab Space (synthetic, #693) | `examples/hci-hf-lab/` | Not in the manifest | PR #703 merged 2026-10-30. The publication gate is BLOCKED (`HF_PRIVACY_PREPUBLISH.md`) | OWNER APPROVAL (publication BLOCKED) | Belongs to the separate HCI epic #692, not to #717 to #726. Listed so that no one reads it as launched. |

## 4. Child tasks #717 to #727

| Issue | Task | Repository state | Status | Evidence or blocker |
|---|---|---|---|---|
| #717 | HF-001 Personal account, profile and ownership audit | Profile draft is the companion file `HF_PROFILE_TEXT.md` | OWNER APPROVAL | The ownership audit depends on section 1. No edit of the personal profile is recorded. The personal Collection in section 3 is also listed in `HF_PROFILE_TEXT.md` section 6, without a URL. |
| #718 | HF-002 Existing hosted demo audit | `huggingface/space-demo/app.py` shows the hosted-processing notice above the recorder and uploader. `validation.py` enforces the 60 s and 25 MB limits and the extension list. `tests/test_hf_space_demo.py` has tests for valid, wrong-type, empty and oversize files. Its cleanup tests (about lines 204 to 255) exercise `safe_cleanup`, which `app.py` never calls. Its silence test (about lines 340 to 346) calls `WhisperModel` directly and skips if `base.en` is not in the local cache | LOCAL READY (live smoke test DEFERRED) | The live Space's logs, runtime, hardware and permissions were not inspected. Tests in the same file check that calls share no output or state (#971); they run offline, not against the live Space. `test_module_level_state_is_only_the_lazy_model_and_constants` is a static check of the module-level assignments in `app.py`. |
| #719 | HF-003 Static showcase | Page, styles and logo are in `huggingface/showcase/`. `styles.css` has a reduced-motion query | COMPLETE VERIFIED for existence (2026-10-29), LOCAL READY for content | Keyboard use, mobile layout and alt text are not recorded as checked. |
| #720 | HF-004 Paper indexing and author claim | Record in the companion file `HF_PAPER_CLAIM_STATE.md` | LOCAL READY (record). Author claim: OWNER APPROVAL | The claim itself is an owner action. Nothing was claimed. |
| #721 | HF-005 Personal research Collection | `scripts/hf_collection.py` has an offline plan mode. Its apply mode refuses unless `collection.owner_approved` is true and the user is logged in (`huggingface/README.md`) | OWNER APPROVAL | The owner decision on the canonical Collection is open (section 1). No personal YazSes Collection is recorded (the broader personal one is in section 3). The repository gate does not stop a logged-in apply against the disputed `yazses` Collection: `huggingface/manifest.json` records `collection.owner_approved: true` with owner `yazses`, so `scripts/hf_collection.py --apply` passes its check (lines 408 to 413). What remains is the local credential check (lines 414 to 418) and two Hub-side checks: that the `yazses` namespace exists (line 424) and that the credential is a member of it (line 430). |
| #722 | HF-006 Benchmark dataset and card | Dataset files, card and metadata are in `huggingface/benchmarks/` | LOCAL READY (files). The exporter is a gap | No exporter with a name matching #722 exists in `scripts/`. The manifest's `benchmarks` entry declares no `export_check`, so the preflight does not run any exporter `--check`. `CHANGELOG.md` (2.47.0, dated 2026-10-31) records that the generator moved to the private research repository and that the manifest no longer runs an export check. `huggingface/benchmarks/data/export-metadata.json` (line 817) names the generator `export_hf_benchmarks.py (private research repository)`, and `huggingface/benchmarks/README.md` says in section 5 (line 143) and section 9 (lines 241 to 243) that it is kept in the author's private research repository. The exporter itself was not checked from this clone. |
| #723 | HF-007 Publish manifest and offline preflight | `scripts/hf_preflight.py`, `huggingface/manifest.json`, `tests/test_hf_preflight.py` | LOCAL READY | The preflight result is in section 7. |
| #724 | HF-008 Owner-gated publishing workflow | `.github/workflows/huggingface-publish.yml`: `workflow_dispatch` only, `dry_run` defaults to true, the publish job runs only when `dry_run` is false, the ref is `main` and the repository is `MSKazemi/yazses`. Environment `huggingface-publish`. Publish job permissions are `contents: read` and `id-token: write` | LOCAL READY (offline tests in `tests/test_hf_publish_workflow.py`). Remote run SERVICE BLOCKED | The Trusted Publisher is an owner step. A read-only GitHub API check on 2026-12-03 showed that environment `huggingface-publish` already has a required reviewer and a `main`-only deployment policy. The workflow header (lines 41 to 46) records the Trusted Publisher claims as set on `mskazemi/yazses-showcase` and `mskazemi/yazses-benchmark-results`, without a date; they were not checked. No repository file records them as set on `yazses/README` or `mskazemi/yazses-offline-transcription-demo`, and no repository file records the required reviewer. So the missing record is the publisher and the reviewer for those two destinations, and the reviewer alone for the showcase and the dataset. |
| #725 | HF-009 README and website links | The demo is linked from `README.md` (lines 18 and 122) and `docs/try-without-installing.md` (line 124). The three Systran models are linked from `docs/models.md` (lines 140 to 142). No README link to the showcase, dataset or Collection exists. `docs/hugging-face.md` lines 73 to 81 already link the organization (`huggingface.co/yazses`), the showcase, the benchmark dataset, the Collection and the paper page | LOCAL READY for the demo, model, paper, showcase and dataset links (the links are in the repository; the dataset itself is OWNER APPROVAL in section 3). OWNER APPROVAL for the organization and Collection links in `docs/hugging-face.md` (lines 73 and 80) and for `README.md` line 125. All three depend on what happens to the existing `yazses` assets (section 1) | Add the other links only after each resource exists and the owner approves. |
| #726 | HF-010 Privacy, licence and publication approval | Inventory in the companion file `HF_PREPUBLISH_INVENTORY.md` | OWNER APPROVAL. BLOCKED until the owner signs off | No sign-off is recorded. The inventory is not an approval. |
| #727 | HF-011 End-to-end launch verification | This matrix | DEFERRED | No live check was made on 2026-12-03. The objective of #727 asks to verify the live Space UI and functions "when authorized"; no such authorisation is recorded for this matrix. |

GitHub native sub-issue links for #717 to #726 were not checked (NOT VERIFIED).

## 5. Owner actions

Only URLs that the repository records are listed. None was fetched or checked on 2026-12-03.
Where the repository does not state a required permission, the row says NOT SPECIFIED IN REPO.

| # | Action | URL recorded in repo | Source | Permission the repository states |
|---|---|---|---|---|
| 1 | Decide what happens to the existing `yazses` card and Collection (section 1) | https://huggingface.co/yazses | `README.md` line 125; `docs/hugging-face.md` | Owner decision. No action until it is recorded. |
| 2 | Confirm or retire the organization card Space | https://huggingface.co/spaces/yazses/README | `manifest.json` `org-card` | NOT SPECIFIED IN REPO (organization role) |
| 3 | Check the showcase Space (existence, card, files) | https://huggingface.co/spaces/mskazemi/yazses-showcase | `manifest.json` `showcase` | The write role on the personal account: NOT SPECIFIED IN REPO. Two-factor authentication: see the note under this table |
| 4 | Check the hosted demo (live code, logs, hardware, permissions) | https://huggingface.co/spaces/mskazemi/yazses-offline-transcription-demo | `manifest.json` `demo-space`; `docs/hugging-face.md` | NOT SPECIFIED IN REPO for the access role. Do not buy hardware (#718); no billing or paid compute without owner approval (#715) |
| 5 | Check the benchmark dataset and its card | https://huggingface.co/datasets/mskazemi/yazses-benchmark-results | `manifest.json` `benchmarks` | NOT SPECIFIED IN REPO for the access role |
| 6 | Check the paper page and the author claim | https://huggingface.co/papers/2607.28878 | `manifest.json` collection item | NOT SPECIFIED IN REPO for the access role. The steps are in `HF_PAPER_CLAIM_STATE.md` section 4, where claiming is an owner-only account action |
| 7 | Decide the canonical Collection | https://huggingface.co/collections/yazses/yazses-offline-speech-recognition-research | `docs/hugging-face.md` | Owner decision (section 1) |
| 8 | Confirm the Trusted Publisher on `mskazemi/yazses-showcase` and `mskazemi/yazses-benchmark-results` (recorded as set), and set it on `yazses/README` (after action 1) and `mskazemi/yazses-offline-transcription-demo` (not recorded) before publishing to them | https://huggingface.co/docs/hub/trusted-publishers (documentation only) | `.github/workflows/huggingface-publish.yml` lines 41 to 46; `manifest.json` `oidc_publisher` | NOT SPECIFIED IN REPO for the role on the target repository. The steps are on the repository's Settings page. Claims: repository equals `MSKazemi/yazses`, ref equals `refs/heads/main`, workflow_ref starts with `MSKazemi/yazses/.github/workflows/huggingface-publish.yml@` (`huggingface/README.md` step 2) |
| 9 | Review and approve the personal profile text, then paste it into the personal `mskazemi` profile | https://huggingface.co/mskazemi | `docs/hugging-face.md` line 74 (the account's pages); `HF_PROFILE_TEXT.md` section 9 | NOT SPECIFIED IN REPO for the access role |

Note on standing rules. `HF_PUBLICATION.md` is a playbook for the HCI Lab artifacts, and its
section 7 says it does not describe the existing YazSes product pages on the Hub. Its section 2 asks
for two-factor authentication on every account that can write, no collaborator or admin added
without the owner's decision, and no token in the repository, in chat, in issues or in logs. This
matrix proposes the same hygiene for the product pages. The section's free-resources rule is limited
to "any HCI artifact". For this work, #715 says no billing or paid compute without owner approval,
and `AGENTS.md` says an agent never buys credits, upgrades a plan or creates a paid cloud resource.

## 6. Rollback (drafted, not reviewed)

Source: `HF_PUBLICATION.md` section 6, written for the HCI Lab artifacts and borrowed here for the
product pages. `HF_PRIVACY_PREPUBLISH.md` (row B5) records those rollback steps as drafted and not
yet reviewed.

| Situation | Action |
|---|---|
| A defect or doubtful claim is found | Set the artifact private first. Private hides it from search and returns 404 to visitors. Then fix, review and republish. |
| The artifact should not exist | Delete it, remove the Hub links from GitHub docs in the same change, and record why in the issue. |
| Ownership must change | Transfer under the rules in `HF_PUBLICATION.md` section 2. Do not recreate and duplicate. |
| The maintainer can no longer maintain it | Mark the card unmaintained, or retire it. Do not leave a stale demo that looks supported. |

Warning from the same section: copies fetched, mirrored or indexed elsewhere can persist after a
change on the Hub. Treat publication as effectively irreversible.

Credential revocation: drafted on 2026-12-04 in `HF_PREPUBLISH_INVENTORY.md` section 4.1. It is not
approved, and its Hub-side steps are NOT VERIFIED.

Repository-side stop (added in this matrix, drafted, not reviewed): setting `owner_approved` to
`false` for a destination in `huggingface/manifest.json` makes `scripts/hf_preflight.py
--require-approved` refuse that destination. As the workflow file reads, a new publish run on a
`main` commit that contains the change is therefore refused for that destination; no run was made
to show it. This is not a complete stop. It does not cover a run started earlier, or a re-run of an
earlier run, which uses that run's original commit where the flag may still be `true` (GitHub
behaviour, NOT VERIFIED here). If `main` or the workflow file is in doubt, the flag cannot be
trusted and removing the Trusted Publisher comes first (`HF_PREPUBLISH_INVENTORY.md` section 4.1).
The flag does not affect `scripts/hf_collection.py --apply`, which reads
`collection.owner_approved`, and it does not change anything already on the Hub.

## 7. Checks for this matrix

Offline checks, on the base `origin/main` `d786d756` plus this file.

- Test command (`tests/test_hf_*.py`, `tests/test_hci_hf_lab.py`, `tests/test_docs_*.py`, `tests/test_shipped_links_resolve.py`, `tests/test_citation_hygiene.py`, `tests/test_private_tiers_stay_private.py`, `tests/test_egress_inventory.py`, `-n 4`): 2275 passed, 1 skipped.
- Ruff (`src tests scripts`): all checks passed.
- Preflight (`scripts/hf_preflight.py --print-plan`, read-only, offline): OK, 4 destinations checked, 0 warnings. Its plan lists 17 benchmark files, which matches section 3.

Not done: any Hub request, any live check, any GitHub write. The only GitHub calls were read-only
`gh issue view` for #715, #717, #718, #719, #720, #721, #722, #723, #724, #725, #726 and #727.

## 8. Limitations

- Manifest evidence fields are dated and were not re-verified.
- The repository does not record which Hub role a write needs for the organization card.
- The 18th file in the benchmark dataset is not identified.
- The benchmark exporter is not in the public repository, and no `export_check` is declared.
- Native GitHub sub-issue links and the contents of the live Hub pages were not checked.

## 9. Sources (repository paths)

- `huggingface/manifest.json`, `huggingface/README.md`, `docs/hugging-face.md`, `README.md`
- `design/hci-huggingface/HF_PUBLICATION.md`, `design/hci-huggingface/HF_PRIVACY_PREPUBLISH.md`
- `huggingface/space-demo/app.py`, `huggingface/space-demo/validation.py`, `tests/test_hf_space_demo.py`
- `.github/workflows/huggingface-publish.yml`, `scripts/hf_preflight.py`, `scripts/hf_collection.py`
- `huggingface/benchmarks/README.md`, `huggingface/benchmarks/data/export-metadata.json`
- `docs/try-without-installing.md`, `docs/models.md`, `CITATION.cff`, `CHANGELOG.md`, `AGENTS.md`
- GitHub issues #715, #717 to #727 (read-only, `gh issue view`, 2026-12-03)
