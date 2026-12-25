# Accessible workspace: design options and a go/no-go proposal

**Date:** 2026-12-25 · **Baseline:** `main` at `ad0420a7` · **Issue:** [#819](https://github.com/MSKazemi/yazses/issues/819) (NEXT-A11Y-07), epic [#790](https://github.com/MSKazemi/yazses/issues/790)
**Status:** Research note with *proposed* decision text. Nothing here is accepted or authorizes implementation. [ADR-030](../adr/adr-030-agent-era-direction.md) freeze unchanged.
**Scope:** synthesis of #813-#818. Read statically. No test, camera or desktop session was run; no participant, recording or upload.

## 1. Question and recommendation

Should YazSes prioritize one integrated hands-free workflow, or improve existing reliability without adding a new mode?

**Recommendation: improve existing reliability; add no new mode (option B below). No-go on an integrated workflow, and no-go on recommending any current configuration as complete or safe to stop for a user with no hands.** This rests on what is missing, not on a measurement that one design is worse: there is no hardware record and no user study for any hands-free capability.

## 2. Inputs

| Issue | Note | Where the newest text is | Its own conclusion |
|---|---|---|---|
| #813 | [Task inventory](2026-11-05-handsfree-task-inventory-and-evidence-gaps.md) | branch `docs/813-handsfree-task-inventory` (`7d542215`) | no configuration is a complete hands-free workflow |
| #814 | [Co-design and review gates](2026-11-06-codesign-consent-and-review-gates.md) | `main` | no responsible institution is named |
| #815 | [Arbitration comparison](2026-11-06-multimodal-arbitration-comparison.md) | branch `docs/815-arbitration-comparison` (`eebd59ba`) | no-go on an arbitration layer |
| #816 | [Stop threat model](2026-11-05-emergency-stop-and-unintended-activation-threat-model.md) | branch `docs/816-stop-threat-model` (`a11ee14a`) | no-go on a safety recommendation |
| #817 | [Measurement protocol](2026-11-06-hands-free-measurement-protocol.md) | branch `docs/817-fatigue-precision-protocol` (`c1138315`) | no ADR change |
| #818 | [Wayland and AT limits](2026-11-05-gnome-kde-wayland-assistive-tech-limits.md) | branch `docs/818-wayland-semantic-targeting` (`9cae40d7`) | no new ADR or capability |

The five branches were unmerged when this note was written. Statements that depend on their newer text change if review changes them. The notes' file and line evidence is not repeated here.

Constraints that bind every option: [ADR-030](../adr/adr-030-agent-era-direction.md) section 3 allows bug fixes, wiring of advertised capabilities, removal, tests and documentation, and gives the hands-free stack no new capabilities until a real hands-free user is observed; [ADR-021](../adr/adr-021-invest-in-error-cost.md) says investment follows evidence and a guard is judged on how rarely it fires. [ADR-v2-148](../adr/adr-v2-148-hands-free-composition.md) and ADR-v2-150 are still Proposed.

## 3. Three options

- **A. One integrated hands-free workflow.** A supported path from start to recovery: a second opener for the microphone, a command entrance in the preset, a hands-free resume, a dialog and window route, and one screen that shows the state.
- **B. Reliability first, no new mode.** Make the existing capabilities stop, abstain and report truthfully; state what needs hands or an assistant; keep the preset's scope.
- **C. Freeze and disclose.** Documentation only: describe the preset as experimental and assisted-setup, list its limits, change no code until a real user appears.

| | A | B | C |
|---|---|---|---|
| Allowed by ADR-030 now | No. New capability; needs an amendment with evidence | Yes for defect fixes and documentation; each behaviour change needs the maintainer to say it is a fix | Yes |
| Stranding risks addressed | Resume, camera dependency, command entrance | Stop reach and stale targets; not resume or camera dependency | None; a user is told in advance |
| Main new risk | False resume or false wake; a camera held by one more path; more guards to dismiss | Fixes read as an endorsement of the bundle | Known defects stay in an opt-in feature that moves focus and closes windows |
| Evidence needed first | Co-design, hardware records, false-activation exposure | A synthetic test per fix | None |
| What would reject it | Co-design users cannot produce the second trigger, or ambient sound fires it | A fix that cannot be made without new capability | A reported user stranded or harmed by a listed limit |

**Why B over C:** the defects in section 4 are reachable today by anyone who opts in, and ADR-030 keeps the stack maintained. **Why B over A:** A's central choices (spoken resume, a second opener, a second gesture for commands) are questions only users can answer, and #814 has no route to ask them yet.

## 4. Existing usability defects, ranked

Rank is judgement: possible harm or stranding first, then how little a user is told. "State" is `main` at `ad0420a7`.

| Rank | Defect | State | Class |
|---|---|---|---|
| 1 | `handsfree pause` does not reach a face switch or gaze alone ([#1017](https://github.com/MSKazemi/yazses/issues/1017)), or chords and a running Head-Pointer ([#1035](https://github.com/MSKazemi/yazses/issues/1035)), with the global stop off; Settings can grey out Pause while a microphone input runs ([#1036](https://github.com/MSKazemi/yazses/issues/1036)) | Open. PRs [#1037](https://github.com/MSKazemi/yazses/pull/1037) (#1017) and [#1041](https://github.com/MSKazemi/yazses/pull/1041) (#1036) open | defect |
| 2 | With the global stop **on** (the preset), `handsfree pause` does not gate gaze: a later hold can still move focus, and "close this" can still act (#815 G-A) | Verified in code; no issue found | defect or stated design, maintainer's call |
| 3 | A failed gaze retarget keeps the previous hold's decision, so "close this" can target an old window (#815 G-B) | Verified in code, not reproduced; no issue found | defect |
| 4 | Under the preset, losing the camera leaves a user with no hands no stop ([#1018](https://github.com/MSKazemi/yazses/issues/1018)) | Open; stated to the user; strict xfail | design; the fix is in option A or co-design |
| 5 | The preset gives no command-mode entrance, so window, deixis, pilot and spoken-edit features it partly enables are unreachable without hands (#813 section 3a) | Verified in code by #813 | documentation now; a second gesture is a maintainer call |
| 6 | No hands-free resume after a pause, restart, update or reboot | Deliberate | design question for co-design; not a defect to patch |
| 7 | Voice Pilot: "focus X" cannot succeed in GTK 4; some Qt radio and menu buttons report "no control" (#818 P1-P4) | Read, not run; all fail closed; no issue found | defect (message), P4 inferred |
| 8 | Suspend and lock are unhandled; an armed gate can stay armed | Behaviour after wake unknown | test first |
| 9 | Pause leaves the camera pipeline on | Deliberate | documentation |

**A new finding from combining #815 and #816.** At head `400c6df6`, #1037 withholds gaze on `handsfree pause` only when the global gate is absent (`gate is None`). If merged as it is, pause stops gaze with the global stop off and not with it on, so the protected configuration would do less than the unprotected one for this input. Rank 2 should be decided with #1037 in view. This is from reading the diff; it was not run.

## 5. Reproducible synthetic evaluation

No new harness is proposed or authorized; a shared replay is [#700](https://github.com/MSKazemi/yazses/issues/700)'s scope. All inputs are invented: fake clock, fake desktop, fake accessibility tree, scripted transcripts.

| Group | Source | Cases | State |
|---|---|---|---|
| Stop and recovery rules | #816 section 9 | S1, S3-S8 | tests on `main`; S2 withdrawn (a fake clock cannot show latency); not re-run |
| Task chains under the preset | #813 section 7a | TI-1 to TI-7 | TI-1 and TI-2 exist; TI-3 to TI-6 not found; TI-7 partial |
| Targeting and arbitration | #815 section 8.3 | A1-A7 | not written; A1 and A2 correspond to ranks 3 and 2 |
| Toolkit targeting | #818 section 8.3 | fake-node profiles | not written |

Metrics, fixed before a run, each with its denominator: task success (end state equals target); hands-required interventions (more than zero means "assisted"); wrong-target and unintended actions, with exposure stated; abstentions, reported apart from failures; stop success; recovery steps.

**Stop and recovery acceptance** combines #816 section 9a (I1-I7) and #813 section 7c. A synthetic run can check: no action after stop, no replay, bounded hold, a stop route that avoids the failed component, no destructive action on a stand-in target, and truthful statement of the resume route. It cannot check: stop latency, stop-phrase recognition, false activation, fatigue or reachability by a person. Those need hardware and people, so **a fully green synthetic suite is never a go for option A**.

## 6. Privacy, safety and review prerequisites

Before any human study (from #814, unchanged): a named responsible institution or independent review and its determination; co-design defined apart from research; consent in a channel the participant controls; handling of dependence on the tool; audio and biosignal rules beside the camera rules; retention with a deletion trigger. Related: [#419](https://github.com/MSKazemi/yazses/issues/419), [#425](https://github.com/MSKazemi/yazses/issues/425), [#427](https://github.com/MSKazemi/yazses/issues/427). Community QA stays separate and is not research consent.

| Channel | Risk | Rule for any later work |
|---|---|---|
| Camera | face and gaze can identify a person and reveal disability | processed locally, frames not retained |
| Microphone | voice and dictated content; a confirm word is not authentication | no recording or transcript in a dataset; no voiceprints |
| Biosignal | sensitive body data; no medical claim | out of study scope until a separate data-class decision ([#827](https://github.com/MSKazemi/yazses/issues/827)) |
| Accessibility labels | on-screen text is user content | not logged; shared reports carry counts |

Unintended action: stuck hold, runaway pointer, wrong window. A facilitator with a keyboard stays for the whole session while a participant cannot leave PAUSED or FAULTED by their own means. Device limits: gaze routing is X11 only and coarse; several routes are absent on Wayland, Windows and macOS (#813 section 4). The validation registry has 16 cells, all PLANNED, none reported, and no cell for head pointer, face switch, stop/recovery or workflow.

## 7. Proposed decision text (options; none accepted)

No ADR number is allocated. The maintainer may adopt, change or reject any of these.

**P-1 (recommended if a record is wanted): reliability before a workflow.**

> Status: Proposed. YazSes adds no hands-free mode or integrated workspace. Within ADR-030, hands-free work is limited to defects in which a stop does not reach an input, an action can use a target the user did not choose, or a message or document says more than the code does. No page describes a configuration as a complete or verified hands-free workflow without a validation record that says so.

**P-2: no new record.** ADR-030 and ADR-v2-148 already imply most of P-1; track section 4 as ordinary issues. This is the smallest choice and is equally consistent with the evidence.

**P-3: conditions to reopen option A.** All must hold, then a new proposal is written:

1. A real hands-free user is observed, or the maintainer explicitly amends ADR-030.
2. Co-design under #814's gates has answered: spoken resume or not; which second opener; whether two gestures are workable.
3. Ranks 1-3 are closed with tests.
4. At least one hardware record per claimed platform covers stop and recovery, with exposure stated.

P-3 adds to, and does not replace, #816 section 12.4's proposed ADR-v2-148 sentence on stop reach and named resume.

**Stop conditions** for any work under P-1 or a reopened A:

- A source acts after `pause` returned: halt promotion, fix first.
- A fix needs a new capability, key or gesture: stop, it is outside ADR-030.
- A new guard fires on ordinary input often enough that users would confirm by reflex: remove or narrow it.
- A change needs real audio, faces or biosignals to verify: stop until the review route exists.

## 8. What would change the recommendation

- A real user or co-design partner completing dictate, correct, navigate, pause and resume with zero interventions would weaken "not demonstrated" (it needs a resume route this audit does not know of).
- A user group for whom the missing workflow matters more than the defects would favour A, through P-3.
- Evidence that nobody opts in, with no report over a stated period, would favour C or removal. No usage is collected, so this can only come from issues and discussions.

## 9. Not verified

- No test was run, including the named ones; ranks 2, 3 and 7 are code or source reading, not reproductions.
- "No issue found" is a few keyword searches, not an exhaustive one.
- Severity ranking is judgement, not measurement. Nothing here is a clinical, accessibility-compliance or efficacy claim.
- Upstream toolkit behaviour and external instrument terms are as #818 and #817 record them; they were not re-read.
- This note did not check whether ADR-030's trigger for lifting the freeze (a substantive non-contributor issue) has occurred.
