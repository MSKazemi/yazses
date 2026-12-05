# Pre-publication privacy and release checklist (Hugging Face HCI artifacts)

Status: checklist and evidence report dated 2026-10-28; read-only. Part of epic #692 / issue #701.
The release-gate table was updated on 2026-11-05 for the merges of 2026-10-30. The A, B and C rows were re-checked against main @ `1698395d` on 2026-11-06 (static checks only, see "Re-check 2026-11-06" below).
Static checks, the asset list and the CSP considerations were added on 2026-12-05 on top of main @ `6ab07174` (see "Re-check 2026-12-05" below).
**This is a review gate, not an authorisation to publish.** Nothing here creates, uploads or
changes anything on the Hub. The account owner decides whether any artifact is published.

Scope: the static Space prototype (`examples/hci-hf-lab/`, PR #703, merged 2026-10-30), its draft
dataset card, and any model repository. The Space source was audited as it stood in the PR branch
on 2026-10-28; it is not on the Hub.

## How to read the status column

| Status | Meaning |
|---|---|
| PASS | A check ran and its result is recorded in the evidence column. |
| PASS (static) | Verified by reading the shipped files or by a test; not observed at run time on the Hub. |
| OPEN | Not done, or a recommendation nobody has applied yet. |
| N/A | The risk does not apply to this artifact, with the reason stated. |
| BLOCKED | Cannot be assessed until a dependency lands. |

## The release gate

Publication of any HCI artifact stays **BLOCKED** until all of these hold:

| Gate | State on 2026-11-05 (earlier state on 2026-10-28) |
|---|---|
| Static demo reviewed by the owner (#693, PR #703) | OPEN: PR #703 merged 2026-10-30 (merge commit `ad4b876b`); an owner review for publication is not recorded here. Was: BLOCKED, open draft |
| Publication playbook (#698) | BLOCKED: [drafted](HF_PUBLICATION.md), not reviewed |
| Model provenance inventory reviewed (#694, PR #704) | OPEN: PR #704 merged 2026-10-30 (merge commit `d81a1e1a`); an owner review for publication is not recorded here. Was: BLOCKED, open draft |
| Every OPEN row below resolved or accepted by the owner in writing | BLOCKED: A9, A10, A11, B1 and B5 are still OPEN (list as of 2026-12-05); no written acceptance recorded |
| ADR-030 alignment confirmed for a public release | OPEN: owner decision |

## A. Static Space audit

Threat model: a visitor opens the page. The risk is any data leaving the browser, any device
prompt, or any claim the page makes that it cannot keep.

| # | Risk | Mitigation in the artifact | Test or evidence | Owner | Status |
|---|---|---|---|---|---|
| A1 | The page asks for the camera or microphone, or uses another device API | Only synthetic fixtures are replayed; no `getUserMedia`, `MediaRecorder`, Bluetooth, HID, serial or USB use | `tests/test_hci_hf_lab.py::test_app_files_use_no_device_or_network_api` fails on any identifier in `FORBIDDEN_IDENTIFIERS`; a manual check over local HTTP on 2026-10-28 showed no permission prompt | maintainer | PASS (static) |
| A2 | A network request after load (fetch, XHR, WebSocket, beacon, EventSource, form post) | None of those identifiers appear in the shipped JS/HTML; there is no `<form>` | same test; the manual check listed 6 requests, all same-origin, and 0 console messages | maintainer | PASS (static) |
| A3 | An external script, stylesheet, font, image, iframe or embed | All assets are local (`fixtures.js`, `resolver.js`, `app.js`, `style.css`, `assets/logo.svg`); no web fonts, no `@import` | `test_index_loads_only_local_assets`, `test_app_files_have_no_external_urls`; a grep for `http(s)://` in the shipped `.html`, `.css` and `.js` files found none | maintainer | PASS (static) |
| A4 | Browser storage, cookies or fingerprinting by the demo | `localStorage`, `sessionStorage`, `indexedDB` and (since 2026-12-05) `document.cookie` are on the forbidden list; no analytics or telemetry code | same device/network test; grep above. The test covers only those four storage identifiers; fingerprinting and analytics code have no test of their own | maintainer | PASS (static) |
| A5 | The logo is not the canonical mark | `assets/logo.svg` must be byte-identical to `contrib/icons/yazses.svg` | `test_logo_is_the_canonical_icon` | maintainer | PASS |
| A6 | The fixtures contain real people's data | Hand-authored, `synthetic: true`, no identifiers; the schema rejects malformed or incomplete cases | `test_fixtures_parse_and_validate`, `test_validator_rejects_bad_fixtures`; the fixtures now use schema `1.0` (#699, PR #710); this audit read the `0.1-prototype` shape | maintainer | PASS (static) |
| A7 | The page implies a measured result, an accuracy figure or a product feature | The README and page say every number is simulated and every outcome is "Preview only - nothing was executed." EEG/EOG is a research proposal, never auto-accepted, no medical claim | `test_dataset_card_is_a_labelled_draft`, the resolver tests that EEG never auto-accepts; wording reviewed in the PR | maintainer | PASS (static) |
| A8 | A hosted Gradio or similar webcam/microphone UI is used instead | Not used: the Space SDK is `static` | `test_readme_front_matter_is_a_static_space` | maintainer | PASS (static) |
| A9 | A Content Security Policy blocks future regressions | None is set. A static Space cannot set response headers (not verified against current Hub documentation); a `<meta http-equiv="Content-Security-Policy">` with `default-src 'self'` would cover script, style, image and connect sources, but it cannot set `frame-ancestors` | no policy has been tried; static preconditions only, see "CSP considerations" below | maintainer | OPEN: recommendation, decide and test in the browser before adding |
| A10 | Hub-side behaviour: the Hub wraps Space pages and operates its own cookies and request logging | Outside the artifact's control. The page may say that **the demo** sends nothing; it must not say that visiting the Hub page is private | not examined | owner | OPEN: wording check at publication; compare the live page's Network tab with the local one |
| A11 | Runtime proof of no egress | The checks above are static plus one manual local run. No automated browser test blocks the network and fails on any request | none at run time; the wider source audit of 2026-12-05 is static and does not change this row | maintainer | OPEN: optional, a headless-browser check would turn A2 and A3 from static into observed |
| A12 | A reference to an asset or linked host is added to a page's markup without review | "Asset and linked-host list" below | `test_701_the_gate_document_lists_every_asset_and_linked_host` compares the markup of the two `index.html` files with the list; `test_701_a_new_asset_or_host_is_missing_from_the_document` is its negative case. Not guarded by the list: references made only from stylesheets, scripts, SVG files or inline CSS, other HTML files, and code or package dependencies | maintainer | PASS (static) |

### Re-check 2026-11-06 (main @ `1698395d`, static only)

Command: `uv run python -m pytest tests/test_hci_hf_lab.py tests/test_hf_preflight.py -q` gave 257 passed (exit 0).
`node examples/hci-hf-lab/resolver.test.js` passed. The `grep -rn -E "https?://"` below found no hits in the lab's shipped files.

| Rows | Result on 2026-11-06 | Evidence |
|---|---|---|
| A1-A4 | unchanged, PASS (static) | `test_app_files_use_no_device_or_network_api`, `test_app_files_have_no_external_urls`; new `test_701_current_trees_pass_the_static_privacy_audit` repeats the scan over the whole `examples/hci-hf-lab` tree |
| A3 (showcase) | new: PASS (static) for `huggingface/showcase`: no external script, stylesheet, image, frame or form, no remote CSS, every referenced asset exists. It has outbound `<a href>` links and one canonical `<link>`, which transmit nothing until followed | same test, `allow_outbound_anchors=True` |
| A5-A8 | unchanged | existing tests listed in each row |
| A9 | still OPEN: neither page has a CSP meta tag; the reason is the one in the row (a static Space cannot set headers, a meta tag is a recommendation not yet browser-tested) | `test_701_csp_is_present_or_its_absence_is_documented` keeps this row OPEN while no CSP exists, and requires `default-src 'self'` if one is added |
| A10, A11 | still OPEN: needs the live Hub / a headless browser; nothing here observes a runtime network request | none |
| B1-B6, C | unchanged; B1 and B5 remain owner decisions | rows above |
| Negative checks | new: an injected external script, `fetch(`, `getUserMedia`, remote `@import`, unknown asset URL and a missing README licence each make the audit fail | `test_701_audit_fails_on_injected_regressions`, `test_701_showcase_audit_fails_on_an_injected_external_script` |

This re-check is static. It is not a Hub runtime network-inspector result, and it does not approve publication:
the release gate above stays BLOCKED.

### Re-check 2026-12-05 (static only, on top of main @ `6ab07174`)

All of this is in `tests/test_hci_hf_lab.py`, uses the standard library only, and reads source files.
No browser loaded a page, no network was blocked or inspected, and nothing was observed on the Hub.

| Rows | Added | Negative cases |
|---|---|---|
| A1-A4 | The audit now parses HTML and SVG markup, so unquoted references, `srcset`, `<base>`, SVG `href` and CSS in a `<style>` element or attribute are seen. It also fails on `capture`, an `allow` that delegates camera, microphone or screen capture, `ping`, meta refresh, a protocol-relative URL string in JavaScript, and the identifiers `getDisplayMedia`, `RTCPeerConnection`, `WebTransport`, `serviceWorker`, `geolocation` and `document.cookie` | `test_701_audit_fails_on_injected_regressions` |
| A6 | Negative cases only for a missing or different fixture licence and a missing `provenance` or `generator` (the validator already rejected these); new: the manifest must mirror `license`, with negative cases for a manifest that drops or changes `schema_version`, `synthetic`, `license` or `consent` | `test_validator_rejects_bad_fixtures`, `test_701_a_manifest_without_a_mirrored_field_is_rejected` |
| A9 | Neither page has an inline script or style, an event-handler attribute or a `javascript:` URL, and no shipped lab script contains `cssText` or sets a `style` attribute | `test_701_a_csp_blocker_is_reported` |
| A12 | Asset and linked-host list, for what the two `index.html` files reference | `test_701_a_new_asset_or_host_is_missing_from_the_document` |
| C (overclaim) | A short phrase scan over the `.md`, `.html`, `.js` and `.py` files of `examples/hci-hf-lab` and `huggingface/` (`*.test.js` excluded) | `test_701_an_overclaim_is_reported`, `test_701_honest_wording_is_not_reported` |

Limits of these checks: an address assembled at run time, an obfuscated identifier or an escaped CSS
URL is not seen. The phrase scan covers only the patterns in `OVERCLAIMS` (mind or thought reading,
"clinically validated/proven/tested/approved", "FDA approved/cleared", "medical grade", a percentage
stated as accuracy). A negation anywhere earlier in the same sentence, within the 60 characters before
the phrase, lets it through, even when it negates something else: commas and dashes do not end the
sentence here ("No setup, FDA approved" passes). The scan does not judge any other claim, so wording
still needs human review at each change.

### Asset and linked-host list

What the markup of each page's `index.html` references; the test compares only that with the lines
below. It does not guard references made only from stylesheets, scripts (for example
`new Image().src` or `require()`), SVG files or inline CSS, other HTML files, or dependencies. The
A1-A4 audit flags some remote addresses in those files but keeps no list. The rest of this paragraph
and the notes under the list were read from the source and are not enforced by the list test.
The two stylesheets contain no `url()` or `@import`, and both
use font names resolved on the visitor's machine, so no web font is fetched. Neither page has a
third-party script, stylesheet, image or font.

```text
hci-hf-lab loads: app.js, assets/logo.svg, fixtures.js, resolver.js, style.css
hci-hf-lab links to (not loaded): nothing
showcase loads: assets/logo.svg, assets/settings-window.png, styles.css
showcase links to (not loaded): arxiv.org, github.com, huggingface.co, mskazemi.com
```

- The showcase hosts are outbound `<a href>` links plus one canonical `<link>`.
- `fixtures.schema.json` (`$schema`, `json-schema.org`) and the SVG namespace (`www.w3.org`) are
  identifiers written as URLs; the page does not load them.
- The lab folder also holds files the page does not load: documentation, the schema and manifest,
  `eval/` and the `*.test.js` files. The JavaScript tools among them use Node built-ins (`node:test`,
  `node:assert`, `node:fs`, `node:path`, `node:vm`, `node:crypto`) and each other; the lab ships no
  package manifest.
- `huggingface/space-demo/` is a hosted Gradio app, not a static page. It processes audio on Hugging
  Face infrastructure and is outside the A rows and this list; its dependencies are in its
  `requirements.txt`.

### CSP considerations (row A9, no policy added)

A candidate for both pages, **not tried in any browser**:

```html
<meta http-equiv="Content-Security-Policy" content="default-src 'self'; connect-src 'none'; object-src 'none'; base-uri 'none'; form-action 'none'">
```

- In favour: the source scan finds nothing inline that a `'self'`-only script and style policy blocks.
- `app.js` positions the simulated desktop through `element.style.<property>` writes. Under the CSP
  specification these are not style attributes, but that has not been observed here.
- The lab README says opening `index.html` over `file://` works. How `'self'` matches under `file://`
  was not tested, so a policy could break that path.
- What the Hub adds around or into a static Space page, and which headers it sends, was not examined (A10).
- In a meta tag `frame-ancestors` is ignored. `base-uri` and `form-action` do not fall back to
  `default-src`, so they are named. The tag only governs what follows it, so it belongs at the top of `<head>`.
- A policy does not stop a visitor following a link and is not proof of no egress (A11).
- Before adding one: load both pages over HTTP and `file://` with the console open, use every control,
  and repeat on the Hub. `test_701_csp_is_present_or_its_absence_is_documented` requires
  `default-src 'self'` in any policy added.

Reproduce the static checks:

```sh
uv run python -m pytest tests/test_hci_hf_lab.py -q
node examples/hci-hf-lab/resolver.test.js
grep -rn -E "https?://" examples/hci-hf-lab/index.html examples/hci-hf-lab/*.css examples/hci-hf-lab/*.js
```

Reproduce the manual check: serve the folder (`python3 -m http.server -d examples/hci-hf-lab 8000`),
open it in a browser with the Network and Console panels open, reload, and use every control.
Expected: only same-origin requests, no permission prompt, no console message. Repeat on the live
Space after publication; requests to the Hub's own domains for the surrounding page are the Hub's.

## B. Dataset card and model repository audit

The only dataset candidate is the synthetic fixture set. No model repository is planned: the
project does not redistribute upstream weights.

| # | Risk | Check | Status |
|---|---|---|---|
| B1 | A licence is granted by an agent rather than the owner | `DATASET_CARD.draft.md` is a labelled draft, not for upload. Its front matter and body, the lab README and `fixtures.js` already state Apache-2.0; stating it in the files is not the owner's approval to publish the fixtures under it | OPEN: owner decision |
| B2 | The card names a revision, hash or result that was not measured | The draft contains no model revision or measured result; real revisions belong in the provenance inventory (#694) | PASS (static) |
| B3 | Upstream licence or consent mismatch on anything redistributed | Nothing upstream is redistributed. For context, the inventory records that the Systran conversions declare `mit` while the upstream `openai/whisper-*` cards declare `apache-2.0`; that matters only if the project ever re-uploads a conversion | N/A for the Space and fixtures; recorded in #704 |
| B4 | Real human data in a published dataset | Fixtures contain no audio, transcripts, face or eye video, voiceprints, learning-corpus material, EEG or EMG recordings | PASS (static): A6 |
| B5 | Ability to withdraw | Setting a Space or dataset to private, or deleting it, takes it off the public Hub. Copies already fetched, mirrored or indexed by third parties may persist, so treat publication as irreversible in effect and publish nothing that would need withdrawing | OPEN: the unpublish and rollback steps are drafted in [HF_PUBLICATION.md](HF_PUBLICATION.md) section 6, not yet reviewed |
| B6 | Instructions embedded in a third-party model card or file are followed | No third-party model is loaded or fetched by the demo | N/A for the static Space; see the last row of C |

## C. Negative and abuse cases

| Case | Covered by | Status |
|---|---|---|
| Simulated sensitive content in a fixture | `test_validator_rejects_bad_fixtures` rejects malformed or incomplete cases; there is no automated detector for personal data in free text, and the fixtures are hand-written | PASS (static), limited |
| Attempted network call or camera permission added later | The forbidden-identifier test and the markup audit fail the build; `test_701_audit_fails_on_injected_regressions` | PASS (static), limited to the listed forms |
| An unknown external script, stylesheet, font or asset added later | `test_index_loads_only_local_assets`, the source audit and the asset list (A12) | PASS (static), limited: remote addresses in the forms the audit reads; a new local asset or dependency is listed only if `index.html` markup references it |
| Missing manifest, licence or front matter | `test_readme_front_matter_is_a_static_space`, `test_dataset_card_is_a_labelled_draft`, `test_validator_rejects_bad_fixtures`, `test_701_a_manifest_without_a_mirrored_field_is_rejected`; model manifest licence cases are in `tests/test_model_manifest.py` | PASS (static) |
| An overclaim ("mind-reading", clinical, accuracy) reintroduced | `test_701_publishable_text_makes_no_listed_overclaim`, a narrow phrase list | PASS (static), limited: listed phrases only; review wording at each change |
| Untrusted Hugging Face model instructions | No code path to test: the static lab loads no model and reads no model card. The hosted demo's `app.py` passes a fixed model name to `WhisperModel` and shows the transcript; neither it nor `validation.py` opens a model card or treats model repository text as instructions. What the libraries do inside that call was not audited | N/A; reassess if any code starts reading model repository text |

## D. What this report does not establish

- Nothing was observed on the Hub; the Space is not published.
- The only run-time evidence is one manual local check. The rest is static analysis and tests.
- The Hub's own data practices were not reviewed.
- Accessibility and the resolver's design choices are covered by the prototype's own tests and
  review in #693, not here.

## Cross-references

Epic #692; prototype #693 (PR #703, merged 2026-10-30); provenance #694 (PR #704, merged 2026-10-30); fixtures #699;
publication playbook #698 ([HF_PUBLICATION.md](HF_PUBLICATION.md)); egress inventory ADR-019; `AGENTS.md`; direction ADR-030.
