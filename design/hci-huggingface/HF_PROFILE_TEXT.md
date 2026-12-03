# Hugging Face profile text for the personal account `mskazemi`

**Status: DRAFT for owner approval.** Not published, not applied to the Hub, not approved.
Drafted 2026-12-03 from repository files only (`README.md`, `CITATION.cff`, `docs/`, and the
Space and showcase cards). No Hub page was read to write it.

Scope: issue #717 (HF-001). The account is the personal `mskazemi` account, as recorded in
#715 on 2026-10-29. The draft does not mention a YazSes organization, because whether one
should be named is an owner decision still open (`HF_LAUNCH_STATUS_MATRIX.md` section 1).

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
> There is a hosted transcription demo linked from this profile. It is a demonstration only:
> audio submitted there is processed on Hugging Face infrastructure. For private, offline voice
> typing, install YazSes on your own computer.
>
> A short report from a real machine is one of the most useful contributions you can make. I
> do not own a Mac or a Windows PC, so results for those systems come from volunteers.

Notes for the owner on the About text:

- Every sentence above is taken from a repository file (section 4). A sentence that is not in
  the table below was not added.
- The demo paragraph is required wherever the demo is linked. Do not drop it.
- The Mac and Windows sentence repeats `README.md`. Keep it only if it stays true.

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

| Statement in the draft | Repository source |
|---|---|
| Free, open source, Apache-2.0 | `README.md` "Licence and attribution"; `CITATION.cff` `license` |
| Hold a key, speak, release; text typed into the focused window | `README.md` "What it does" |
| No account, subscription or API key | `README.md` introduction; `CITATION.cff` `abstract` |
| Speech recognised on your CPU; no audio, transcript or usage data leaves by default | `README.md` "Privacy, in plain words" |
| Model downloaded from Hugging Face once; no network needed after that | `README.md` "Privacy, in plain words" |
| faster-whisper by SYSTRAN | `README.md` "Models used (third-party, not trained by YazSes)" |
| Linux primary; macOS 14 or later on Apple silicon and Windows 10 (21H2) or later are previews | `README.md` "Platforms and how far they have been verified" |
| Maintainer has no Mac or Windows PC; reports from those come from volunteers | `README.md` "Platforms and how far they have been verified" |
| Paper title and arXiv:2607.28878 | `README.md` "Research"; `CITATION.cff` `preferred-citation` |
| Concept DOI 10.5281/zenodo.21856271, latest release | `CITATION.cff` `doi`; `huggingface/space-demo/README.md` |
| Demo disclosure sentence | `README.md` "Hosted demo: a different privacy setting"; `huggingface/space-demo/README.md` |
| Real-machine reports welcome | `README.md` "Platforms and how far they have been verified" |
| GitHub and documentation links | `CITATION.cff` `repository-code` and `url`; `README.md` |
| Author name | `CITATION.cff` `authors`; `README.md` "Research" |

## 5. What the draft leaves out, on purpose

- No accuracy or speed figure. The numbers live on the benchmarks page and in the paper, and a
  profile should not quote one.
- No "official Hugging Face" or partner wording. Nothing in the repository says YazSes is one.
- No claim that the hosted demo is private. It is not.
- No claim about the paper's Hugging Face indexing or author claim. See
  `HF_PAPER_CLAIM_STATE.md` (branch `docs/720-hf-paper-claim-state`).
- No claim that any organization exists or is owned by the project.

## 6. Approval and use

- Owner approval: **OPEN**. Until the owner approves the wording, this text is not used.
- Approval is a human step. Nothing in this repository publishes it.
- Before pasting, read the result in a browser on the personal profile and compare it with
  sections 2 and 4. The Hub's page and form were not checked on 2026-12-03.
