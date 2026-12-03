# Hugging Face profile text for the personal account `mskazemi`

**Status: DRAFT for owner approval.** Not published, not applied to the Hub, not approved.
Drafted 2026-12-03 from repository files only (`huggingface/organization/README.md`, `CITATION.cff`,
`docs/`, `design/`, `huggingface/space-demo/README.md`, `huggingface/showcase/` and
`huggingface/manifest.json`). No Hub page was read to write it.

Scope: issue #717 (HF-001). The account is the personal `mskazemi` account, as recorded in
#715 on 2026-10-29. The draft does not mention a YazSes organization, because whether one
should be named depends on what happens to the existing `yazses` card and Collection, which is still open (`HF_LAUNCH_STATUS_MATRIX.md` section 1).

**Disputed organization.** Most of the wording below is taken from `huggingface/organization/README.md`.
That is the card of the `yazses` organization. #715 decided on the personal account; what happens to
that organization is open (`HF_LAUNCH_STATUS_MATRIX.md` section 1). The card's wording is repository text, but using it in a
personal profile does not settle that question.

## 1. Short bio (draft)

> Maintainer of YazSes, a free and open-source voice-dictation program for Linux, macOS and
> Windows. The installed program recognises speech on your own computer. The hosted demo is
> different: audio sent to it is processed on Hugging Face infrastructure.

## 2. About text (draft, first person; the owner must approve the wording)

> I maintain YazSes, a hold-to-talk voice-dictation program on GitHub
> (https://github.com/MSKazemi/yazses). Hold a key, speak, release, and the words are typed
> into the window that has focus. It is free, licensed under Apache-2.0, and needs no account,
> subscription or API key.
>
> By default, speech recognition runs on your own CPU with faster-whisper speech models by
> SYSTRAN. The speech model is downloaded from Hugging Face once; after that, dictation needs
> no network connection. Linux is the primary platform. macOS 14 or later on Apple silicon, and Windows
> 10 (21H2) or later, are previews.
>
> The system is described in the arXiv preprint "YazSes: An Offline, Privacy-First,
> Cross-Platform Hold-to-Talk Voice-Dictation System" (arXiv:2607.28878, https://arxiv.org/abs/2607.28878).
> To cite the software, use the concept DOI 10.5281/zenodo.21856271, which always resolves to
> the latest release.
>
> There is also a hosted transcription demo:
> https://huggingface.co/spaces/mskazemi/yazses-offline-transcription-demo
> This is a hosted demonstration. Audio submitted here is processed on Hugging Face
> infrastructure. For private, offline voice typing, install YazSes on your own computer.
>
> Two opt-in features can send text you dictated, `yazses remote <host>` and dictation cleanup
> through Ollama; both are off by default.
>
> A short report from a real machine is one of the most useful contributions you can make. I
> do not own a Mac or a Windows PC, so results for those systems come from volunteers.

Notes for the owner on the About text:

- The statements in the About text rest on repository files (section 4), reworded into the first
  person.
- Keep the demo warning wherever the demo is linked. The three sentences that begin "This is a hosted
  demonstration." are the mandatory wording of `huggingface/space-demo/README.md`;
  `tests/test_hf_space_demo.py` enforces it in that card and in `app.py`, not in this draft. The
  organization card carries the same wording.
- The paragraph about `yazses remote` and Ollama is the disclosure that the organization card makes
  in "Privacy, in plain words". Keep it: the statements about local recognition should not be read
  without it. (ADR-019 records that the Ollama cleanup path is restricted to a loopback address.)
- The Mac and Windows sentence repeats `huggingface/organization/README.md`. Keep it only if it stays true.

## 3. Items the owner must decide or supply (left blank on purpose)

| Field | Status | Why it is blank |
|---|---|---|
| Affiliation | NOT VERIFIED | A repository search on 2026-12-03 found no affiliation recorded for the maintainer. Do not add one from memory. |
| Location, pronouns, role title | NOT VERIFIED | Not recorded in the repository. |
| ORCID | Owner decision | `CITATION.cff` lists one. It is not copied here; add it only if wanted. |
| Contact email | Not copied | `CITATION.cff` lists one. It is not copied into this file. Use the GitHub link instead. |
| Avatar | Owner decision | The canonical icon is `contrib/icons/yazses.svg`. The showcase source file `huggingface/showcase/assets/logo.svg` has the same bytes (compared 2026-12-03). Whether to use it as the personal avatar is the owner's call. |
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
| Demo disclosure sentences | Org card "Hosted demo: a different privacy setting"; `huggingface/space-demo/README.md` (the mandatory wording) |
| Demo URL | `huggingface/manifest.json` `demo-space` `url`; org card "Hosted demo: a different privacy setting" |
| Real-machine reports welcome | Org card "Platforms and how far they have been verified" |
| GitHub link | `CITATION.cff` `repository-code`; org card "Contribute" |
| "I maintain YazSes" (the owner speaking as author and maintainer) | `CITATION.cff` `authors`; org card "Research" and "Platforms and how far they have been verified" |
| Short bio (section 1): free, open source, three platforms, local recognition, hosted demo | Org card intro and "Hosted demo: a different privacy setting" |

## 5. What the draft leaves out, on purpose

- No accuracy or speed figure. The numbers live on the benchmarks page and in the paper, and a
  profile should not quote one.
- No "official Hugging Face" or partner wording. Nothing in the repository says YazSes is one.
- No claim that the hosted demo is private. It is not.
- No claim about the paper's Hugging Face indexing or author claim. See the companion file
  `HF_PAPER_CLAIM_STATE.md`.
- No claim that any organization exists or is owned by the project.

## 6. Inventory of the Hugging Face destinations (repository records only)

Source: `huggingface/manifest.json` (including the `evidence` fields of its Collection items),
`docs/hugging-face.md` (for the Collection URL) and `design/hci-huggingface/HF_PUBLICATION.md`
section 2. **No Hub page was read on 2026-12-03.** Every status below is what the repository
recorded, with its date. Ownership is what the manifest records. `HF_PUBLICATION.md` section 2
records a check against `main` and the Hub's public API on 2026-11-05 that lists the same owners for
the organization card, the showcase, the dataset and the demo Space, and says the public API listed
both the `yazses` Collection and a separate personal one. None of this was re-checked on 2026-12-03.

| Destination | URL | Status recorded | Owner recorded | Evidence recorded (date) |
|---|---|---|---|---|
| Organization card (`yazses/README`, card-only Space) | https://huggingface.co/spaces/yazses/README | live | `yazses` (organization); under the open owner decision | none recorded in the manifest; listed in `HF_PUBLICATION.md` section 2 (2026-11-05) |
| YazSes research Collection | https://huggingface.co/collections/yazses/yazses-offline-speech-recognition-research | not recorded as a status; manifest `collection` `owner_approved: true` | `yazses` (organization); under the open owner decision | none recorded in the manifest; seen in the public API (2026-11-05, `HF_PUBLICATION.md` section 2) |
| Personal Collection "Agentic AI, HPC & Speech" (broader, not specific to YazSes) | URL not recorded in the repository | not a manifest entry | `mskazemi` (personal account) | seen in the public API (2026-11-05, `HF_PUBLICATION.md` section 2) |
| Paper page, arXiv:2607.28878 | https://huggingface.co/papers/2607.28878 | live | not applicable | arXiv abstract HTTP 200 (2026-10-27); Hub papers API HTTP 200 (2026-10-28) |
| Demo Space (`yazses-offline-transcription-demo`) | https://huggingface.co/spaces/mskazemi/yazses-offline-transcription-demo | live | `mskazemi` (personal account) | Hub API HTTP 200 (2026-10-27); owner listed on 2026-11-05 |
| Showcase Space (`yazses-showcase`) | https://huggingface.co/spaces/mskazemi/yazses-showcase | live | `mskazemi` (personal account) | RUNNING, static, public (2026-10-29; renamed from `showcase`); owner listed on 2026-11-05 |
| Benchmark results dataset (`yazses-benchmark-results`) | https://huggingface.co/datasets/mskazemi/yazses-benchmark-results | live | `mskazemi` (personal account) | public, 14 configs, 18 files (2026-10-28); owner listed on 2026-11-05 |
| Upstream model `Systran/faster-whisper-tiny.en` | https://huggingface.co/Systran/faster-whisper-tiny.en | live | Systran (upstream; not a YazSes destination) | Hub API HTTP 200 (2026-10-27) |
| Upstream model `Systran/faster-whisper-base.en` | https://huggingface.co/Systran/faster-whisper-base.en | live | Systran (upstream; not a YazSes destination) | Hub API HTTP 200 (2026-10-27) |
| Upstream model `Systran/faster-whisper-small.en` | https://huggingface.co/Systran/faster-whisper-small.en | live | Systran (upstream; not a YazSes destination) | Hub API HTTP 200 (2026-10-27) |

## 7. Personal showcase: description and source

- Description, as recorded in `huggingface/manifest.json` (the note on the showcase Collection item): "Static showcase of the YazSes offline dictation project."
- Page title in `huggingface/showcase/index.html`: "YazSes: offline voice typing for Linux, macOS and Windows".
- Behaviour, as recorded in `docs/hugging-face.md`: a static one-page overview. It does not run YazSes and processes no audio.
- Source: `huggingface/showcase/`, with the files `README.md`, `index.html`, `styles.css` and `assets/` (manifest).
- Owner: the personal account `mskazemi`, as the manifest records and as `HF_PUBLICATION.md` section 2 lists it (2026-11-05). Not re-checked on 2026-12-03.

## 8. Owner checklist: 2FA and roles (not verified here)

None of these items is checked by this file. No repository record was found that two-factor
authentication is on, or of who holds roles on either account. `design/hci-huggingface/HF_PUBLICATION.md`,
a playbook for the HCI Lab artifacts, asks for two-factor authentication on every account that can
write; that is a requirement, not a check. Each item below is an owner action.

- [ ] Confirm two-factor authentication is on for the personal account `mskazemi`. **NOT VERIFIED.**
- [ ] List who holds write or admin roles on the `mskazemi` Spaces and dataset. **NOT VERIFIED.**
- [ ] Confirm the owner of the `yazses` organization and its Collection. **NOT VERIFIED**; what happens to them is open.
- [ ] Confirm who holds membership and roles in the `yazses` organization. **NOT VERIFIED.**
- [ ] Record the date and the observed result of each item in `HF_LAUNCH_STATUS_MATRIX.md`.

## 9. Approval and use

- Owner approval: **OPEN**. Until the owner approves the wording, this text is not used.
- Approval is a human step. Nothing in this repository publishes it.
- Before pasting, read the result in a browser on the personal profile and compare it with
  sections 2 and 4. The Hub's page and form were not checked on 2026-12-03.
