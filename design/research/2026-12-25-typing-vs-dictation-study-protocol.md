# Typing vs. YazSes dictation: controlled study protocol (DRAFT)

**Date:** 2026-12-25 · **Issue:** [#498](https://github.com/MSKazemi/yazses/issues/498) · related [#251](https://github.com/MSKazemi/yazses/issues/251) (open research question 1), [#510](https://github.com/MSKazemi/yazses/issues/510) (paper 2 programme)

**Status: DRAFT. Not approved. Not preregistered. No ethics or IRB determination. No
participants, no recruitment, no data, no results.** Nothing here authorizes recruiting,
consenting or measuring anyone. The participant-facing text in section 12 must not be given to
any person in its present form. Every value in `<…>` is undecided.

## 1. Question and claim boundary

For people who type and speak without difficulty, on a desktop computer: does hold-to-talk
dictation with YazSes produce correct finished text faster than typing on a keyboard, once the
time to correct it is counted, and at what error level and workload?

A result would apply only to the sampled population, language, hardware, microphone, software
version, model and tasks. It would say nothing about people with motor or speech disabilities,
whose study needs its own design (see the
[hands-free measurement protocol](2026-11-06-hands-free-measurement-protocol.md)). Recognition
speed or word error rate alone cannot support any claim this study is meant to test.

## 2. Existing material

- [Open research question 1](../../docs/research/agenda.md) and #251 state the claim and name
  the method sources. [Accessibility and throughput](../accessibility-and-throughput-spec.md)
  asks for a throughput harness (`bench_throughput.py`). Neither is a study protocol, and no
  typing-vs-dictation harness is committed to this repository.
- Evidence classes and the pre-collection gate:
  [ADR-v2-150](../adr/adr-v2-150-evaluation-evidence-and-research-consent.md) (status
  Proposed). Consent and review gaps:
  [co-design, consent and review gates](2026-11-06-codesign-consent-and-review-gates.md).
  Its first gap applies here unchanged: no responsible institution or independent review route
  is named.

## 3. Hypotheses and endpoints

Fix these before any data exists.

**Primary endpoint:** finished-text speed in words per minute on the **copy task**, one value
per participant per method:

`WPM = (|T| − 1) / S × 60 / 5`

`|T|` is the length in characters of the submitted text. `S` is the time in seconds from the
first input action of the trial (first key press, or hold-to-talk press) to the participant's
"submit". `S` therefore includes speaking, decoding latency, injection, reading back and all
correction. Trials are pooled per participant as total characters over total time.

**Primary hypothesis (H1):** the within-participant difference `WPM(dictation) − WPM(typing)`
is greater than zero. Tested two-sided at α = 0.05, so a result in favour of typing is
reportable as such.

The copy task is primary because it has a reference text, so final error is measurable. #251
words its claim for *composed* prose; which of the two is confirmatory is an open decision
(section 13).

**Secondary, descriptive with intervals, no confirmatory claim:**

| ID | Measure |
|---|---|
| S1 | Speed ratio dictation / typing (geometric mean of per-participant ratios) |
| S2 | Initial entry time per character |
| S3 | Correction time per character, and its share of `S` |
| S4 | Uncorrected, corrected and total error rate |
| S5 | Correction and command operations per 100 characters, by type |
| S6 | Composition task: characters of submitted text per minute, and rated errors per 100 words |
| S7 | Workload: NASA-TLX, raw (unweighted) total and six subscales |
| S8 | Change in S2 to S4 across sessions |
| S9 | Failed trials: no text, wrong window, software fault |

A speed advantage is always reported next to S4 for both methods. A faster method that leaves
more errors is reported as a trade-off, not as "better".

## 4. Design

Within-participant, two methods (typing **K**, dictation **D**) by two task types (copy,
composition).

**Counterbalancing.** Four sequences from method order (K first, D first) and task order (copy
first, composition first), with participants assigned in randomised blocks of four. Each
participant keeps one sequence across sessions. Phrase and topic sets are split into matched
halves and rotated, so that no set is tied to one method and no participant sees an item twice.

**Sessions.**

| Session | Content | Used in analysis |
|---|---|---|
| 0, training | Consent, screening, microphone check, instruction and practice in both methods until `<criterion: number of practice trials>` | No |
| 1 to `<k, proposed 3>`, separate days | Short warm-up (discarded), then scored blocks | Yes |

The primary endpoint uses the **last** scored session. Earlier sessions show the learning
curve (S8). This reduces the novelty effect in dictation but does not show long-term steady
state: participants have typed for years and will have dictated with YazSes for a few hours.
The report must say so.

Rest between blocks is offered and scheduled (`<minutes>`), and excluded from all times.

## 5. Tasks and apparatus

**Copy task.** A phrase is shown and stays visible while the participant enters it. Candidate
sources: the [MacKenzie and Soukoreff phrase set](https://www.yorku.ca/mack/chi03b.html)
(500 phrases without punctuation) and the
[Enron Mobile Email dataset](https://www.keithv.com/software/enronmobile/) (sentences from
real messages). The licence or permitted use of the chosen set must be checked first. Add a
small, separately reported block with numbers, proper nouns and technical terms, which is where
recognition is likely to differ; it is not part of the primary endpoint. The phrase choice can
change the result, so freeze the exact list.

**Composition task.** Short replies or notes to a fictitious scenario (`<n>` topics,
`<length>`). Instructions forbid real names, contacts, health or work information. Planning
time before the first input action is recorded separately and not counted in `S`.

**Instruction to participants** for both methods: "as quickly and accurately as you can;
correct the mistakes you would correct in a message you were going to send."

**Correction.** In **D** any correction route a normal user has is allowed: keyboard, mouse,
"scratch that", or saying it again. This measures realistic desktop use, not voice-only use.

**Apparatus.** One study-provided computer per site, one keyboard, layout matched to the
participant's usual one, one `<headset or desk microphone>`, a quiet room. Freeze and report
the YazSes version and commit, operating system, engine, model, `[stt] language`, activation
key, and the full configuration file. Proposed: shipped defaults, hold-to-talk, streaming off,
no optional LLM step, `[learning] enabled = false`, log level not DEBUG. The daemon logs no
transcript at the default level; DEBUG does.

**Study harness (to be written).** A local text field and task presenter that records
timestamped events: key and mouse edit actions, hold-to-talk press and release, text arrival,
submit. It must have no network path. It is tested on synthetic input before any person uses
it, and its analysis script is frozen with the preregistration.

## 6. Definitions

- **Correction episode:** starts at the first delete, caret move, selection, undo, revise
  command or replacing re-dictation; ends at the next forward entry or at submit. Its time
  includes speaking and decoding a replacement.
- **Correction time:** the sum of correction episodes, plus **review time** (last forward entry
  to submit when no edit follows). Report the two parts separately as well.
- **Initial entry time:** `S` minus correction time. Decoding latency of a first attempt is
  entry time, and is also reported on its own.
- **Error rates:** the corrected / not corrected / total framework of
  [Soukoreff and MacKenzie (2003)](https://www.yorku.ca/mack/chi03.html), based on presented
  text, input stream and submitted text. It was defined for keystroke input. For dictation this
  draft adapts it: "corrected errors" are erroneous characters that appeared and were later
  removed or replaced. The adaptation must be written out, and unit-tested on constructed
  cases, before data collection.
- **Normalisation:** if the phrase set has no punctuation or case, ignore both when scoring,
  identically for both methods.
- **Composition errors:** two raters who do not know the method mark remaining errors on the
  submitted text with a frozen guide; report agreement. Raters are members of the study team
  named in the consent form.

General guidance on copy versus creation tasks and on experiment design for text entry:
[MacKenzie and Soukoreff (2002)](https://www.yorku.ca/mack/hci3.html).

## 7. Participants

**Include:** adults (18 or over); fluent in `<study language>`; type on a physical keyboard
regularly; can speak and type for the session length without discomfort.

**Exclude:** pain, injury or voice condition that either method could aggravate; hearing,
vision, speech or motor limitations that prevent doing both conditions (a scope limit, not a
judgement about the person); YazSes maintainers, contributors and study staff; anyone in a
position of dependence on the investigator.

**Record, do not exclude:** self-reported typing and dictation experience, first language,
age band. Typing speed is measured by condition K itself. Do not collect accent labels,
diagnoses or other health data beyond the yes/no screening answer, which is not stored with
the measurements.

**Sample size.** `<n>`, a multiple of four, justified before recruitment. Proposed route:
precision. Choose the smallest `n` for which the expected half-width of the 95% interval of the
paired WPM difference is at most `<h>` WPM, using a variance estimate from a pilot or from a
cited comparable study. The `n ≥ 8` in the research agenda and #251 is a wish, not a
justification.

**Stopping rule.** Stop when `n` participants have complete analysable data, or on
`<end date>`, whichever comes first. No interim tests, and no adding participants after seeing
the result. A participant who leaves or is excluded under section 9 is replaced in the same
sequence. Stopping short is reported as such.

**Pilot.** `<2 to 4>` people, under the same approval and consent, used to check the harness,
timing and instructions. Pilot data never enter the confirmatory analysis.

## 8. Session stop conditions

The facilitator stops the session if the participant asks; reports pain, voice strain or
distress; private information is being entered or spoken by others nearby; or the software
behaves unexpectedly, for example typing outside the study window. A stop is not a failed
trial.

## 9. Analysis plan

1. **Unit:** participant. Trials are aggregated per participant, method, task and session
   before any inference.
2. **H1:** mean paired difference in last-session copy WPM with a 95% t interval and a paired
   t test. Sensitivity: Wilcoxon signed-rank test, and the same comparison over all scored
   sessions. If they disagree, say so.
3. **Order:** show the difference by sequence and by method order. No separate significance
   test drives a change of analysis.
4. **Secondary measures:** per-participant values, means or medians with intervals, and
   paired plots. A mixed model (method, session, sequence; random intercept per participant)
   may be added as a labelled exploratory summary. No confirmatory p-values.
5. **Trial exclusions, predeclared:** harness or daemon fault with a logged cause, or an
   interruption noted by the facilitator. Slow, error-prone or misrecognised trials are never
   excluded. Report counts per method.
6. **Participant exclusions:** withdrawal, or less than `<fraction>` of last-session trials
   analysable in either method. Report every one.
7. **Missing data:** no imputation; a declined workload item is recorded as declined.
8. **Reporting:** individual results (by random code) alongside pooled ones; configuration,
   phrase list, script and deviations from preregistration published. A null or negative
   result is published.

Workload uses the [NASA Task Load Index](https://www.nasa.gov/human-systems-integration-division/nasa-task-load-index-tlx/),
administered after each method block. The official procedure is a weighted average; this draft
proposes the unweighted variant to keep sessions short, and the report must name it as such.

Context for readers, not a prior for this study:
[Ruan et al.](https://arxiv.org/abs/1608.07323) reported speech input 2.93 times faster than
the on-screen keyboard for English short-message transcription on a phone under laboratory
conditions, with fewer corrected errors and slightly more uncorrected ones. Physical desktop
keyboards, other recognisers and composition are different conditions. Desktop comparisons of
continuous speech recognition and keyboard input are older work, for example
[Karat et al. (1999)](https://bibtex.github.io/CHI-1999-KaratHHK.html) (bibliographic record;
the paper was not read for this draft). A literature check is required before preregistration
and before any novelty claim.

## 10. Ethics, registration and gates

No recruitment until all of these are true:

- [ ] A named responsible institution or independent review body has given its determination
      (approval, exemption or not required), with a reference.
- [ ] Controller of the data, legal basis and contact point are named.
- [ ] Sections 3 to 9 are frozen, versioned and, if the target venue expects it,
      preregistered.
- [ ] Participant materials are final, in the study language.
- [ ] Harness and analysis script pass on synthetic data.

## 11. Data handling

| Data | Kept? | Where and how long |
|---|---|---|
| Audio | No. Processed in memory on the study computer; never saved | Not retained |
| Submitted text, copy task | Only until scored | Study computer, encrypted; deleted after `<event>` |
| Submitted text, composition | Only until both raters have scored | Same; never published or quoted |
| Event timings and counts, error scores, TLX | Yes, under a random participant code | `<storage>`, `<retention period>` |
| Screening answers | Eligibility yes/no only | With consent record |
| Name, contact, signature, code mapping | Only if needed for scheduling, payment or withdrawal | Separate private store; mapping deleted after the withdrawal cutoff |

No participant data of any kind goes into this repository, a GitHub issue or a third-party
service, including coding agents. Repository tests and examples use synthetic data only.
Aggregates and analysis code may be committed. Publishing per-participant rows needs a
separate optional consent and a re-identification check: a small sample with age band and
language can identify people. **Withdrawal:** at any time without a reason; data are removed
on request until `<cutoff>`, after which they may already be inside aggregates.

## 12. Participant materials (DRAFT text, not for use)

### Information sheet

> **Study:** Comparing typing and speaking as ways to write on a computer.
> **Who runs it:** `<investigator>`, `<institution>`. **Review:** `<determination and reference>`.
> **What you do:** `<k + 1>` visits of about `<duration>`. You copy short sentences and write
> short made-up messages, by keyboard and by voice, and answer a short questionnaire about
> effort. We are testing the tools, not you.
> **What we record:** timing, editing actions, the errors left in your text, your
> questionnaire answers, and `<age band, first language, experience>`. Your voice is turned
> into text on the study computer and is not saved. The text you produce is deleted after it
> has been scored. Please do not say or type anything about real people or your own private
> life.
> **Risks:** tiredness of hands or voice, and mild frustration. You can rest or stop at any
> time.
> **Your choice:** taking part is voluntary. Declining or stopping has no effect on your
> studies, work, use of YazSes or contributions to it. `<compensation; not dependent on
> performance, paid pro rata on stopping>`.
> **Withdrawing:** tell `<contact>` before `<cutoff>` and your data will be deleted.
> **Questions or complaints:** `<contact>`; independent contact `<contact>`.

### Consent form

> - [ ] I have read the information sheet and could ask questions.
> - [ ] I am 18 or older and agree to take part.
> - [ ] I understand that I can stop at any time and how to withdraw my data.
>
> Separate and optional:
> - [ ] My de-identified measurements may be published row by row.
> - [ ] My comments may be quoted without my name.
> - [ ] You may contact me about later studies.
>
> Name, signature, date (stored apart from the measurements).

### Task script and debrief

> "Write as quickly and accurately as you can. Fix what you would fix before sending. Rest
> whenever you like. Say 'stop' to end."
>
> Debrief: what the study compares, how to get the results, and how to withdraw.

## 13. Open decisions for the owner

1. **Who hosts the study?** Institution or independent review route and principal
   investigator. Without it nothing below matters.
2. **Primary endpoint:** copy task (this draft) or composed prose (the wording of #251), which
   has no reference text and would need rated errors inside the confirmatory endpoint.
3. **Study language(s)** and whether non-native English speakers are a planned stratum.
4. **Sessions** `<k>` against recruitment burden; **sample size** precision target `<h>` and
   where the variance estimate comes from.
5. **Phrase set** and its permitted use.
6. **Model and engine:** shipped default (this draft) or the most accurate available.
7. **Voice-only correction** as an extra condition, or left to a later study.
8. **Harness:** build it in this repository, or extend the proposed `bench_throughput.py`.
9. **Retention period, storage, compensation, withdrawal cutoff, preregistration venue.**

## 14. Non-claims

No study was run and nobody was measured. No speed, error, workload or usability result about
YazSes follows from this document. External pages linked here were opened on 2026-12-25;
full texts were not all read.
