# Research: composing, revising and committing long prompts by voice

**Issue:** [#802](https://github.com/MSKazemi/yazses/issues/802) · **Parent:** [#788](https://github.com/MSKazemi/yazses/issues/788) · **Direction:** [ADR-030](../adr/adr-030-agent-era-direction.md)
**Related decisions:** [ADR-031](../adr/adr-031-send-to-prefill-handoff.md) (Send to), [ADR-021](../adr/adr-021-invest-in-error-cost.md) (guards)
**Date / audited revision:** 2026-12-25, `main` @ `ad0420a7`
**Status:** design input only. No behaviour changed. Nothing was run: no test, daemon,
microphone, desktop or agent client, and nobody was observed. Everything under "Proposal"
is unauthorised until the maintainer accepts it.

`[C]` read in the code · `[V]` a third party's page, read 2026-12-25 · `[I]` inference ·
`[U]` unverified. Code paths are under `src/yazses/`.

**Companions, not repeated here.** Three notes of the same date sit on unmerged branches:
developer workflows and a participant protocol (`docs/799-developer-voice-workflows-review`),
Send-to hand-off and client matrix (`docs/800-prefill-never-send-review`), and text flowing
into YazSes (`docs/803-agent-context-threat-model`). Spoken symbols are in
[the code-aware correction note](2026-11-05-code-aware-correction-and-spoken-technical-vocabulary.md).

## 1. Answer

The pieces exist: a burst buffer (`staged/buffer.py`), whole-utterance undo, a commit that
passes the ordinary delivery path, and a pre-filled hand-off. They do not yet make a safe
long-prompt composer:

1. **The text cannot be reviewed.** Only the last 240 characters can be shown.
2. **Ordinary command words act on the document while text is pending**, including ones that
   press Enter or Ctrl+Z.
3. **Commit types newlines as Enter**, which submits in a terminal agent.
4. **The CLI commit skips the delivery guards.**

Fix these before adding editing features. **Adopt** the invariants in section 5 as review
rules; **defer** any new editing surface until the measurement in section 7 shows a need.

## 2. What is wired today [C]

| Step | Behaviour | Where |
|---|---|---|
| Think | One recording is one burst, hold or toggle; capped at 300 s by default. Any number of bursts may be staged, so pausing between bursts costs nothing | `config.py` `[audio]`, `StagedConfig` |
| Stage | Off by default. A dictation burst is appended; at 200 bursts further ones are refused and dropped | `core/daemon.py:7739-7747`, `config.py:1034` |
| Feedback | A burst staged successfully raises no notification, only a log line with counts | `core/daemon.py:7747-7753` |
| Review | `yazses staged status` prints a summary and `preview(max_chars=240)`, cut from the left | `cli.py:3821-3835`, `staged/buffer.py:157-168` |
| Revise | "scratch that", "take that back" or `staged undo` drop the last burst. No other edit | `staged/buffer.py:175-180` |
| Commit | `staged commit`, or "commit that" / "send it" / "type it" / "paste it" when `spoken_commit` is on | `staged/buffer.py:57-59` |
| Hand off | "send to Claude / Claude Code / Codex" opens the client pre-filled | `core/daemon.py:6095-6106` |
| Durability | Memory only; a restart or crash loses the buffer | `staged/buffer.py:136-145` |

`[staged] show_in_overlay` defaults to on but nothing reads it; the generated configuration
reference already marks it inert. The module docstring's "you look at it" and "visible
while you speak" describe a surface that does not exist.

## 3. Defects found

Read from the code; none reproduced at runtime.

| ID | Defect | Trigger | Where |
|---|---|---|---|
| **D1** | A pending prompt longer than 240 characters cannot be read before commit. The IPC reply carries only the preview, and notifications carry only counts | Stage a long prompt, run `yazses staged status` | `core/daemon.py:7162-7171`, `staged/buffer.py:157-168`, `:202-214` |
| **D2** | With commands enabled (the default), "undo" and "undo that" are classified as the editor command before the staged layer sees them. Ctrl+Z goes to the focused app and the buffer keeps the burst. `_UNDO_RE` lists "undo that" as a buffer word | Staged on, buffer pending, say "undo that" | `core/daemon.py:5958-5982`, `commands/grammars/en.py:62`, `staged/buffer.py:64-66` |
| **D3** | "new line", "press enter" and "enter" press Return in the focused app while text is pending. In a chat or agent box this submits whatever is already there. "new line" never becomes a line break in the buffer, even with `voice_punctuation` | Staged on, say "new line" as its own burst | `commands/grammars/en.py:77-78`, `core/daemon.py:5958-5982` |
| **D4** | "new paragraph" said alone is converted to `"\n\n"`, which `stage()` drops as blank; the event and log still say a burst was staged. A trailing or leading break inside a burst is stripped on join | `voice_punctuation` and staged on | `postprocess/voice_punctuation.py:29`, `staged/buffer.py:122-124`, `:170-173`, `core/daemon.py:7747-7752` |
| **D5** | With `[timeline]` on, "undo the last word" (and, with commands off, "undo that") backspaces already committed text while a buffer is pending. The "scratch that" branch below it checks the buffer first; this one does not | Staged and timeline on | `core/daemon.py:5999-6043` against `:6055`, `timeline/history.py:151-158` |
| **D6** | `yazses staged commit` injects directly: no input-block recheck, no no-text-target guard, no field-aware refusal (so it can type into a password field), no suggest-mode wrapping, and no entry in undo, timeline or last-burst records. The spoken commit passes all of these | CLI or key-bound commit | `core/daemon.py:7126-7149` against `:6473-6590` |
| **D7** | A committed buffer has no separator from the previous commit: chunks are stripped and the continuation space applied to the utterance is discarded with it | Commit twice in one field | `staged/buffer.py:112-133`, `core/daemon.py:7730-7737` |

Already addressed on unmerged branches, so still present on `main`: a spoken commit whose
delivery fails or is refused loses the buffer (`fix/staged-buffer-survives-failed-commit`,
and `fix/sendto-keeps-staged-text`, which also keeps bursts staged during a hand-off and
keeps the buffer while a hand-off is unconfirmed). Neither touches D1 to D7.

The [AI agents use-case page](../../docs/use-cases/voice-input-for-ai-agents.md) says staged
mode lets you review a prompt before it is typed. For a long prompt, D1 makes that
overstated until fixed.

## 4. The Enter problem

Claude Code's documentation says Enter submits, and that Ctrl+J or `\` then Enter adds a
line break ([terminal setup](https://code.claude.com/docs/en/terminal-config)) [V]. YazSes
types `\n` as Enter on the ydotool and portal paths (`inject/ydotool.py:365`,
`inject/keysyms.py:77-78`) [C]. So a committed buffer with a line break in its middle would
submit the first part [I]. Other agents and other backends are [U]. Clipboard paste into a
terminal with [bracketed paste](https://cirw.in/blog/bracketed-paste) on treats newlines as
text [V], but whether the YazSes paste path reaches that in each terminal is [U].

`yazses staged commit` run by hand in a terminal has a second problem: the keystrokes
arrive in that terminal while the command is still running, so the shell may read them next
[I]. The use-case page already advises a key binding; the command help should say it too.

## 5. Proposal: invariants

These are testable with a fake injector and a fake notifier, with synthetic text.

| ID | Invariant | Negative case | Metric |
|---|---|---|---|
| P1 | What will be committed can be read in full before commit | 2,000-character buffer with a marker first | Marker visible |
| P2 | While text is pending, no utterance sends a key that edits or submits the document, unless said through the command key | "undo that", "new line", "press enter", "undo the last word" | 0 injected keys |
| P3 | A commit adds no Enter the user did not ask for, and never one after the last character | Buffer with `\n` in the middle and at the end | 0 unrequested Return |
| P4 | Every commit route applies the same guards | CLI commit with a password field or no target | Refused, buffer kept |
| P5 | Pending text leaves the buffer only when delivered or explicitly discarded | Refusal, failure, full buffer, hand-off pending | 0 lost characters |
| P6 | Text is never submitted by YazSes (already ADR-031 for Send to) | All of the above | 0 submits |

For P2, command-key commands stay as they are: that key is a deliberate act. For P3, the
smallest options are to refuse a multi-line commit into a terminal-class window with a
message pointing to Send to, or to deliver it by paste there. Choosing between them needs
evidence per terminal, and is a maintainer decision.

## 6. Interaction sketches (proposals)

```mermaid
stateDiagram-v2
  [*] --> Empty
  Empty --> Pending: dictated burst
  Pending --> Pending: burst / "new line" adds a break to the buffer
  Pending --> Pending: "scratch that" or "undo that" drops a burst
  Pending --> Review: "show it" or staged status --full
  Review --> Pending: keep dictating
  Pending --> Delivering: commit or send to
  Delivering --> Empty: confirmed delivery
  Delivering --> Pending: refused, failed or unconfirmed
  Pending --> Empty: discard (one-step recovery)
```

| Stage | Smallest form | Larger form, deferred |
|---|---|---|
| Think | Toggle or hold, bursts, a short notification with the pending word count | Live overlay of the buffer |
| Review | `staged status --full`; read-back with the existing TTS | An editable review window |
| Revise | Drop last burst; recover the last discard | "replace X with Y" inside the buffer, anchored whole utterance, refused when X occurs more than once |
| Symbols and code | Dictate the sentence, fix identifiers in the target's editor | A code grammar inside the buffer (see the #804 note) |
| Commit | Key binding, same guards as speech | A preview-then-confirm step |

**Revise in someone else's editor.** Claude Code documents Ctrl+G to edit the prompt in the
default text editor ([interactive mode](https://code.claude.com/docs/en/interactive-mode))
[V]. Talon's community
[draft editor](https://github.com/talonhub/community/tree/main/plugin/draft_editor) composes
in a text editor, pastes into the original window on `draft submit`, and keeps the last
draft in memory for recovery [V]. Both suggest that a YazSes-owned editor may not be needed
[I]: document the client's own editor first.

**Naming.** The spoken commit phrase "send it" types the buffer and submits nothing, while
"send to Claude" opens another app. A user may expect "send it" to press Enter [I]. Ask in
the study; do not rename without evidence.

**Review and correction as a principle.** WCAG 2.2
[SC 3.3.4](https://www.w3.org/WAI/WCAG22/Understanding/error-prevention-legal-financial-data.html)
asks that certain submissions be reversible, checked or confirmed [V]. It does not govern
this tool; it is a useful test for a submit that cannot be undone.

## 7. Evaluation

Use the sandbox, consent rules and metrics of the #799 protocol; this adds tasks. Synthetic
briefs only. Nothing below has been run.

| Task | Measures |
|---|---|
| E1 compose a 150-word, three-constraint prompt in several bursts with a pause to think | time to submit, constraints lost |
| E2 withdraw the second sentence and rephrase it | actions needed, wrong text removed |
| E3 include two identifiers, a path and a flag | symbol errors sent |
| E4 find a planted mishearing at the start of a long buffer | detected before commit (D1) |
| E5 commit a three-line prompt into a terminal agent | lines sent early |
| E6 change focus before commit, by voice and by CLI | where the text went |

Compare typing, direct dictation, staged, and the client's own editor. **Adopt** buffer
editing only if E2 or E3 shows staged mode losing to fixing the text in the client.
Unintended submits have no tolerance.

Failure and security cases to add: a mishearing that turns prose into "send it" with
`spoken_commit` on; "scratch that" after commit with an empty buffer (today it backspaces
the committed text); another speaker during a hold; a canary searched for in logs.

## 8. Dataflow, privacy, injection, permissions

```mermaid
flowchart LR
  mic[Microphone] --> y[YazSes, local] --> b[Buffer, in memory]
  b -->|review| n[CLI / notification]
  b -->|commit| w[Focused window] -->|user presses Enter| v[Agent vendor]
  b -->|send to| c[Desktop client] -->|user presses Enter| v
```

No new network path is proposed. A full review display (P1) puts dictated text in a
terminal scrollback or notification history, so show it only on request. Keeping the buffer
on disk for crash recovery would create a new store of user content: **reject** without its
own decision. Staged text is data for the user to read; nothing in it may be treated as a
YazSes command, and staged mode grants no tool or file permission.

## 9. Outcome

| Item | Decision |
|---|---|
| D2 to D7 as issues under the existing staged work | **Adopt** as proposed follow-ups; not fixed here |
| P1 full review on request | **Adopt**, proposed first |
| P2 to P6 as review rules | **Adopt**, proposed |
| Multi-line handling in terminals (P3) | **Defer** until terminals are checked |
| Editing inside the buffer, review window, crash persistence | **Defer**, defer, **reject** |
| Voice submit of agent prompts | **Reject** (ADR-030, ADR-031) |
| New ADR | **Not needed now**. P2 changes what spoken commands do while staged, and a review window would be new surface; either would need a recorded decision |

## 10. Limits and unverified items

- No runtime reproduction of D1 to D7, and no client, terminal or desktop was driven.
- Grammar matching was read, not executed; macros or a non-English command language can
  change D2 and D3.
- How xdotool, wtype, unicode and clipboard backends deliver a newline was not traced.
- External pages were read as fetched on 2026-12-25; only the parts cited.
- No search for user studies of voice prompt revision beyond the #799 note.
