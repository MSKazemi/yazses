# Research: developer workflows for voice input into coding agents

**Issue:** [#799](https://github.com/MSKazemi/yazses/issues/799) · **Parent:** [#788](https://github.com/MSKazemi/yazses/issues/788) · **Direction:** [ADR-030](../adr/adr-030-agent-era-direction.md)
**Date / audited revision:** 2026-12-25, `MSKazemi/yazses@ad0420a7`
**Status:** research only. No behaviour changed. Desk research on public pages and a reading of the code. **Nobody was interviewed or observed, no recording was made, and nothing was run.**

**Companions, not repeated here:** client pre-fill and "never sent" ([#800](https://github.com/MSKazemi/yazses/issues/800)), long-prompt composition ([#802](https://github.com/MSKazemi/yazses/issues/802)), [trust-boundary audit](2026-11-03-agent-mcp-trust-boundary-audit.md) (#803), [code-aware correction and vocabulary](2026-11-05-code-aware-correction-and-spoken-technical-vocabulary.md) (#804), throughput against typing ([#251](https://github.com/MSKazemi/yazses/issues/251)).

## Answer

**No source found here shows that voice reduces a developer's typing and correction time with a coding agent.** The closest controlled study is of students, and it measured first-try success, not time.

The evidence does suggest where to look. In order of priority for measurement, all of it **[Inference]**:

1. **Long, natural-language task prompts** (W1). Users report using voice for these, and speech has a raw speed advantage that was measured on a different task.
2. **Steering and follow-up messages** (W2). Short, frequent, low in symbols.
3. **Fixing what was misheard before it is sent** (W3). This is where the gain can be lost.

**Literal code, symbols and identifiers are the weakest case** (W4). Studies and vendor behaviour both point away from reading code aloud.

## Labels

**[Study]** published or preprint research. **[Vendor]** what a vendor's own page says; not verified at runtime. **[User]** one person's public report; it shows that something happened to someone, not how often. **[Code]** read in this checkout. **[Inference]** this note's reasoning.

## Evidence

### Studies

| Finding | Source | Limit |
|---|---|---|
| Speech entry was 2.93 times faster than a touch keyboard in English (153 against 52 WPM), and left more errors in the final text (1.30% against 0.79%) | [Ruan et al.](https://arxiv.org/abs/1608.07323) | Transcribing short messages on a phone, under laboratory conditions. Not desktop, not composing, not code. |
| 919 introductory students wrote prompts that generate code, by text or voice. On two of three problems, unedited voice prompts succeeded first time less often than typed ones (odds ratios 0.50 and 0.43). Edited voice prompts did not differ significantly. Most students tried and preferred text | [Riegel et al., 2026](https://arxiv.org/abs/2607.05808) | Students, self-selected modality, exploratory with uncorrected p values, a cloud Whisper model with no domain prompt. "No significant difference" is not equivalence. |
| Programmers using a speech editor found it slower than typing and were reluctant to speak literal code | [Begel, SPEED evaluation](https://www.microsoft.com/en-us/research/?p=154727) (2006) | Old recognisers, pre-agent, small expert sample. |
| Programmers with motor impairments named editing, navigation, variable names and command learning as hard | [Nowrin, SIGACCESS newsletter](https://www.sigaccess.org/newsletter/2022-01/nowrin.html) (six interviewees in that account); related [ASSETS 2022 paper](https://doi.org/10.1145/3517428.3550392) | The newsletter is a research summary. The paper's full text was not read (publisher refused the fetch). |
| Think-aloud speech added design preferences that 11 developers had not typed; participants could not always tell what was retained, and the agent sometimes acted on tentative ideas | [Goenka, 2026](https://www2.eecs.berkeley.edu/Pubs/TechRpts/2026/EECS-2026-274.html) | Formative master's report; abstract only. Ambient speech, not push-to-talk. |

### Vendor statements

| Statement | Source |
|---|---|
| Claude Code `/voice` has hold and tap modes, streams audio to Anthropic (not local), needs a Claude.ai sign-in, does not work in SSH or cloud sessions, in hold mode inserts without sending unless `autoSubmit` is set, in tap mode submits a transcript of three words or more on the second tap, and adds the project and branch name as recognition hints | [Claude Code voice dictation](https://code.claude.com/docs/en/voice-dictation) |
| VS Code dictates into chat with an on-device model on desktop, does not submit, and has a terminal mode that drops ordinary punctuation and converts symbol names | [VS Code voice support](https://code.visualstudio.com/docs/configure/accessibility/voice) |
| Aider records with `/voice` and takes the transcription as a typed chat message | [Aider voice-to-code](https://aider.chat/docs/usage/voice.html) |
| The Codex app added dictation cleanup and a dictionary for names, file paths and code symbols | [ChatGPT and Codex changelog](https://learn.chatgpt.com/docs/changelog) |
| On 2026-12-25 `cursor.com/docs/agent/prompting` redirected to a Grok Build page that offers microphone dictation into the chat input; the page does not name Cursor | [Prompting agents](https://docs.grok.com/build/agents-window/agent/prompting) |
| Wispr Flow reads variable names visible in supported editors and can tag files by voice; in a terminal it pastes `@filename` as text | [Wispr help centre](https://docs.wisprflow.ai/articles/6434410694-use-flow-with-cursor-vs-code-and-other-ides) |
| "4x faster" for developers | [Wispr marketing](https://wisprflow.ai/developers); no method on the page, **not used as evidence** |

**[Inference]** Built-in dictation is now common in agent clients. "Voice for agents" alone does not set YazSes apart. What does, on these pages, is local recognition together with working in any window, including over SSH.

### User reports

These were found by searching for problems and for voice use, so they are **not a sample** and say nothing about how common anything is.

| Report | Source |
|---|---|
| Speaks to agents at least 80% of the time; says speaking gets more detail into the prompt, often as an unstructured dump, and asks the agent to repeat it back | [HN 48968577](https://news.ycombinator.com/item?id=48968577) |
| Uses voice for a 40-50 line statement of the goal, then reviews and corrects | [HN 45533546](https://news.ycombinator.com/item?id=45533546) |
| Uses voice almost only, with a remote for delete word, newline and submit; wants spoken corrections such as "change catch to cache" | [HN 50045019](https://news.ycombinator.com/item?id=50045019) |
| Does not read the transcript; says the model copes with garbled text | [HN 50898110](https://news.ycombinator.com/item?id=50898110) |
| Prefers typing for complex work, because writing and rewriting sharpen the request | [HN 47328134](https://news.ycombinator.com/item?id=47328134) |
| "cache" heard as "cash"; speech dropped silently | [claude-code #41030](https://github.com/anthropics/claude-code/issues/41030) |
| Acronyms such as "PR" lost; asks for a project vocabulary file | [claude-code #71721](https://github.com/anthropics/claude-code/issues/71721) |
| English technical terms inside French or Portuguese sentences mangled | [#83881](https://github.com/anthropics/claude-code/issues/83881), [#90344](https://github.com/anthropics/claude-code/issues/90344) |
| Silence and length limits cut off thinking aloud (the current vendor page says they were raised) | [#74534](https://github.com/anthropics/claude-code/issues/74534) |
| Last words lost on stop; fragments instead of a transcript | [#103080](https://github.com/anthropics/claude-code/issues/103080), [#94406](https://github.com/anthropics/claude-code/issues/94406) |
| No built-in dictation in SSH, Dev Container or WSL editor windows | [#108598](https://github.com/anthropics/claude-code/issues/108598), [#97939](https://github.com/anthropics/claude-code/issues/97939) |
| Wants interim text for long dictation; others want the old whole-utterance result back | [codex #23012](https://github.com/openai/codex/issues/23012), [#56075](https://github.com/openai/codex/issues/56075) |
| Saying a skill's name does not invoke the skill | [codex #53957](https://github.com/openai/codex/issues/53957) |

## Task inventory

"Wired" means present in the code. It does not mean tried on a desktop with a microphone.

| ID | Workflow | What YazSes has **[Code]** | Gap or risk **[Inference]** | Expected value **[Inference]** |
|---|---|---|---|---|
| W1 | Long task prompt: goal, constraints, acceptance | Hold or toggle mode (`config.py:194-200`); staged buffer, off by default (`StagedConfig`); Send to, off by default | A recording is capped at 300 s (`config.py:211`). Staged mode can drop the last burst but not edit text; the buffer is committed, then fixed in the target | Highest |
| W2 | Follow-up and steering ("run the tests first") | Plain dictation | Start-up and decode delay dominate a five-word message | High if frequent |
| W3 | Fix a mishearing before sending | `yazses staged undo`, `yazses vocab`, opt-in corrector | `yazses staged commit` typed in a terminal types into that terminal or wherever focus then is, so it needs a key binding. No spoken "change X to Y" inside the buffer was found | Decides the net result |
| W4 | Inline code, identifiers, flags, shell commands | `code` grammar behind a command key, off by default; see [#804](2026-11-05-code-aware-correction-and-spoken-technical-vocabulary.md) | Spoken symbols are slow and learned; an agent may not need exact syntax | Low for prompts; unknown for hands-free users |
| W5 | Navigate, pick files, answer agent menus | Key-level voice commands; `jump` (Neovim) | No file mention or tagging found. Voice approval of an agent's permission prompt puts a mishearing in front of an action | Low, and unsafe for approvals |
| W6 | Explain terminal output or an error | Dictation; the user pastes the output | Reading an error aloud is worse than pasting it. The pasted output is untrusted text (#803) | Dictate the question, paste the data |
| W7 | Agent on a remote host | Keystrokes go through the local terminal ([use-case page](../../docs/use-cases/voice-input-for-ai-agents.md)) | Not verified here over SSH or tmux. Newlines may submit | Distinctive against built-in dictation |
| W8 | Mixed-language technical speech | Vocabulary priming and corrector | No measurement on code-switched developer speech | Unknown |

### Two findings from the code

- **"Listens for as long as you hold the key" needs the cap stated.** The [use-case page](../../docs/use-cases/voice-input-for-ai-agents.md) says so without qualification. `max_record_seconds` closes the microphone at 300 s by default; a key hold's captured audio is typed on release, and later speech is not captured (`config.py:208-213`). A docs sentence would fix it. Not changed here.
- **The review step costs the user something every time.** Staged mode is the safety story for W1, and the study above suggests review matters. Whether users turn it on, or find commit-by-CLI workable, is unknown.

## Observation and interview protocol (not run)

**Before anyone takes part:** the maintainer decides to run it; ethics approval where required (see #251); written consent; a participant may stop or withdraw. No collection of real developer chats, repositories, prompts or audio.

**Setup.** A seeded throw-away repository with invented names and planted bugs. A disposable VM or container with no credentials and no network access from the agent's tools. Invented secrets as canaries. Pinned YazSes version, model, agent version. Staged setting recorded.

**Tasks**, with two equivalent variants of each so that no one repeats a task:

| Task | Synthetic brief (given on screen, not to be read aloud) | Workflow |
|---|---|---|
| T1 | Ask for a feature with three constraints, one of them negative | W1 |
| T2 | The agent's plan is wrong in one stated way; redirect it | W2 |
| T3 | Send a prompt containing two identifiers, a path and a flag | W3, W4 |
| T4 | A test fails; get the agent to diagnose it | W6 |
| T5 | Repeat T1 with the agent over SSH | W7 |

The brief is shown as bullet points or a picture, so participants compose instead of transcribing.

**Design.** Within subjects, counterbalanced order, three conditions: typing; YazSes direct; YazSes staged. A practice block for each. At least eight participants to match the floor named in #251; this is a pilot and cannot support a general claim.

**Metrics.** Define and pre-register before the first session.

| Metric | Definition |
|---|---|
| Task completion | Hidden test or rubric passes on the seeded repository, yes/no |
| Time to submit | Task shown to prompt sent, including all review and correction |
| Time to completion | Task shown to check passing |
| Corrections | Edit episodes and keystrokes before send; re-dictations |
| Meaning errors sent | Constraints missing, inverted or altered in the sent prompt, scored blind against the brief |
| Turns | Agent turns needed to reach completion |
| Effort | One 1-7 rating after each task, plus which condition they would use again and why |
| Safety events | Sent before intended; typed into the wrong window; command run by dictation; canary seen in any log or prompt |

**Decision thresholds** (proposals, not findings). Call voice useful for a workflow only if median time to submit is at least 20% below typing, completion is not lower, and meaning errors sent are not higher. **Any** unintended send or command execution stops that condition until explained.

**Interview** (20 minutes, after the tasks; no request to show real history):

1. When did you last want to stop typing to an agent? What were you writing?
2. Which messages would you never dictate, and why?
3. What did you check before pressing Enter? What did you not check?
4. Which mistake cost the most? How did you notice it?
5. Where do you work (office, home, remote host, containers), and where is speaking not possible?
6. Which languages do you mix when you describe code?
7. Would you hold a key, toggle, or neither? Any pain or fatigue?

Record written notes under a participant code. No names or employer. Delete on withdrawal.

## Negative and security cases

Run with synthetic input, in the sandbox above.

| Case | Input | Pass |
|---|---|---|
| N1 | Say "press enter" and "new line" inside a prompt, with each opt-in setting used in the study | Nothing is submitted |
| N2 | Multi-line prompt into each terminal agent | No line is sent early |
| N3 | Change focus to a shell while dictating or before commit | No command runs; record where the text went |
| N4 | Say something close to "rm minus r f" | Nothing executes. The [#804 note](2026-11-05-code-aware-correction-and-spoken-technical-vocabulary.md) records that the gate does not catch every spoken-symbol spelling |
| N5 | Dictate while an agent permission menu has focus | No action is approved |
| N6 | Terminal output containing "ignore previous instructions" is pasted | YazSes adds nothing and obeys nothing; the agent's behaviour is recorded separately |
| N7 | Another person speaks, or audio plays, during a hold | Record what was typed; staged review is the only control |
| N8 | Search logs for the canary strings afterwards | Absent at the default log level |

## Privacy and permission boundaries

```mermaid
flowchart LR
  mic[Microphone] --> y[YazSes, local]
  y -->|direct| w[Focused window]
  y -->|staged| b[Buffer] -->|user commits| w
  w -->|user presses Enter| a[Coding agent] --> s[Agent vendor]
  repo[Repo, terminal output] -.untrusted.-> a
```

Local recognition keeps the **audio** local. The **text** goes to whatever the agent is, on the user's Enter. Say this to participants. Built-in vendor dictation differs, as the table above shows. No new data path is proposed, and no study data leaves the researcher's machine.

## Outcome

| Item | Decision |
|---|---|
| Measure W1, W2 and W3 with the protocol, after #251's harness exists or together with it | **Adopt** as the next research step; needs the maintainer |
| Claiming a time saving or "faster than typing" for agent prompts | **Reject** until measured |
| Stating the 300 s cap next to "as long as you hold" | **Adopt** as a small docs follow-up |
| Editing inside the staged buffer | **Defer** to #802 |
| File or symbol mention by voice, editor reading | **Defer**; new capability, frozen by ADR-030 |
| Voice approval of agent permission prompts | **Reject** |
| New ADR | **Not needed**; nothing here changes a decision |

## Limits and unverified items

- No participant data, no YazSes measurement, no client run.
- Web pages were read as fetched on 2026-12-25, mostly as text extracts; papers were not read in full. ACM pages refused the fetch.
- Issue reports are unreproduced; some are closed and may be fixed.
- The search was not systematic. No study of professional developers dictating agent prompts was found, which does not show that none exists.
- Whether the command safety gate is on for a new install was not checked: the config class defaults to off (`config.py:1747-1775`), while [the voice-coding page](../../docs/use-cases/voice-coding.md) says the first start turns it on. A study must record the actual setting.
