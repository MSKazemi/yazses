# Research addendum: context flowing into YazSes (repo, window, selection, meeting audio)

**Issue:** [#803](https://github.com/MSKazemi/yazses/issues/803) · **Parent:** [#788](https://github.com/MSKazemi/yazses/issues/788)  
**Date / audited revision:** 2026-12-25, `main` @ `ad0420a7`  
**Status:** design input only. Source reading; no runtime change, no test run, no model, client,
microphone or desktop used. Nothing here is a reproduced exploit.  
**Extends:** the [2026-11-03 audit](2026-11-03-agent-mcp-trust-boundary-audit.md) and the
[2026-11-06 re-verification](2026-11-06-prompt-injection-via-transcripts-threat-model.md).
Both follow text *leaving* YazSes. The issue also names editor context and user-controlled
repos; this note follows text *entering* YazSes, and updates the status of earlier gaps.

`[C]` = read in source at `ad0420a7`; `[V]` = a third party's published statement; `[I]` = my
inference; `[U]` = unverified. Paths are under `src/yazses/`.

## 1. Inbound dataflow

```mermaid
flowchart LR
  repo["Repo metadata: directory name, HEAD"] --> prompt["Whisper initial_prompt"]
  win["Window title, selection, clipboard"] --> prompt
  screen["Accessibility labels"] --> prompt
  prompt --> asr["Decoder"] --> out["Typed text / voice command grammar"]
  sel["Selected text"] --> llm["Cleanup LLM (rewrite)"] --> keys["Keystrokes"]
  meet["Meeting audio"] --> llm2["Minutes LLM"] --> md["notes Markdown, later read by people or agents"]
```

## 2. Findings

| ID | Observation [C] | Consequence [I] | Not verified |
|---|---|---|---|
| **IN-1** | With `[context]` enabled, window title and selection (clipboard only by opt-in) are mined into `initial_prompt` (`core/daemon.py:8093-8115`, `commands/context.py:47-101`). `[screengrounded]` adds on-screen labels (`core/daemon.py:8120-8128`, `screengrounded/sampler.py:44-51`). | A web page, document or terminal program that controls a title, selection or label can choose decoder hint words. This is a recognition bias, not an instruction channel; it could skew a name, or a word the command grammar acts on. | Whether chosen hints can change what is heard, at any rate. |
| **IN-2** | With `use_git`, the directory name and branch are added to the term list unfiltered, and the branch is read from `HEAD` as text (`commands/git_hint.py:109-121`, `:179-181`; `commands/context.py:92-93`). Git's own [ref-name rules](https://git-scm.com/docs/git-check-ref-format) forbid spaces and control characters [V], but this reader does not apply them, and they do not govern directory names. The only size bound found is 4096 bytes on `HEAD` (`git_hint.py:47`) and a term *count* cap. | A cloned or unpacked tree can put a long phrase into the decoder prompt. | Effect of a long prompt on decoding; whether any library logs the prompt at DEBUG. |
| **IN-3** | The prompt-echo guard drops a transcript that only repeats the prompt, **only when speech was not positively detected** (`core/daemon.py:5721`). | For non-speech the detector accepts, or real speech, hinted words are typed like any others. The guard should stay as it is: a user may really say them. | No rate measured. |
| **IN-4** | Voice rewrite sends the selection to the cleanup model (`core/daemon.py:8937`). The `ollama` and local backends concatenate instruction and selection into one prompt (`postprocess/llm_cleanup.py`, `_prompt`); only the `openai` shape separates roles. Output guards are a length ratio (default 0.5 to 2.0), preservation of "critical" input tokens (`_length_ratio_ok`, `_tokens_preserved`) and a preamble/length check (`commands/rewrite.py:117`). None rejects *added* text or added newlines. | Instructions hidden in selected text can steer the output, which is then typed. This matches what OWASP calls [indirect prompt injection](https://genai.owasp.org/llmrisk/llm01-prompt-injection/) and [improper output handling](https://genai.owasp.org/llmrisk/llm052025-improper-output-handling/) [V]. Requires `[commands] rewrite`, a configured model, and the user speaking a rewrite command. | Whether any particular local model follows such text. |
| **IN-5** | The injector types a newline as Return (`inject/keysyms.py:77-78`, `inject/ydotool.py:365`), and rewrite calls `injector.inject` directly (`core/daemon.py:8925-8933`). | With IN-4, a multi-line rewrite typed into a shell or agent prompt could submit it. This partly answers **G8** of the 2026-11-06 note: newline does become Return on these two paths. | Other backends; whether focus can be a terminal with a usable selection in practice. |
| **IN-6** | Minutes prompts place transcript lines after a `Transcript:` label with no data/instruction marking (`meeting/notes.py:219-233`, `:42-49`); parsed strings are written into Markdown unescaped, action items as checkboxes (`:409-434`, `:478`). | Anyone audible in a meeting can try to plant an action item that a person, or an agent given the notes file, then treats as agreed. The header already says to verify against the transcript. The grammar constrains structure, not string content. | No model run. |

## 3. Status of earlier gaps at `ad0420a7`

| Gap (2026-11-06) | Status [C] |
|---|---|
| G1 raw exception text on the `ask_human` refusal path | **Open**: `mcp/ask.py:141`, returned by `mcp/server.py:199` |
| G3 no tool annotations or server instructions | **Open**: `mcp/protocol.py:304` |
| G4 `caller` unauthenticated | **Open** (a length cap was added): `core/daemon.py:11020`, `mcp/ask.py:127` |
| G5 question length unbounded | **Closed**: `MAX_QUESTION_CHARS = 2000`, `mcp/ask.py:65`, `:109-113` (also closes AGT-09) |
| G6 Kokoro swallows playback errors | **Open**: `tts/kokoro.py:157-158` |
| G7 ambient audio can carry `press enter` | **Open** (by design, unmeasured): `commands/grammars/en.py:77-78` |
| G8 control characters before injection | Partly answered by IN-5 |
| G11 no ADR-019 row for MCP stdio results | **Open**: no `mcp`, `stdio` or `ask_human` match in ADR-019 |
| G2, G9, G10 | Not re-checked |

## 4. Mitigation order and testable invariants

These are proposals. Each runtime change needs its own issue and, where it changes behaviour a
user can see, a maintainer decision.

| Order | Invariant | Negative case (synthetic input only) | Metric |
|---|---|---|---|
| 1 | Model-produced text never adds a line break that the source text did not have, unless the instruction asked for a list or lines. | Fake model returns the selection plus `\nMARKER`; fake injector. | 0 injected Return keys. |
| 2 | Each externally sourced hint term is one token with no whitespace or control characters and has a length cap. | Temporary tree whose directory and `HEAD` hold a long phrase. | No term breaks the bound. |
| 3 | `ask_human` refusals carry fixed text (the G1 proposal in the earlier note). | Fake listener raises with a path sentinel. | Sentinel absent from the reply. |
| 4 | Minutes strings are single-line before rendering. | Fake model returns a task containing `\n## Decisions`. | No new Markdown block. |

**Consent invariant (proposed):** context from a window, screen or repository may bias
recognition, but must never by itself dispatch a command, confirm a held command or add
Return. **Adopt** as a review rule. **Defer** ADR: nothing here needs a fresh decision until
one of rows 1 to 4 is scheduled. **Reject** a heuristic injection detector, as before.

**Egress:** these flows add no network path. Cleanup and minutes use the endpoint or local model
already covered by [ADR-019](../adr/adr-019-egress-inventory-and-escalation.md); a permitted
remote cleanup endpoint would receive the selection during a rewrite [C:
`postprocess/llm_cleanup.py`, `_complete`].

## 5. Limits

The list of inbound sources was found by targeted search, not proved complete. The editor
bridge's symbol input (`use_lsp`) is passed as `False` at the decode call site
(`core/daemon.py:8112`), so it was not followed. `rag`, `agent` and `bridge` were not audited
as wired surfaces. Real-client behaviour remains with #800 and #801.
