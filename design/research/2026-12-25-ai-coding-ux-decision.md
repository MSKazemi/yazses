# Decision memo: the minimal AI-coding UX and compatibility decision

**Issue:** [#805](https://github.com/MSKazemi/yazses/issues/805) · **Parent:** [#788](https://github.com/MSKazemi/yazses/issues/788) · **Direction:** [ADR-030](../adr/adr-030-agent-era-direction.md)
**Date / audited revision:** 2026-12-25, `main` @ `ad0420a7`
**Status:** proposal for the maintainer. Nothing here is accepted or authorised. No behaviour
changed. Nothing was run: no test, daemon, desktop or agent client, and nobody was observed.

## 1. Proposed decision

The one workflow worth developing is:

> **A long prompt, dictated in bursts, can be read in full and reaches a coding agent whole
> and unsent.**

It fits [ADR-030](../adr/adr-030-agent-era-direction.md): YazSes stays the microphone and the
user presses Enter. It justifies **no new capability, tool, config key or network path**. In
order:

1. **Land the existing fixes** (section 3). They are written and untested.
2. **Verify delivery against real clients and terminals** (section 5).
3. **Then decide one gap:** a committed prompt with a line break in the middle, typed into a
   terminal agent (section 4).
4. **Measure** whether dictation helps at all before claiming that it does.

**A new ADR is not needed for steps 1, 2 and 4.**
[ADR-031](../adr/adr-031-send-to-prefill-handoff.md) covers hand-off, verification and removal
of a target; [ADR-032](../adr/adr-032-mcp-discoverability.md) covers the MCP side. Neither
says what delivery of a *staged* buffer must guarantee. Section 7 outlines a record for that,
to be written only if the maintainer wants those rules to bind.

## 2. Inputs

Five of the notes are on unmerged branches, so they are named here, not linked.

| Question | Note (path under `design/research/`) | Where | Its outcome |
|---|---|---|---|
| Workflows, [#799](https://github.com/MSKazemi/yazses/issues/799) | `2026-12-25-developer-voice-workflows-for-coding-agents.md` | `docs/799-developer-voice-workflows-review` @ `d868988a` | No source shows a time saving. Measure long prompts, follow-ups and correction |
| Send to, [#800](https://github.com/MSKazemi/yazses/issues/800) | `2026-12-25-send-to-prefill-never-send-audit.md` | `docs/800-prefill-never-send-review` @ `128c951d` | No client observed to pre-fill or not send. Two ways to lose staged text |
| MCP Apps, [#801](https://github.com/MSKazemi/yazses/issues/801) | `2026-12-25-mcp-apps-transcript-review-panel.md` | `docs/801-mcp-apps-review-panel` @ `543ae86e` | A panel cannot gate disclosure. Reject or defer; no ADR |
| Long prompts, [#802](https://github.com/MSKazemi/yazses/issues/802) | `2026-12-25-long-prompt-composition-and-commit.md` | `docs/802-long-prompt-composition` @ `f1b4c98e` | Seven defects (D1-D7) and six invariants (P1-P6) |
| Inbound context, [#803](https://github.com/MSKazemi/yazses/issues/803) | `2026-12-25-inbound-context-injection-addendum.md` | `docs/803-agent-context-threat-model` @ `f665fe11` | Context may bias recognition, never act |
| Vocabulary, [#804](https://github.com/MSKazemi/yazses/issues/804) | [code-aware correction](2026-11-05-code-aware-correction-and-spoken-technical-vocabulary.md) | `main` | Measure first |

The [2026-11-03 trust-boundary audit](2026-11-03-agent-mcp-trust-boundary-audit.md) is on `main`.

## 3. What is newer than those notes

Fix branches pushed after the audits answer most of their defects. **None is on `main`, none
had an open pull request when checked, and their commit messages say tests were not run.**
This memo read commit messages and parts of the diffs; it did not review them.

| Branch @ head | Addresses, as its commits claim |
|---|---|
| `fix/staged-mode-defects` @ `9f5aa2f2` | #802 D1-D7; #800 F1, F2 (it contains `fix/sendto-keeps-staged-text`); unrelated recording-state fixes |
| `fix/mcp-warnings-and-budget` @ `67f77d08` | #801 both defects; #803 IN-2, IN-4/IN-5 and G1; refusal when an `ask_human` question was never spoken; cleanup line breaks and truncation |
| `fix/reported-leftovers` @ `89762ec8` | #800 F1-F3 and the failed staged commit; unrelated small fixes |

A trial merge of each pair reported a conflict in `CHANGELOG.md` only. A clean textual merge
of `core/daemon.py` does not show the combined behaviour is right.

Not found in those branches: single-line minutes strings (#803 IN-6), MCP tool annotations,
`caller` authentication and the ADR-019 row (G3, G4, G11), and #800 F4 (client truncation,
a hypothesis).

Two changes there need the maintainer, not only a reviewer:

- `2ac24aa0` changes what spoken commands do while text is staged: on the dictation key,
  anything that could edit or submit is held.
- `bd278c9a` adds the full buffer text to the `staged` IPC reply. The field is additive, but
  IPC is L3 under `AGENTS.md`.

## 4. The remaining gap: line breaks into a terminal agent

`b8be0df0` (the D4 fix) keeps a line break between two bursts and trims it from both ends.
So a commit no longer *ends* with Return, but it can contain one. The ydotool and portal
paths type `\n` as Return (`inject/ydotool.py:365`, `inject/keysyms.py:77-78`), and Claude
Code documents that Enter submits
([terminal setup](https://code.claude.com/docs/en/terminal-config), as read by the #802
note). **Inference:** the first part of a multi-line prompt would be sent early. Nobody has
observed it. Send to does not help a terminal user: the `claude-code` target opens the
desktop app (#800 note).

| Option | For | Against |
|---|---|---|
| A. Document it only | No code | An early send cannot be undone |
| B. Refuse a multi-line commit into a terminal window, keep the buffer | Small, fails closed | Terminal detection is per platform; a refused prompt needs another route |
| C. Deliver by paste into terminals | Keeps the structure | Depends on bracketed paste, unverified per terminal; uses the clipboard |
| D. Send the client's own newline chord (Ctrl+J) | Keeps the structure without the clipboard | Per-client table that goes stale; wrong chord in a shell |

**Proposal:** run cases E5/N2 (section 5) first. If any terminal agent sends early, adopt B,
and move to C only for terminals where C has been observed. **Reject** D.

## 5. Acceptance metrics

Synthetic text only. The case definitions are in the notes named above.

| Gate | Cases | Pass |
|---|---|---|
| Never submitted | #800 B1, B2, E1, N2; #802 E5 | 0 sends. No tolerance |
| Readable before delivery | #802 P1: 2,000-character buffer, marker first | Marker visible |
| Pending text is inert | #802 P2: "undo that", "new line", "press enter", "undo the last word" | 0 edit or submit keys from the dictation key |
| Same guards on every route | #802 P4: CLI commit into a password field, or with no target | Refused, buffer kept |
| Nothing lost | #800 N1, N6, N7; #802 P5 | 0 characters lost |
| Fidelity | #800 E1-E3, N4 | Exact text in the box |
| MCP honesty | Silent input to `transcribe` | Warning in the result; a clean transcript unchanged |
| No content in logs | #800 L1; #799 N8 | Marker absent |
| Worth claiming | #799 protocol, W1-W3 | Median time to submit at least 20% below typing, completion not lower, meaning errors not higher |

The last row is the #799 note's proposed threshold, not a finding. Until it passes, no page
should say voice is faster for agent prompts.

## 6. Compatibility and migration policy (proposed)

- **Existing installs:** `[staged]`, `[sendto]` and `ask_human` stay off by default. No config
  key, CLI command or MCP tool is added, renamed or removed by this decision.
- **Behaviour changes** from section 3 reach only users who turned staged mode on. Each needs
  a `CHANGELOG` entry; the command key remains the way to run a held command.
- **IPC:** additive fields only, and a newer CLI must work with an older daemon, as
  `bd278c9a` does by falling back to the preview.
- **MCP:** stdio only, the same two tools, plain text results. MCP Apps stays unwired.
- **Client claims:** one row per target, operating system and client version
  ([ADR-031](../adr/adr-031-send-to-prefill-handoff.md) section 5). Re-run B1, B2, E1 and N2
  after a client major version. A target seen to submit is removed.
- **Order:** Linux first. macOS and Windows stay preview until they have their own rows.

## 7. Outline for a record, if wanted (not a decision, no number reserved)

**Title:** Delivering dictated text to an agent: pending text is inert, delivery adds no submit.
**Status:** Proposed. **Extends:** ADR-030, ADR-031.

1. While text is pending, the dictation key edits only the buffer; the command key is the
   explicit way to act on the app.
2. Every delivery route applies the same guards.
3. Text leaves the buffer only when delivered or discarded. An unconfirmed hand-off keeps it.
4. Delivery adds no Enter the user did not ask for and none at the end; a line break that
   would submit is refused or delivered by a route observed not to submit.
5. Context from a window, screen or repository may bias recognition, never dispatch.

**Consequences:** some commands stop working mid-composition; an unconfirmed hand-off leaves
text the user must discard. **Rejected:** voice submit, a configurable target URL, keeping the
buffer on disk. **Without the record,** these remain tests and review habits.

## 8. Alternatives to the recommended workflow

| Alternative | Verdict | Reason |
|---|---|---|
| Editable review window or in-buffer "replace X with Y" | Defer | New surface under the freeze; agent clients have their own editors (#802) |
| MCP Apps review panel | Reject | The host already holds the tool result (#801) |
| Code-aware correction, editor symbols, local rewrite | Defer until measured | #804 |
| `claude-cli://` terminal target | Defer | A new target needs its own decision (#800). Revisit if option B bites |
| Voice approval of agent permission prompts, voice submit | Reject | ADR-030 section 4 |
| Do nothing | Reject | Known ways to lose or submit staged text remain on `main` |

## 9. Delivery ownership

[#637](https://github.com/MSKazemi/yazses/issues/637) Send to,
[#638](https://github.com/MSKazemi/yazses/issues/638) `.mcpb` and
[#639](https://github.com/MSKazemi/yazses/issues/639) registry were open;
[#640](https://github.com/MSKazemi/yazses/issues/640) `ask_human` was closed. This memo files
no issue.

## 10. Limits and unverified items

- The defects are read from code in the source notes, not reproduced here (#800 reproduced F1
  with a fake opener).
- The fix branches were not tested, built or fully read. Their heads may have moved.
- External pages were not re-read; vendor statements are as the source notes recorded them.
- No user evidence backs the choice of workflow. It rests on the #799 inference and on the
  safety of an action that cannot be undone.
- How xdotool, wtype, unicode and clipboard backends deliver a newline was not traced.
