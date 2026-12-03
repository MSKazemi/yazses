# Hugging Face profile text for the personal account `mskazemi`

**Status: DRAFT for owner approval.** Not published, not applied to the Hub, not approved.
Drafted 2026-12-03 from repository files only (`huggingface/organization/README.md`, `CITATION.cff`,
`docs/`, `huggingface/space-demo/README.md`, `huggingface/showcase/` and `huggingface/manifest.json`).
No Hub page was read to write it.

Scope: issue #717 (HF-001). The account is the personal `mskazemi` account, as recorded in
#715 on 2026-10-29. The draft does not mention a YazSes organization, because whether one
should be named is an owner decision still open (`HF_LAUNCH_STATUS_MATRIX.md` section 1).

**Disputed organization.** Most of the wording below is taken from `huggingface/organization/README.md`.
That is the card of the `yazses` organization, whose ownership is the open conflict recorded in
`HF_LAUNCH_STATUS_MATRIX.md` section 1. The card's wording is repository text, but using it in a
personal profile does not settle that conflict.

## 1. Short bio (draft)

> Maintainer of YazSes, a free and open-source voice-dictation program for Linux, macOS and
> Windows. Speech is recognised on your own computer by default. The hosted demo is the one
> exception, and it says so.

## 2. About text (draft, first person; the owner must approve the wording)

> I maintain YazSes, a hold-to-talk voice-dictation program on GitHub
> (https://github.com/MSKazemi/yazses). Hold a key, speak, release, and the words are typed
> into the window that has focus. It is free, licensed under Apache-2.0, and needs no account,
> subscription or API key.
>
> Speech recognition runs on your own CPU with faster-whisper speech models by SYSTRAN. The
> speech model is downloaded from Hugging Face once; after that, dictation needs no network
> connection. Linux is the primary platform. macOS 14 or later on Apple silicon, and Windows
> 10 (21H2) or later, are previews.
>
> The system is described in the arXiv preprint "YazSes: An Offline, Privacy-First,
> Cross-Platform Hold-to-Talk Voice-Dictation System" (arXiv:2607.28878, https://arxiv.org/abs/2607.28878).
> To cite the software, use the concept DOI 10.5281/zenodo.21856271, which always resolves to
> the latest release.
>
> There is a hosted transcription demo linked from this profile. This is a hosted demonstration.
> Audio submitted here is processed on Hugging Face infrastructure. For private, offline voice
> typing, install YazSes on your own computer. Two opt-in features can send text you dictated,
> `yazses remote <host>` and dictation cleanup through Ollama; both are off by default.
>
> A short report from a real machine is one of the most useful contributions you can make. I
> do not own a Mac or a Windows PC, so results for those systems come from volunteers.

Notes for the owner on the About text:

- Every sentence above is taken from a repository file (section 4). A sentence that is not in
  the table below was not added.
- The demo paragraph is required wherever the demo is linked. Do not drop it. The three sentences that
  begin "This is a hosted demonstration." are the mandatory wording from `huggingface/space-demo/README.md`
  (test-enforced by `tests/test_hf_space_demo.py`); the organization card carries the same wording.
  The sentence about `yazses remote` and Ollama is the disclosure that the organization card makes
  in "Privacy, in plain words": those two opt-in features can send dictated text. Keep it with the demo
  paragraph, because the demo link is the only place a reader is told where audio goes.
- The Mac and Windows sentence repeats `huggingface/organization/README.md`. Keep it only if it stays true.

## 3. Items the owner must decide or supply (left blank on purpose)

| Field | Status | Why it is blank |
|---|---|---|
| Affiliation | NOT VERIFIED | No affiliation is recorded in the repository. Do not add one from memory. |
| Location, pronouns, role title | NOT VERIFIED | Not recorded in the repository. |
| ORCID | Owner decision | `CITATION.cff` lists one. It is not copied here; add it only if wanted. |
| Contact email | Not copied | `CITATION.cff` lists one. Personal contact details are not written into repository files. Use the GitHub link instead. |
| Avatar | Owner decision | The canonical icon is `contrib/icons/yazses.svg`. The showcase Space uses the same bytes (checked 2026-12-03). Whether to use it as the personal avatar is the owner's call. |
| Mention of the `yazses` organization | OWNER DECISION OPEN | Conflict recorded in `HF_LAUNCH_STATUS_MATRIX.md` section 1. Omitted from the draft. |
| Profile field length limits | NOT VERIFIED | The Hub's limits were not checked on 2026-12-03. Fit the text to the form when you paste it. |

## 4. Where each statement comes from

Sources are in `huggingface/organization/README.md` (the organization card, "Org card") unless another file is named.

| Statement in the draft | Repository source |
|---|---|
| Free, open source, Apache-2.0 | Org card "Licence and attribution" and intro; `CITATION.cff` `license` |
| Hold a key, speak, release; text typed into the focused window | Org card "What it does" |
| No account | Org card intro (the sentence "It needs no account, no subscription and no API key") |
| No API key, no subscription | `CITATION.cff` `abstract`; org card intro |
| Speech recognised on your CPU; no audio, transcript or usage data leaves by default | Org card "Privacy, in plain words" |
| Model downloaded from Hugging Face once; no network needed after that | Org card "Privacy, in plain words" |
| Opt-in `yazses remote <host>` and Ollama cleanup can send dictated text; both off by default | Org card "Privacy, in plain words" |
| faster-whisper by SYSTRAN | Org card "Models used (third-party, not trained by YazSes)" |
| Linux primary; macOS 14 or later on Apple silicon and Windows 10 (21H2) or later are previews | Org card "Platforms and how far they have been verified" |
| Maintainer has no Mac or Windows PC; reports from those come from volunteers | Org card "Platforms and how far they have been verified" |
| Paper title and arXiv:2607.28878 | Org card "Research"; `CITATION.cff` `preferred-citation` |
| Concept DOI 10.5281/zenodo.21856271, latest release | `CITATION.cff` `doi`; `huggingface/space-demo/README.md` "Paper" section |
| Demo disclosure sentence | Org card "Hosted demo: a different privacy setting"; `huggingface/space-demo/README.md` (the mandatory sentence) |
| Real-machine reports welcome | Org card "Platforms and how far they have been verified" |
| GitHub and documentation links | `CITATION.cff` `repository-code` and `url`; org card "Contribute" and "Licence and attribution" |
| Author name | `CITATION.cff` `authors`; org card "Research" |

## 5. What the draft leaves out, on purpose

- No accuracy or speed figure. The numbers live on the benchmarks page and in the paper, and a
  profile should not quote one.
- No "official Hugging Face" or partner wording. Nothing in the repository says YazSes is one.
- No claim that the hosted demo is private. It is not.
- No claim about the paper's Hugging Face indexing or author claim. See the companion file
  `HF_PAPER_CLAIM_STATE.md`.
- No claim that any organization exists or is owned by the project.

## 6. Inventory of the Hugging Face destinations (repository records only)

Source: `huggingface/manifest.json`, `docs/hugging-face.md` (for the Collection URL) and the
`evidence` fields the manifest records. **No Hub page was read on 2026-12-03.** Every status below
is what the repository recorded, with its date. Ownership is what the manifest records, and it is
**NOT VERIFIED** on the Hub.

| Destination | URL | Status recorded | Owner recorded | Evidence recorded (date) |
|---|---|---|---|---|
| Organization card (`yazses/README`, card-only Space) | https://huggingface.co/spaces/yazses/README | live | `yazses` (organization); ownership NOT VERIFIED and under the open owner decision | none recorded in the manifest |
| Research collection | https://huggingface.co/collections/yazses/yazses-offline-speech-recognition-research | not recorded as a status; manifest `collection` `owner_approved: true` | `yazses` (organization); ownership NOT VERIFIED and under the open owner decision | none recorded in the manifest |
| Paper page, arXiv:2607.28878 | https://huggingface.co/papers/2607.28878 | live | not applicable | arXiv abstract HTTP 200 (2026-10-27); Hub papers API HTTP 200 (2026-10-28) |
| Demo Space (`yazses-offline-transcription-demo`) | https://huggingface.co/spaces/mskazemi/yazses-offline-transcription-demo | live | `mskazemi` (personal account); NOT VERIFIED on the Hub | Hub API HTTP 200 (2026-10-27) |
| Showcase Space (`yazses-showcase`) | https://huggingface.co/spaces/mskazemi/yazses-showcase | live | `mskazemi` (personal account); NOT VERIFIED on the Hub | RUNNING, static, public (2026-10-29; renamed from `showcase`) |
| Benchmark results dataset (`yazses-benchmark-results`) | https://huggingface.co/datasets/mskazemi/yazses-benchmark-results | live | `mskazemi` (personal account); NOT VERIFIED on the Hub | public, 14 configs, 18 files (2026-10-28) |
| Upstream model `Systran/faster-whisper-tiny.en` | https://huggingface.co/Systran/faster-whisper-tiny.en | live | Systran (upstream; not a YazSes destination) | Hub API HTTP 200 (2026-10-27) |
| Upstream model `Systran/faster-whisper-base.en` | https://huggingface.co/Systran/faster-whisper-base.en | live | Systran (upstream; not a YazSes destination) | Hub API HTTP 200 (2026-10-27) |
| Upstream model `Systran/faster-whisper-small.en` | https://huggingface.co/Systran/faster-whisper-small.en | live | Systran (upstream; not a YazSes destination) | Hub API HTTP 200 (2026-10-27) |

## 7. Personal showcase: description and source

- Description, as recorded in `huggingface/manifest.json`: "Static showcase of the YazSes offline dictation project."
- Page title in `huggingface/showcase/index.html`: "YazSes: offline voice typing for Linux, macOS and Windows".
- Behaviour, as recorded in `docs/hugging-face.md`: a static one-page overview. It does not run YazSes and processes no audio.
- Source: `huggingface/showcase/`, with the files `README.md`, `index.html`, `styles.css` and `assets/` (manifest).
- Owner: the personal account `mskazemi`, as the manifest records. The owner check is NOT VERIFIED on the Hub.

## 8. Owner checklist: 2FA and roles (not verified here)

None of these items is checked by this file. The repository holds no record of two-factor authentication
or of roles on either account. `design/hci-huggingface/HF_PUBLICATION.md` states two-factor
authentication as a requirement for every account that can write; that is a requirement, not a check.
Each item below is an owner action.

- [ ] Confirm two-factor authentication is on for the personal account `mskazemi`. **NOT VERIFIED.**
- [ ] List who holds write or admin roles on the `mskazemi` Spaces and dataset. **NOT VERIFIED.**
- [ ] Confirm the owner of the `yazses` organization and its Collection. **NOT VERIFIED**, and under the open owner decision.
- [ ] Confirm who holds membership and roles in the `yazses` organization. **NOT VERIFIED.**
- [ ] Record the date and the observed result of each item in `HF_LAUNCH_STATUS_MATRIX.md`, with the date.

## 9. Approval and use

- Owner approval: **OPEN**. Until the owner approves the wording, this text is not used.
- Approval is a human step. Nothing in this repository publishes it.
- Before pasting, read the result in a browser on the personal profile and compare it with
  sections 2 and 4. The Hub's page and form were not checked on 2026-12-03.
