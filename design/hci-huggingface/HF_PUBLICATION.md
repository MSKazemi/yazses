# Hugging Face publication playbook (HCI Lab artifacts)

Status: draft playbook dated 2026-10-28; documentation only. Part of epic #692 / issue #698.
Section 2 was updated on 2026-11-05 to record the ownership decision of 2026-10-29.
**This is a plan, not permission.** It does not create an account, organization, Space, repository,
token, collection or paid resource, and nothing in it is an approval to publish. The account owner
decides each step. The privacy gate that must pass first is in
[HF_PRIVACY_PREPUBLISH.md](HF_PRIVACY_PREPUBLISH.md) (#701); model provenance is in
[model-provenance.md](model-provenance.md) (#694).

Hub facts below were read from the Hugging Face documentation on 2026-10-28 and can change;
re-check the cited page before relying on one.

## 1. What goes where

GitHub stays the canonical home of all source. Hugging Face is a **venue and a registry**, never a
runtime dependency and never a place where something exists only once.

| Artifact | On Hugging Face? | Why |
|---|---|---|
| Static Space: the synthetic multimodal simulator (`examples/hci-hf-lab/`) | Yes, as a copy | A browser-only demo is easy to try and costs nothing. The source and tests stay in GitHub. |
| Dataset: the synthetic fixtures (#699) | Yes, once the schema is canonical | Synthetic only, so it carries no consent or rights risk. The viewer and citation metadata help reuse. |
| Model repository | **No.** Only an audited redistribution would qualify, and none is planned | YazSes downloads upstream weights from their owners; it does not re-upload them. A conversion's declared licence can differ from the upstream card (see the provenance inventory). |
| Collections, papers, profile text | Owner's account surface | Not repository content; the owner edits these by hand. |
| Anything with real audio, transcripts, camera frames, voiceprints, learning-corpus data, EEG/EMG recordings or participant data | **Never** | See the standing rules in #692 and ADR-019. |

Decision rule for a contributor: if it is code, a test, a design record or a measurement with
provenance, it lives in GitHub. If it is a self-contained synthetic demo or a synthetic table that
helps people try or cite the work, a copy may go to the Hub after the checklist passes.

## 2. Who owns the public Hub assets

Two owners exist in practice: the maintainer's personal Hub profile and the project's organization.
The options, and what each costs:

| Option | What it means | Trade-offs |
|---|---|---|
| A. Personal profile | The HCI artifacts live under the maintainer's own namespace | Simple, the maintainer is the only account that can change them, and the artifacts sit next to the maintainer's other research. A single person is a single point of failure for continuity. |
| B. Project organization | The artifacts live under the project's organization | Fits a shared project; roles and 2FA are managed in one place. Needs members and review rules, and is more visible as "the project's" than the research track warrants today. |
| C. Personal first, move later | Create under the personal namespace; transfer to the organization only if the research track becomes a project deliverable | A transfer redirects the old URL and preserves download counts and likes. Cheapest to start and reversible in one direction. |

**Decision (maintainer, 2026-10-29; recorded in the "Personal Hugging Face ownership" sections of #698
and #721): the personal account `mskazemi` is the default owner of YazSes Hub resources, matching
GitHub `MSKazemi/yazses`.** No project organization is created and no existing asset is transferred
by default. A separate organization may be considered later, only through a separate explicit
owner decision. This is Option A as the default; the transfer path of Option C is not the default.
For the HCI track this also fits ADR-030: the track is research, not a product commitment, and a
personal namespace avoids presenting it as a supported YazSes feature. Drafts, licences, the privacy
preflight and every publication still need the owner's approval.

What `huggingface/manifest.json` records as live (checked against `main` and the Hub's public API on
2026-11-05):

| Owner | Resource |
|---|---|
| `yazses` (organization) | the organization card, Space `yazses/README` |
| `mskazemi` (personal) | Space `yazses-showcase`, dataset `yazses-benchmark-results`, Space `yazses-offline-transcription-demo` |

**Open: which Collection is canonical.** The manifest's `collection` block has `owner: "yazses"`
(title "YazSes — Offline Speech Recognition Research"), and
`docs/hugging-face.md` links that organization-owned Collection. Issue
#721 instead asks for a personally owned `mskazemi` Collection plan. The Hub's public API listed
both on 2026-11-05: that titled Collection under `yazses`, and a separate, broader personal one
under `mskazemi` ("Agentic AI, HPC & Speech"), which is not specific to YazSes. The manifest and
the decision therefore disagree, and which Collection is canonical is an owner decision that this
playbook does not make. No HCI Space or dataset appeared in the public listings under
`mskazemi` on 2026-11-05, and none may be added to either Collection until the owner decides.

Transfer rules, as documented: a repo can move from a user to an organization (the user needs at
least contributor rights there), from an organization to the user (admin rights), and between
organizations (admin in the source, contributor in the target). A transfer **from one user to
another user is not supported**. Renames and transfers redirect the old URL.

Ownership hygiene, regardless of option:

- One accountable maintainer per artifact, named in its card.
- Two-factor authentication on every account that can write.
- No collaborators or admins added without the owner's decision.
- No tokens in the repository, in chat, in issues or in logs. Publishing from CI uses the Hub's
  OIDC trusted-publisher mechanism, not a stored token.
- Free resources only: static Spaces are free; do not select a paid plan, hardware upgrade, credit
  purchase or auto-renew for any HCI artifact.

## 3. Naming and linking

| Item | Proposed name | Notes |
|---|---|---|
| Space | `yazses-multimodal-hci-lab` | Static SDK. Short description 60 characters or fewer. |
| Dataset | `yazses-multimodal-hci-fixtures` | Only after #699 fixes the schema. |
| Model repository | none | See section 1. |
| Hub URL field in repo docs | **TBD** | Stays TBD until the owner publishes; no document may state a Hub URL that does not exist. |

Every Hub card links back to the canonical GitHub source and to the issue or PR that governs it,
and every GitHub page that mentions a Hub copy says it is a copy. README badges and website links
to a Hub artifact are added only after that artifact exists and has been opened and checked.

## 4. Draft cards (unfilled templates)

These are templates only. Every `<TBD>` is a decision or a measured fact that does not exist yet.
No placeholder here is a licence grant, a result or a URL.

### 4.1 Space README front matter and opening

```yaml
---
title: YazSes Multimodal HCI Lab (synthetic)
sdk: static
pinned: false
license: <TBD: owner decision>
short_description: <= 60 characters, says "synthetic" and "no sensors"
---
```

Opening paragraphs must say, in this order: what is simulated; that no camera, microphone or sensor
is used and nothing leaves the browser; that every number is illustrative; that it is not a YazSes
product feature; the maintainer; and the GitHub source link.

Card fields for the Space use the field names of the dataset card in 4.2, without its Contents row.
The order is not the same. Each `<TBD>` stays a placeholder until the owner decides it or the
exporter measures it; the other values are drafted text to check against the artifact before use.

| Field | Content |
|---|---|
| Intended use | Showing how a simulated gaze, voice and switch decision is proposed, confirmed or refused; a research demo |
| Not intended for | Live use with a real camera, microphone or sensor; accessibility claims; any measured device or user accuracy |
| Licence | `<TBD: owner decision>` (the front matter `license:` line carries the same placeholder) |
| Source and version | GitHub path `examples/hci-hf-lab/`, the full commit hash `<TBD: commit of the reviewed upload>`, and the fixture `schema_version` |
| Exact hashes | `<TBD: produced by the exporter for each uploaded file>`; never typed by hand |
| Synthetic-data statement | "Every scenario is hand-authored; no person, sensor recording or user data is included" (confirm against the fixtures before use) |
| Limitations | Illustrative confidences, ages and durations; the scenario set is small; no device, latency or accuracy measurement; the browser is the only intended runtime |
| Consent and rights | `<TBD: owner to confirm>`; no human data is expected, so no consent step is expected either |
| Maintenance owner | `<TBD: named maintainer>` and `<TBD: issue tracker link>` |
| Links to GitHub | `<TBD: canonical GitHub source link>` and `<TBD: governing issue or PR link>` |

### 4.2 Dataset card

| Field | Content |
|---|---|
| Intended use | Replaying synthetic scenarios against an interaction resolver; reproducing the published checks |
| Not intended for | Training or evaluating on real people; any claim about device or human accuracy |
| Licence | `<TBD: owner decision; also check any upstream licence the fixtures derive from>` |
| Source and version | GitHub path and commit, schema version, generator seed if any |
| Contents | Case count, modalities, which cases are negative or failure examples |
| Synthetic-data statement | "Every record is hand-authored or generated; no person was recorded" |
| Consent and rights | None required because no human data is included; state this explicitly |
| Limitations | Illustrative confidences and ages; no hardware measurement; coverage is what the schema lists |
| Exact hashes | File checksums, produced by the exporter, not typed by hand |
| Maintenance owner | `<TBD: named maintainer>` and the issue tracker link |
| Links to GitHub | `<TBD: canonical GitHub source link>` and `<TBD: governing issue or PR link>` |

### 4.3 Model card (only if an audited redistribution is ever approved)

Not planned. If it ever is, the card is filled in from this table. Every `<TBD>` stays open until
the owner has audited the source; none is a licence grant or a statement that a file is fit to use.

| Field | Content |
|---|---|
| Intended use | `<TBD: owner decision>`; the card must say it is a redistribution of upstream weights, if that is the case |
| Not intended for | `<TBD: owner decision>`; include any use the upstream card restricts |
| Upstream repository | `<TBD: exact Hub repository id>` and its Hub URL |
| Source revision | `<TBD: full commit hash the files were taken from>` |
| Upstream licence | `<TBD: licence as stated on the upstream card, quoted>` |
| Redistributor licence | `<TBD: licence of the conversion or re-upload, quoted>`; if it differs from the upstream licence, the upload is blocked until the owner resolves it |
| Conversion steps | `<TBD: script path and commit, or "none">` |
| Exact hashes | `<TBD: sha256 of every file, produced by the exporter>` |
| Limitations | `<TBD: quoted from the upstream card>`; plus any limit the owner measured |
| Synthetic-data statement | Not applicable to weights; state that no user or person data is included, if that holds |
| Consent and rights | `<TBD: owner to confirm the upstream terms allow redistribution>` |
| Maintenance owner | `<TBD: named maintainer>` and `<TBD: issue tracker link>` |
| Links to GitHub | `<TBD: GitHub source or provenance entry>` and `<TBD: governing issue or PR link>` |

The provenance inventory (#694) records a licence for most of the models YazSes uses today, and
records "unknown" or "not read" for the rest: the sherpa-hosted segmentation conversion, the
3D-Speaker weights, both Silero VAD entries, MediaPipe FaceLandmarker and L2CS-Net. Its records are a
starting point for this table, not a licence grant, and they show that a conversion's declared
licence can differ from the upstream card.

## 5. Manual creation, change control and review

1. The privacy checklist (#701) has no open blocker for the artifact, and the owner has accepted
   in writing any OPEN row.
2. The owner opens the Hub in a browser and creates the empty repository by hand, with the visibility
   decided in advance (private first is allowed and recommended for the first upload).
3. Content comes only from a reviewed GitHub commit. Upload exactly that commit's files; record the
   commit hash in the card.
4. After upload, open the artifact in a clean browser profile and repeat the checks from #701:
   no permission prompt, same-origin requests only, the card text matches the page.
5. Only then set it public, and only then add the Hub link to GitHub docs.
6. Any later change repeats steps 3 to 5. No automation publishes to a public artifact without a
   human approval step.

## 6. Retirement and rollback

| Situation | Action |
|---|---|
| A defect or a doubtful claim is found | Set the artifact private first (public to private hides it from search and returns 404 to visitors), then fix, review, republish |
| The artifact should not exist any more | Delete it, remove the Hub links from GitHub docs in the same change, and record why in the issue |
| Ownership must change | Transfer under the rules in section 2; do not recreate and duplicate |
| The maintainer can no longer maintain it | Mark the card as unmaintained, or retire it; do not leave a stale demo that looks supported |

Setting something private or deleting it removes it from the public Hub, but copies already fetched,
mirrored or indexed elsewhere can persist. Treat publication as effectively irreversible and publish
only what would be acceptable to leave out there.

## 7. What this playbook does not do

- It does not choose a licence or a name; those are the owner's decisions above. Ownership is the
  owner's decision recorded in section 2, and the Collection question there is still open.
- It does not authorise any upload; the release gate is in #701.
- It does not describe the existing YazSes product pages on the Hub, which are covered by their own
  review.

Cross-references: epic #692; #693 (PR #703, merged 2026-10-30); #694 (PR #704, merged 2026-10-30);
#699; #701; #683; ADR-019; ADR-030; `AGENTS.md`; the research roadmap (PR #697, merged 2026-10-30).

## 8. Link and strict build check (2026-12-04)

For the last acceptance item of #698. Base commit: `d7e59bef5e1d468c48f6551411123e76d4d287c3`.
This check is not a review of the playbook and approves nothing.

- **Relative links, checked offline:** this file has two relative Markdown links, to
  `HF_PRIVACY_PREPUBLISH.md` and `model-provenance.md`. Both targets exist. No link in the file
  carries a `#` anchor. The result was the same before and after this section was added.
- **External URLs:** the file contains none, so none was fetched. The note near the top asks the
  reader to re-check the cited Hugging Face documentation page, but the file records no address for
  it. Those Hub facts were **not re-checked**.
- **Is this page in the site?** Yes. `hooks/design_tier.py` adds the tracked, non-private files
  under `design/` to the MkDocs build, and `mkdocs.yml` links the `design/hci-huggingface/` index in
  its navigation.
- **Strict build at the base commit:** the `Docs` workflow run `47215821763` (push, 2026-12-03,
  commit `d7e59bef`, read with `gh run list` and `gh run view` on 2026-12-04) succeeded, including
  the step that runs `uv run --group docs mkdocs build --strict`. Its log shows the
  `hci-huggingface` section index being published, and lists
  `design/hci-huggingface/HF_PUBLICATION.html` in the built site.
- **Limits:** that run built the base commit, not any later edit, including this section. No local
  MkDocs build was run. The design-tier hook turns links that leave the published `docs/` and
  `design/` pages into GitHub addresses, which a strict build does not fetch; this file has no such
  link.

## 9. External documentation and ownership evidence (2026-12-08)

Status: proposed documentation update for #698, not an owner decision or publication
approval. Repository baseline: `80906807a417e93e7ad1f37707c616d35744bfa6`. This supplements the
2026-12-04 link check in section 8 and does not replace the earlier dated evidence.

### 9.1 Provider documentation checked

These are provider documentation landing pages retrieved on 2026-12-08. The retrieval
service may return indexed snapshots rather than a fresh origin response. This is
documentary evidence, not a check of the maintainer's authenticated account settings.

| Source | Finding relevant to this playbook | Consequence |
|---|---|---|
| [Repository settings](https://huggingface.co/docs/hub/repositories-settings) | Renaming or transferring a repository redirects its previous address and preserves likes and downloads; organization-to-self transfers require admin rights. Transfers between unrelated personal accounts are not supported. Private repositories are hidden from public search and visitors cannot access them. | Apply these rules to repositories, not Collections. Confirm actual rights before any approved transfer. A visibility change cannot retract copies already downloaded. |
| [Collections](https://huggingface.co/docs/hub/collections) | Both personal and organization Collections can reference repositories owned by other users. Editing an organization Collection requires at least Write access. Private Collections are not public profile entries. | A personal YazSes Collection can curate the existing Spaces, dataset, paper and upstream models without transferring those repositories. Do not assume the repository-transfer redirect behavior also applies to a Collection. |
| [Organization access control](https://huggingface.co/docs/hub/organizations-security) | Contributor, Write and Admin are distinct roles; Write has broad repository permissions and Admin additionally manages organization membership. | Do not grant roles to contributors merely to let them propose a card correction. GitHub remains the contribution and review surface. |
| [Static HTML Spaces](https://huggingface.co/docs/hub/spaces-sdks-static) | A static Space uses `sdk: static` and an HTML entry point; the provider describes this hosting mode as free. A static Space can nevertheless contain scripts, embeds and build steps. | Use the existing synthetic demo, with local assets only and no external build dependency or optional OAuth integration. Free hosting is not proof of offline behavior or privacy. |
| [Trusted Publishers](https://huggingface.co/docs/hub/trusted-publishers) | Repository publishers issue short-lived, repository-scoped credentials; Write access is required to manage a publisher. GitHub repository, branch and workflow claims can constrain the identity. | Preserve the existing manual, owner-gated publish process for the separately approved product assets. This HCI playbook does not add a destination, trigger a run or authorize account changes. |
| [Two-factor authentication](https://huggingface.co/docs/hub/security-2fa) | The provider documents its account-level 2FA mechanism. | Keep 2FA as a project governance requirement; whether it is enabled on any specific account remains unverified. |
| [Model cards](https://huggingface.co/docs/hub/model-cards) and [Dataset cards](https://huggingface.co/docs/hub/datasets-cards) | The Hub has dedicated card documentation for models and datasets. | Retain the stricter project templates in section 4, including provenance, limitations and licensing review. A card alone is not a licence grant or a validation result. |

### 9.2 Observed repository state versus live state

At the baseline commit, [the publication manifest](../../huggingface/manifest.json)
records three personally owned product destinations (`showcase`, `benchmarks`,
`demo-space`), one organization card destination (`org-card`), and an approved
Collection with `owner: "yazses"`. The [public explanation](../../docs/hugging-face.md)
links that organization Collection. Sections 1 and 2 of this playbook remain
consistent with #698's default for **new** resources: personal ownership under
`mskazemi`. Existing organization assets need an explicit reconciliation decision;
the approved manifest entries are not an instruction to transfer or delete them.

The public `mskazemi` and `yazses` profile pages, the documented organization
Collection URL, anonymous Collection-list API requests for both owners, and the
personal showcase and benchmark dataset pages were attempted through web retrieval
on 2026-12-08 but did not return usable page content. This is an access limitation,
not proof of a 404, deletion, private visibility or service outage. The last
verified listings in section 2 remain dated 2026-11-05. No authenticated account,
runtime logs, credentials, current Collection identifiers, contents or owner roles
were inspected. Do not promote any artifact to newly verified live on this basis.

### 9.3 Recommendation for owner review (not approved)

| Option | Benefit | Cost/risk |
|---|---|---|
| Retain the existing organization Collection as canonical | No new Collection or changed links | Retains the discrepancy with the personal-first policy unless explicitly recorded as an exception. |
| Designate a dedicated personal Collection as canonical, retaining existing organization assets | Matches #698's default and #721's intended personal curation; no repository transfers necessary | Requires owner confirmation and verification of existing personal Collections; possible duplicated curation if both remain active. |
| Transfer or retire existing organization assets | May consolidate ownership | Higher disruption to existing references and permissions; requires a separate decision and rollback plan. |

Recommend the second option **only after owner review**. First inspect existing
personal Collections; reuse an appropriate dedicated one if present, rather than
creating duplicates. If the owner chooses a different option, document it as an
explicit decision in #698/#721 and reconcile the same canonical files. Do not
transfer or remove any existing artifact as part of this documentation issue.

### 9.4 Completion and implementation handoff

The documentary source check is delivered here. The following items remain open:

- Owner: select the canonical Collection and approve any exceptions to the
  personal-first default. Verify the actual account permissions and 2FA privately;
  record only the resulting approval and public identifiers, not credentials.
- Local implementer: after review, run `uv run --group docs mkdocs build --strict`
  and the repository's citation and private-tier tests at the exact proposed commit.
  Report the commands and actual outcomes. The earlier successful build does not
  validate this edit.
- Local implementer: for #721/#727, use anonymous read-only Hub metadata to verify
  the two owners' Collections and the manifest destinations. Record the observed
  UTC time, canonical identifier, visibility and result for each; distinguish an
  inaccessible response from a missing resource. No demo execution, upload,
  account changes or publish commands are needed for this check.
- Only after an explicit decision: prepare a separate scoped change if needed to
  reconcile the manifest, public links and launch matrix. Do not change
  `owner_approved`, create a Collection, trigger the publication workflow or
  publish an HCI artifact within #698. Keep #701's publication gate blocked until
  its independent evidence and owner review are complete.

No new Hub asset, account change, paid resource, user-data collection, deployment
or runtime dependency is part of this update. #698 remains open pending review
and the outstanding verification. This document proposes no product feature.
