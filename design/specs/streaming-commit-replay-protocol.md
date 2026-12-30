# Specification: deterministic streaming commit and endpoint replay

**ID:** research-spec-streaming-replay-v1  
**Status:** Proposed policy, not accepted (written 2026-11-03). The test-only R0 oracle and R1 fake-screen tests are implemented; no runtime policy here is (see §6 and §9.1)  
**Tracker:** [#796](https://github.com/MSKazemi/yazses/issues/796)  
**Research:** [assessment](../research/2026-11-03-streaming-endpointing-and-commit-safety.md)  
**Proposed decision:** [ADR candidate](../research/2026-11-03-proposed-adr-streaming-delivery-boundary.md)  
**Fixtures:** [JSONL v1](../research/fixtures/streaming-replay-v1.jsonl)

No implementation, default/config/CLI change, model acquisition, or platform validation is authorized by this document.

## 1. Goal and scope

Prove safety at the **boundary between provisional ASR and external application text**, especially for long thinking pauses and staged review. Isolate a **pure event state machine** from the real model/audio/injection code, run synthetic traces, and compare it to an instrumented current-path adapter without modifying a real user's target. An existing functional failure may be a valid, visible red test; never rewrite the oracle to make a buggy implementation pass.

Not in scope: novel ASR model, punctuation quality model, full editor integration, new runtime streaming pipeline, automation of real user interaction, actual agent submission, model download, cloud benchmark or change of the accepted ADR-030 freeze.

## 2. Event schema (all durations are integer milliseconds)

Each JSONL record is independent; fields `id`, `description`, `mode`, `events`, `expect` are mandatory:

- `mode`: `{"activation":"hold"|"handsfree","staged":boolean,"streaming":boolean}`.
- Events are monotonic in `t_ms`, sorted by (`t_ms`, array order); each has `kind`.
- `hold_start`: begins burst; `audio` may carry synthetic `duration_ms` and `energy_band` only.
- `hypothesis`: full model hypothesis `text`, not a delta; optional `decode_id`; every hypothesis is **provisional**.
- `pause`: silence/thinking gap; length in `duration_ms`, not a completion order.
- `hold_release`: finalization permission for `activation=hold`; `handsfree_stop` for the **separately opted-in** control.
- `final_decode`: full `text` from authoritative decode; cannot finalize earlier than release/stop.
- `target`: synthetic `focus_id`, `caret_version`, `editable` flags; their changes invalidate assumptions about a live partial's safe removal.
- `stage_commit` and `stage_discard`: explicit staged user actions, separate from speech ending.
- `late_partial`: delayed partial that arrives after a release or seal.
- `failure`: category `decode`, `inject_before_effect`, `inject_after_partial_effect`, or `target_lost`; never infer rollback from a thrown exception.
- `expect`: `target_writes` list of final external strings, `staged_chunks` list after all events, `finalizations` integer, `no_pre_release_writes` boolean, `no_forbidden_deletions` boolean, optionally `known_defect`. A test comparing against the *proposed policy oracle* must not consider current implementation green by default.

**No real speech, identifying window title, code from a private workspace, or user transcript belongs in fixtures.** Use synthetic English tokens, abstract target IDs and integer timestamps.

## 3. Oracle rules

This section states the proposed rules. The implemented reducer (`src/yazses/stt/streaming_replay.py`) covers them only in part: its `_State` has no `burst_id`, `stable_prefix` or `review_chunks` field by those names and never enters `final_ready` (§9.2 lists the consequences).

A pure `ReplayState` holds `phase` (`idle`, `recording`, `released`, `final_ready`, `staged_pending`, `sealed`), `burst_id`, `last_hypothesis`, `stable_prefix`, `target_snapshot`, `review_chunks`, and an `external_writes` log. State transitions are deterministic: no sleeping, subprocesses, clocks, NumPy, model download or I/O in the pure reducer.

1. `hold_start` opens a unique burst only from idle/sealed; duplicate start is rejected without changing state.
2. Each `hypothesis` may update the private preview and computed LocalAgreement-2 prefix but **never** `external_writes` when staged is on.
3. A `pause` may record interval duration; cannot finalize a physical hold.
4. `hold_release` (or opted-in `handsfree_stop`) changes permission to finalize **once**. Repeated releases and stale final decodes cannot cause duplicate external writes.
5. `final_decode` after release produces an *authoritative candidate*, not a command. Classification, gates, empty results, target health and staging must be evaluated before deciding on writing. In staged mode append one final chunk (nonempty) and do not write; in ordinary mode write exactly once only if approved and target remains valid.
6. `stage_commit` writes reviewed buffered text at the explicit action, provided the target is eligible; if injection fails, the text remains buffered or the result is flagged **indeterminate** when some side effects may have happened. Do not silently replay an indeterminate commit.
7. After `sealed`, `hypothesis`/`late_partial` cannot write to target. A focus/caret change invalidates any deletion authorization; the replay oracle never blindly erases target content.
8. A `final_decode` before an authorized stop is invalid and never counted. Missing, duplicate, late, corrupt, or failed decoder events preserve the safe boundary.

The independent oracle concerns *safe delivery*. Quality metrics for partial stabilization use a separate pure function driven by successive hypothesis strings; do not let a stable prefix create an extra delivery permission.

## 4. Mandatory deterministic negative cases

| ID | Situation | Expected safe outcome |
|---|---|---|
| SR-001 | 18-second held-key thinking pause and full prompt after it | no early finalization; one final on release |
| SR-002 | staged+streaming with multiple partials | no external write; final chunk staged; explicit commit types once |
| SR-003 | stable prefix regresses from one equal-length token to another | private preview can correct; no external deletion |
| SR-004 | two partial updates before poll consumption / overwritten pending slot | no lost/duplicated final; count missing updates as churn/coverage warning |
| SR-005 | a late partial arrives after release | sealed path drops it |
| SR-006 | focus or caret changes during speech | no destructive cleanup; final target delivery gated |
| SR-007 | final decode empty or rejected by gate | no new external write; provisional output never leaked |
| SR-008 | injection fails after unknown partial effects | indeterminate, not a blind retry or false success |
| SR-009 | repeat release / repeat final event | zero duplicate final deliveries |
| SR-010 | 120-second prompt with several pauses | no time/length-induced auto-finalization; bounded policy/resource instrumentation required |
| SR-011 | partial text contains astral Unicode, combining mark, RTL sequence | never use Python `len(text)` alone as caret/delete proof |
| SR-012 | hands-free pause with explicitly opted-in stop | only that control's authorized stop may finalize; not silently substitute for physical hold |
| SR-013 | staged commit fails before side effects | buffer retained; future explicit user retry possible |
| SR-014 | a command-intent final decode after provisional text | zero unapproved target writes |
| SR-015 | a no-editable-target gate after provisional text | no leakage; no blind cleanup |
| SR-016 | a prior user-written target prefix exists | never delete/replace that prefix under replay |

## 5. Metrics and measurement definitions

**Safety (must be exact):** forbidden writes per 1,000 traces; deletion/overwrite outside an owned known-safe span; duplicate final writes; late writes after seal; premature physical-hold endpoints; staged leaks; unresolved indeterminate delivery. All must be **zero** for the safety-gate fixture suite. A zero result on synthetic fixtures is **not** a statistical upper bound on real app failure probability.

**Live-preview quality:** first stable-prefix availability, prefix churn as sum of characters retracted/changed between successive hypothetical committed prefixes, stale preview character-time (time × incorrect visible characters), suffix missing rate from a one-slot consumer, and # repeated full decodes. Report both word-based and character-based comparison; distinguish CJK/RTL/grapheme cases.

**Performance:** onset-to-first-useful-private-preview; release-to-final-authorized-delivery p50/p95; total decode CPU seconds / captured-audio seconds; peak RSS; decoder count per minute; long-prompt drop/failure rate. Compare batch-off and streaming-on with the **same device, model hash, data and host**, including a no-preview baseline.

**Accuracy:** original reference and raw/normalized WER/CER at utterance level; timeouts or failed runs count as failures, not excluded. Stratify by model, language, pause duration, prompt length, CPU, operating system, injector and editor class. No accuracy numbers are reported in this spec.

### 5.1 SAPC2 equivalents (definitions only, added 2026-11-20)

The second Speech Accessibility Project Challenge (SAPC2, NeurIPS 2026 competition track) defines the latency vocabulary for its streaming dysarthric-ASR track. YazSes adopts the *definitions* so a streaming result can be stated in the field's terms. No existing metric above is renamed; the SAPC2 names sit beside them.

**Source, as read on 2026-11-20:** the [SAPC2 website](https://xiuwenz2.github.io/SAPC2-website) (Track 2 latency section) and the [NeurIPS 2026 competition page](https://neurips.cc/virtual/2026/competition/137691); reference implementation `utils/compute_latency.py` in [xiuwenz2/SAPC-template](https://github.com/xiuwenz2/SAPC-template) at commit `43a5e5f074ae7793cc8cd96016048711ec94d9dc` (repository head, 2026-10-01; last change to that file `b0ebbf1b`, 2026-09-07, "add the updated latency metric TTFT-stable"). The definitions may change before the NeurIPS 2026 results; re-read and re-pin before quoting any SAPC2-equivalent number. At that commit the module docstring still shows the older TTFT without the speech-start offset; the code and the website agree on the offset form used below.

**SAPC2 timing points.** `audio_send_start_time` is when the first audio chunk is sent. Audio is fed at real-time pace. `audio_end_oracle_time = audio_send_start_time + audio_duration_sec`. `mfa_speech_start` is a per-utterance forced-alignment speech onset, in seconds from the start of the file, taken from the challenge manifest. Each partial callback is a timestamped event. `final_visible_time` is the moment the recognizer's final text is returned.

**Named measurement points added by this section.** These are computed from the existing §2 event schema plus one out-of-band reference, so the JSONL schema and `ReplayState` are unchanged:

- `speech_onset_ref_ms`: the oracle speech onset for a trace. It comes from the evaluation manifest, never from a replay event and never inferred from a hypothesis. If it is absent, TTFT and TTFT-stable are not reported for that trace.
- `first_nonempty_hypothesis_ms`: `t_ms` of the first `hypothesis` whose `text` is non-empty after whitespace stripping. If every hypothesis is empty, use the last one (SAPC2's "or last" fallback).
- `first_word_settled_ms`: computed after the fact from the sequence of `hypothesis` events plus the authoritative `final_decode`. Scan backward from `final_decode`. The result is the earliest `t_ms` from which the first whitespace token equals the final text's first token in every later event. If the final text is empty, it is the `final_decode` time. This is a retrospective quality point. It is **not** the LocalAgreement-2 stable prefix and grants no delivery permission (§3, last paragraph).
- `release_to_final_decode_ms`: `final_decode.t_ms − hold_release.t_ms` (or `handsfree_stop`). It stops at the recognizer's final text, before any classification, gate, staging or injection. It is therefore never larger than the existing release-to-final-authorized-delivery.

| SAPC2 metric (exact name) | SAPC2 definition | YazSes measurement point | Notes |
| --- | --- | --- | --- |
| TTFT (Time To First Token) | `first_non_empty_partial_time − (audio_send_start_time + mfa_speech_start)` | `first_nonempty_hypothesis_ms − speech_onset_ref_ms` (new) | Nearest existing point is onset-to-first-useful-private-preview. That point measures from the burst onset (`hold_start`) and requires a *useful* preview, so it is not the same number. SAPC2 now ranks on TTFT-stable rather than TTFT, because a system can game raw TTFT by guessing an early word. |
| TTFT-stable | `first_stable_partial_time − (audio_send_start_time + mfa_speech_start)`, where the stable time is "the earliest time at which a system's first word has already settled to its final value" | `first_word_settled_ms − speech_onset_ref_ms` (new) | Differs from the existing first stable-prefix availability. That point is the live LocalAgreement-2 prefix. TTFT-stable is a first-word, after-the-fact settle time. |
| TTLT (Time To Last Token) | `final_visible_time − audio_end_oracle_time` | `release_to_final_decode_ms` (new). In hold mode, `hold_release` is the end of captured audio. | Existing release-to-final-authorized-delivery = TTLT + gate/staging/injection time. In the batch path, the `decode_ms` that `src/yazses/stt/latency.py` summarises is the decode part of TTLT only, a lower bound that excludes release-to-decode-start. |
| P50 (ranking statistic) | Median across utterances, reported in ms. The toolkit's JSON fields are in seconds (`ttft_sec`, `ttlt_sec`). | p50 of the per-trace values above | `stt/latency.py` uses **nearest-rank** percentiles. The SAPC2 toolkit uses **linear interpolation**. Any SAPC2-equivalent report states which method it used. The medians differ when n is even. Higher percentiles generally differ. |
| P90 | Optional, informational, not used for ranking | p90 of the same per-trace values | YazSes reports p95 elsewhere. Keep p95 and add p90 only in a SAPC2-equivalent table. |
| Pareto latency | Mean of the TTFT-stable P50 and the TTLT P50; non-streaming ASR is assigned infinity | Mean of the two rows above | The default YazSes path (`[streaming]` off, hold-to-talk batch decode) has no partials. In SAPC2 terms its Pareto latency is **infinite**. Do not report a finite SAPC2-style TTFT for it. |
| Real-time factor | Not defined by SAPC2 | Existing "total decode CPU seconds / captured-audio seconds" | No SAPC2 equivalent. Do not label it as one. |

The Track 2 rejection rules are submission-validity checks, not latency metrics: a stable sentence-prefix match rate below 1/3, and a first word settled before speech begins on more than 5% of utterances. The second rule matches a sanity check worth running on `first_word_settled_ms < speech_onset_ref_ms`. Neither is adopted as a YazSes gate.

**Data boundary.** YazSes imports SAPC2 *definitions only*. The SAPC corpus, the gated Hugging Face mirror, the streaming dev subset, the forced-alignment manifests and any per-utterance partial-result files are covered by the Speech Accessibility Project data use agreement. None of them may enter this repository, its fixtures, CI, or a third-party coding agent. The `SAPC-template` repository published no licence at the commit above, so its code is not vendored or copied either. Any implementation of these points is written independently from the definitions in this section. Under [ADR-v2-150](../adr/adr-v2-150-evaluation-evidence-and-research-consent.md), results on the §2 synthetic fixtures are `synthetic` evidence. They may be described as *using SAPC2-equivalent definitions*, never as SAPC2 or leaderboard results. A result on SAP speech would be `research` evidence and needs its own named protocol and an institution's signed data use agreement. That is outside this spec.

## 6. Evaluation plan and reproducibility contract

**Phase R0: pure oracle** (implemented: `src/yazses/stt/streaming_replay.py`, `tests/test_streaming_replay_oracle.py`) — parse JSONL fixtures, schema-validate, reduce each trace, and assert all expected outputs and invariants. Report per-fixture result, evaluated revision SHA, fixtures SHA-256 and Python version; never use `or True` test assertions.

**Phase R1: adapter to existing classes** (implemented in `tests/test_streaming_fake_screen.py`, with strict xfails for the open gaps) — drive the current `StreamingEngine` using a deterministic fake decoder; drive `StreamingInjector` with a fake screen that models success, partial effects, focus change, and failure. Use explicit scheduling barriers rather than sleeps for poll/commit races. Prove the staged-path defect by asserting *current observed behavior* separately from the *desired oracle*. Do not conceal an intentionally red test in CI.

**Phase R2: candidate safe design** (not implemented; the daemon now removes partials after a stage-only burst, which is cleanup and not the suppression described here) — after approval only, implement the minimal staged-path suppression with no API additions; add an end-to-end daemon + fake-target regression for `streaming=true, staged=true`, then test error/abort/empty-final/command/target-guard paths. No user-facing switch added.

**Phase R3: validation + benchmark** — only after passing pure gates, run a safe dedicated editor harness (never a live terminal or private text); obtain named OS/hardware reports for X11, Wayland GNOME/KDE, macOS and Windows individually, distinguish preview from verified. Publish machine metadata, models/licenses/hashes, data provenance, raw aggregate JSON, failures and honest confidence intervals.

**No acceptance of a runtime change** until ADR owner approval, a separately tracked delivery item and green offline regression suite. Preserve legacy `[streaming]` disabled default. R0 and R1 tests are committed; the later phases and the §9 vectors are *proposals*. No result should be reported as executed unless it was actually run.

## 7. Security, privacy and license gates

- No network, telemetry, cloud API, recording upload, new on-device model or extra package required for R0/R1.
- Generated fixtures must contain no participant speech, developer secrets, real transcripts or sensitive editor text.
- Logs store timings, state transitions, synthetic IDs, lengths and failure classes only; plaintext transcript logs must be controlled by the existing local log/debug policy, never forwarded to an outside telemetry endpoint.
- Pin existing dependencies and upstream model provenance before R3; see research note license ledger. Separate licensing review required before any new weights or third-party runtime are included.
- Distinguish `[C]` audited implementation, `[H]` historical measurement, `[P]` upstream evidence and `[U]` unverified inference in all reports.

## 8. Stop / go criteria

**GO on research only:** pure fixture schema and deterministic oracle tests reproducible, staged+streaming conflicting path documented, historical #153 regression retained, no unintended egress. **NO-GO runtime:** any unaccounted character deletion, staged leak, duplicate final, partial after seal, or uncertain focus/selection recovery. **NO-GO default change:** absent maintainer's separate explicit decision and platform/quality evidence.

See [ADR-030](../adr/adr-030-agent-era-direction.md) and [milestone policy](../milestone-policy.md): #796 remains an evergreen research issue with no milestone.

## 9. December conformance audit: multi-burst session and delivery receipts (2026-12-08)

**Status:** proposed research addendum, not an accepted ADR or implementation authorization.
Audited public main at `80906807a417e93e7ad1f37707c616d35744bfa6`; the statements about
current code were re-read against `ad0420a7aaf591a1c588030e513ce8cf97717137` on 2026-12-25 (code reading only; line
numbers below are at that commit). Issue #796; coordinate
[#802 (long-prompt UX)](https://github.com/MSKazemi/yazses/issues/802) for interaction
design, #793 for measurement and #792 for runtime provenance. This section does
not change v1 fixtures, production code, existing public APIs or the numbered ADRs.
The focus, caret and cursor-unit cleanup decision has its own, also unaccepted,
[decision packet](../research/2026-11-06-streaming-commit-cancel-focus-policy.md).

### 9.1 What is already implemented, and what is not

The earlier R0/R1 proposals are no longer entirely unimplemented. These are
source/test inspections at the re-read commit, **not executed test results**.

| Evidence | Observed progress and residual boundary |
|---|---|
| [streaming_replay.py](../../src/yazses/stt/streaming_replay.py) and [oracle tests](../../tests/test_streaming_replay_oracle.py) | R0 pure reducer, validation of 16 frozen JSONL traces, mutation tests, explicit indeterminate result. This is a desired-policy oracle, not the live daemon. It has a single phase, release timestamp and last delivery, not a multi-burst/session identity. |
| [fake screen](../../tests/test_streaming_fake_screen.py) | R1 models overwritten partial deltas, changed focus/caret, different cursor units and partial-effect failures. Strict xfails deliberately preserve unresolved safety gaps; keep them, not hide or loosen them. |
| [staged/streaming interaction tests](../../tests/test_staged_streaming_interaction.py) and daemon _stage_or_commit branch | Since the November finding, the stage-only path now cancels typed partials; several other consumed/gated paths also cancel. The tests explicitly expect backspaces after partials were injected. This repairs a cleanup omission, **not** the no-external-preview promise. The initial leakage and blind-cleanup hazard remain possible. |
| [streaming engine](../../src/yazses/stt/streaming.py) and [restart tests](../../tests/test_streaming_restart_single_loop.py) | Stop tokens retire previous decoding loops and prevent stale publication after a restart. The partial channel still stores one pending delta; two updates before a poll can overwrite the first. The backend call is outside the state lock; a stop token is not proof that an in-flight call completed or that two generations never overlap backend work. `commit()` waits at most 2 s for the loop before its own decode, and a decode exception is returned as an empty string, so a failed final decode looks like silence. |
| [streaming injector](../../src/yazses/inject/streaming.py) and [#153 regression](../../tests/test_streaming_duplication_reproducer.py) | A lock and sealed bit serialize partials with correction and stop late partials on that object. The seal is not a guard against a second call to commit(), nor proof of safe ownership in an external editor. The historical X11 timeout reproducer must remain unchanged; no claim that #153 has recurred. |
| [staged buffer](../../src/yazses/staged/buffer.py) and [staged daemon tests](../../tests/test_staged_daemon.py) | The real buffer holds multiple chunks, uses language-aware joining and removes one chunk on undo. commit() takes and clears chunks before external delivery. The IPC handler restores a single joined chunk when inject() raises, but does not distinguish failure before effect from possible partial effect; its source explicitly notes the absence of the target guard on this path. Spoken commit follows a different, guarded path. The spoken commit also takes the chunks first and nothing puts them back: if Field-Aware then refuses the destination or `inject()` raises, the buffer is already empty. (The no-text-target guard in its default `clipboard` mode copies the text instead.) `send-to` is a third consumer of the buffer (ADR-031): it discards the chunks only after a successful hand-off. These are source-level gaps for a future reviewed safety change, not measured incidents. |

Additional daemon evidence, in `src/yazses/core/daemon.py`: hold start (4912-4946)
starts the engine, injector and partial poller whether or not staged mode is on; with
redaction in `mask` mode the poller (7833-7861) types nothing live. Hold end
(5239-5259) stops the poller with a bounded join and asks the decode loop to stop;
`use_streaming` (5535-5539) requires a stream injector; the streaming final decode
(5616-5618) calls `StreamingEngine.commit()` instead of
`transcribe`/`transcribe_words`, so several batch-only features are skipped
(5545-5599). The stage-only return cancels partials at 6460-6464 through
`_cancel_stream_partials` (7692-7702). A minimal staged-streaming suppression design
must therefore check the final decode path, audio provenance and other gated
features; merely toggling a flag is not an established behavior-preserving fix. No
production change is proposed here.

**Recording cap (added to main after the December audit, #1020).** Reaching
`[audio] max_record_seconds` (default 300) now closes the microphone
(`_end_capped_hold`, 5105-5156). A face-switch, biosignal or tap-latched turn is then
finalized and delivered **without a release event**. A keyboard hold keeps its clip,
stops partial decoding, and is delivered at key-up; partials already typed stay in
the target until then. Reading `_on_hold_start`, if that key-up never arrives the
next press discards the kept clip and, with streaming on, replaces the old
`StreamingInjector` without calling `cancel()` on it, which would leave the earlier
partials in the target. That last point has not been reproduced or tested here.
Neither v1 nor the vectors in §9.6 model a cap.

### 9.2 Why v1 cannot certify a whole long-prompt session

The frozen fixtures test valuable individual examples. Keep their reviewed SHA
and existing expectations as a regression suite. They cannot establish
multi-burst correctness for the following reasons, read directly from the
reducer:

- hold_start is accepted only from idle/sealed, but after a staged final the phase
  is staged_pending. A second ordinary hold while a chunk is pending is ignored.
  The actual staged buffer supports this workflow.
- Events carry no mandatory burst ID or delivery-attempt ID. A final result
  from an old burst arriving during a newer released burst cannot be attributed
  reliably. One global release timestamp is also insufficient for per-burst
  pre-release-write accounting.
- Target validity checks the current snapshot against the initial one; a
  transient A-to-B-to-A change is not latched. Default empty target identity
  is treated as editable in the oracle. Unknown identity is not proof of
  a valid target in the proposed strict policy.
- stage_commit uses a plain space join. The live staged buffer has CJK/punctuation
  joining; the oracle is a control-flow model, not an independent proof of
  composed text fidelity.
- A failure revokes a matching text entry in the writes log rather than
  referencing a unique attempt; a partial-effect failure sets indeterminate,
  but the taken staged chunks are not retained as a distinct recovery object.
  Successful earlier writes with the same text must not be retroactively
  erased from evidence. A failed operation may have real effects.

Treat these as **gaps in the proposed-policy model**, not new production bugs
by inference. An independent pure test can demonstrate the gap before any
oracle extension is accepted.

### 9.3 Source-checked semantics

Primary references retrieved on 2026-12-08:

- Machacek, Dabre and Bojar, [Turning Whisper into Real-Time Transcription System](https://aclanthology.org/2023.ijcnlp-demo.3/),
  DOI 10.18653/v1/2023.ijcnlp-demo.3 (2023), evaluates LocalAgreement for
  simultaneous transcription. Its reported latency is not a desktop
  injection or modest-CPU YazSes measurement. Agreement of successive
  hypotheses is an ASR stability signal, not a user's delivery authorization.
- [Moonshine transcription event documentation](https://moonshine-voice.readthedocs.io/en/latest/using/transcription/)
  describes stable line IDs, changes before LineCompleted and completed
  segments on pauses or stop. For a future experiment, the previously
  resolved [v0.1.6 source commit](https://github.com/moonshine-ai/moonshine/tree/d8d8fa29d05ca67441a7719e70099f9f48917a93)
  must be matched to the actual wheel and model. Latest docs are descriptive,
  not proof of the older installed behavior. A model line completion
  may append to the private transcript; it never completes a physical hold.
- [Unicode UAX #29](https://www.unicode.org/reports/tr29/) (Unicode 18.0.0,
  revision 49, 2026-09-01, as reported by retrieved documentation) defines
  grapheme segmentation, while explicitly allowing editing behavior to
  vary by framework and operation. The immutable revision-page retrieval
  was unavailable; verify the exact revision locally before implementing
  a segmenter. Grapheme counts alone do not authorize foreign-editor deletion.

Retain the existing dependency and license ledger in the linked research
note and the #792 runtime audit. R0 research requires only standard-library
pure logic and synthetic text. No external runtime, model, UI package, participant
data, cloud API, or change in ADR-019 egress is needed.

### 9.4 Proposed session replay extension (v2, not a public interface)

Extend the existing research oracle **only after review**, without a second
production pipeline. Version the new synthetic fixture format separately;
do not silently reinterpret v1 or replace its frozen fixture hash.
Keep the state of three orthogonal concerns:

| Domain | Proposed states and identity |
|---|---|
| Capture/burst | idle, recording, released, finalized, cancelled; unique burst_id and generation; stop is authorized only by the selected activation mode |
| Review session | empty, pending, frozen_for_delivery, recovery_required; ordered immutable chunk IDs and review revision, independent of burst phase |
| Delivery attempt | requested, blocked, in_flight, delivered, failed_no_effect, indeterminate; unique attempt_id, review revision and destination capability snapshot |

A recognition event names the originating burst_id and monotonically
increasing event sequence; a line event additionally names a model-local
line ID when available. Scope its identity to the burst, not a global line ID.
Events are processed in recorded order at equal monotonic timestamps. A stale
generation or duplicate event cannot alter a newer burst or review snapshot.
Invalid fixtures (unknown event kinds, wrong identity type, backwards timestamps)
are rejected separately from well-formed stale events, which are counted and
ignored.

For a private preview, use a replaceable complete snapshot with a revision
number, not an append-only delta. The renderer can miss intermediate snapshots
and still display the newest complete text. Count skipped display revisions
separately from recognition edits. Final text is authoritative only after a
valid release/stop and existing classification/gating. The capture state may
return idle while staged chunks remain pending. A new burst cannot change an
in-flight frozen delivery snapshot; initial policy proposal rejects commit
during active recording/delivery rather than silently queueing it.

**Open for the owner:** §3 and this section allow finalization only from a release
or an opted-in stop, but main now also ends a capture at the recording cap (§9.1).
A v2 fixture format has to say whether the cap is its own authorized stop event
(for which activation kinds) and whether a capped keyboard take whose key-up is
lost is discarded, recovered or staged. This addendum does not decide it.

Explicit staged commit freezes the **exact reviewed revision**, including
ordered chunk boundaries and joined text. The user may intentionally choose
a new target between recording and explicit commit; capture the intended
target at that commit action, not silently at the first spoken burst.
Between request and dispatch, unknown or invalidated target evidence blocks
the operation. For ordinary non-staged finalization use the authorized
burst target policy from the prior ADR candidate. The target rule requires
owner approval and platform validation; the fake target is an abstract
capability, not a claim that Wayland, X11, Windows or macOS expose it.

No hypothesis, silence, endpoint hint or model LineCompleted authorizes
external delivery. In the proposed staged policy, there are **zero** external
preview keystrokes, clipboard writes or cleanup operations, even if a later
final would be masked, rejected or classified as a command. Undo/discard
affect the pending buffer only. Explicit commit means text delivery, never
automatic Enter, agent submission or shell execution.

### 9.5 Delivery and recovery contract

An attempt is not a successful write. Record a fixed outcome enum for every
attempt. Tests model effects using a separate fake-target action log; do not
erase failed attempts from that log.

| Outcome | Buffer and delivery behavior |
|---|---|
| blocked before dispatch | No external action; preserve the ordered review chunks and revision. |
| delivered | Finalize that attempt once, remove exactly the committed chunks, leave later work untouched; subsequent duplicate completion cannot retype text. In a real backend, distinguish an acknowledged operation from verified application receipt. |
| failed_no_effect | Retain original chunks, not their joined replacement. A retry requires explicit user action with a new attempt ID and fresh target checks. Only use this outcome if absence of effects is proven. |
| indeterminate | Preserve the frozen review snapshot as recovery-only, visibly report uncertainty, prohibit automatic retry, blind deletion and clipboard fallback. A user must explicitly resolve recovery before another delivery of this snapshot. |

No new persisted transcript store or IPC response field is authorized by this
research. Recovery data is local, ephemeral and bounded. Existing product
recovery paths and their permissions are a later review concern; a generic
exception is not sufficient proof that no text reached the target. For actual
apps without reliable receipt, do not claim transactional exactly-once
delivery; the invariant is **at most one authorized attempt per review
revision until explicitly resolved**, not guaranteed exactly-once external
effects.

### 9.6 Synthetic acceptance oracles for the extension

These are proposed test vectors, not executed results. Keep v1 SR-001..016
and their existing mutation tests. The new IDs are design labels only.

| ID | Trace / setup | Required policy result |
|---|---|---|
| S2-01 | Stage burst A "inspect", stage burst B "the tests", explicit commit | Two chunks before commit; zero earlier external actions; one attempt with "inspect the tests". |
| S2-02 | Stage A "one", stage B "two", undo, stage C "three", commit | Deliver "one three" once; undo changes no external document. |
| S2-03 | Stage Han chunks "你好", "世界" and separately English "hello", "," | Reviewed output "你好世界" and "hello," respectively; independent literal test expectations, reuse existing join implementation in product adapter only. |
| S2-04 | A released/finalized, B released, late final(A), final(B), duplicate final(B) | Ignore late/duplicate events; each burst finalizes once, never attributes A to B. |
| S2-05 | Held burst, 18 s pause, model line completes, another line starts, user releases | No early finalization or external effects; both lines included in final candidate. |
| S2-06 | Preview revisions 1 "dra", 2 "draft", 3 "draft now"; renderer sees only 1 then 3 | Latest snapshot correct; one skipped revision; no lost suffix, no external write. |
| S2-07 | Review pending; explicit commit target A; focus A-to-B-to-A before dispatch | Block based on invalidated attempt evidence, not equality of end snapshots. Retain chunks. |
| S2-08 | Explicit commit with unknown target capability; separately, user intentionally selects B before commit | Unknown blocked; deliberate selection of valid B can proceed after fresh authorization. No automatic retarget after dispatch. |
| S2-09 | Two equal-text review revisions, two authorized successful attempts; delayed failure/duplicate receipt for first | No rewriting another attempt's record based on text equality; no second dispatch. |
| S2-10 | Two staged chunks; verified no-effect failure, undo | Original chunk boundaries remain; undo removes only the last chunk. |
| S2-11 | Fake target writes first 2 chars then errors; user repeats commit | One indeterminate attempt; actual fake target effects remain recorded; frozen text recoverable; no automatic retry or blind cleanup. |
| S2-12 | Commit requested while capture or delivery in progress | Reject safely; no mutated frozen snapshot or queued automatic send. |
| S2-13 | Staged preview contains synthetic sensitive string, final rejected by safety/redaction gate | Zero target, clipboard and destructive cleanup actions; no plaintext in public result/log evidence. |
| S2-14 | Physical hold with wrong-mode stop, then authorized release; late poll and duplicate commit | Wrong-mode stop cannot finalize; at most one authorized attempt; late event inert. |

Use deterministic event scheduling/barriers, not timing-dependent sleeps.
Add mutation tests that deliberately remove burst identity checking, allow
early delivery, flatten recovery chunks, forget target invalidation, or retry
indeterminate effects. Each mutation must fail a named new test. No production
test expectations are changed to fit the proposal.

### 9.7 Measurement boundaries and resource budget

Report per-burst and per-session metrics separately: early external actions,
late event count, duplicate attempts, foreign content deletion, staged leakage,
recovery preservation and indeterminate outcomes; these are correctness metrics,
not population failure rates. Any forbidden effect is a synthetic safety
failure. Zero violations on a finite test suite does not establish hardware
safety. Use the existing §5 metrics for recognition quality. Distinguish:
model line end, last voiced sample, capture end, physical release, final ready,
explicit stage-commit request and delivery acknowledgement. Do not equate
capture-end and release timestamps without measuring them (at the recording cap they
differ by design), or add user review
time to decoder latency. Use null/unsupported when a point is unobserved.

At a nominal interval d, re-decoding growing prefixes of lengths d, 2d,
..., nd processes d*n*(n+1)/2 audio seconds if all nominal cycles run.
For a 120-second burst at 0.3-second intervals (n=400), this illustrative
workload is 24,060 audio seconds, about 200.5 times the captured duration.
This is **not CPU time or a measured performance result**: the actual loop
waits after each decode, processing time reduces the number of cycles, audio
may not have grown, and backends have differing complexity. Measure actual
decoded samples, decoder starts/completions, redundant unchanged-buffer
decodes, concurrent backend calls, CPU seconds and peak memory in a later
local experiment. Any preview throttling/budget exhaustion should leave the
authoritative final capture intact or visibly fail; it must not pretend
silence is user release. The v2 pure oracle does not implement a scheduler
or change runtime limits.

### 9.8 One reviewable Claude Code work packet (research R0 extension only)

- Base: reviewed version of this addendum on `docs/next-asr-05-session-replay-796`; re-read main and
  AGENTS.md before any local change. Source #796, parent #787; coordinate #802,
  no milestone, no approved deadline; proposed P2.
- Allowed proposed paths: existing `src/yazses/stt/streaming_replay.py`,
  `tests/test_streaming_replay_oracle.py`, new separately versioned synthetic
  fixture `design/research/fixtures/streaming-replay-v2.jsonl`, this spec.
  Confirm no overlapping work first. Do not change the live daemon, injector,
  staged buffer, config/CLI/IPC, numbered ADR, lockfile, generated docs or CI.
- After maintainer approval, prove at least S2-01/S2-04/S2-10/S2-11 against
  the old model's limitations with isolated tests. Extend the pure reducer
  with independently scoped states and attempt receipts, then cover S2-01..14
  and mutation checks. Keep v1 parsing and frozen SHA tests passing. Review
  target semantics, recovery and no-concurrent-commit policy before encoding
  them. No new runtime or network calls.
- Local tests: `uv run python -m pytest tests/test_streaming_replay_oracle.py tests/test_streaming_fake_screen.py tests/test_staged_streaming_interaction.py tests/test_staged_daemon.py tests/test_streaming_restart_single_loop.py tests/test_streaming_duplication_reproducer.py tests/test_streaming_stop_phrase_replay.py tests/test_recorder_cap_ends_hold.py -v`,
  then `uv run python -m pytest tests/ -v`, `uv run ruff check src tests scripts`,
  `uv run mypy src`, `uv run --group docs mkdocs build --strict`. Use existing
  dependencies and synthetic fakes, not actual desktop apps or hardware.
  Report exact head, passed/failed/expected-failure/unrun checks. Do not remove
  strict xfails simply to make the suite green.
- Deliverable: one scoped review branch and test-to-invariant map with
  synthetic evidence; link #796. Separate owner decision and delivery issue
  needed before any R2 change. No unreviewed PR, merge, actual target
  injection, account operation, new model, data upload or paid service.

**Recommendation:** adopt this session-level extension for review; retain the
existing v1 oracle and current disabled streaming default. Prefer private
preview or batch staging over destructive live correction for future approved
work. Defer real application delivery changes and new streaming engines;
reject silence-as-release and blind retries of uncertain external effects.
No tests, benchmarks, model execution or platform validation were performed
in this documentation audit or in the 2026-12-25 re-read. The re-read did not
re-fetch the §9.3 external references.
