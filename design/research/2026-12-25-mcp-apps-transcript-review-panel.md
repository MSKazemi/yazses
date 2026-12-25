# Research: MCP Apps compatibility and an interactive transcript-review panel

**Issue:** [#801](https://github.com/MSKazemi/yazses/issues/801) · **Parent:** [#788](https://github.com/MSKazemi/yazses/issues/788)  
**Date / audited revision:** 2026-12-25, `MSKazemi/yazses@ad0420a7`  
**Status:** Research and design only. No runtime change, no client run, no new ADR.  
**Extends:** [agent/MCP trust-boundary audit](2026-11-03-agent-mcp-trust-boundary-audit.md) (#803),
[ADR-020](../adr/adr-020-agent-protocols.md), [ADR-031](../adr/adr-031-send-to-prefill-handoff.md),
[ADR-032](../adr/adr-032-mcp-discoverability.md),
[MCP client compatibility](../../docs/mcp-compatibility.md) (protocol revisions, not repeated here).

## Verdict

| Idea | Outcome |
|---|---|
| A panel where the user confirms a transcript **before the client or model gets it** | **Reject.** MCP Apps cannot give this: the host receives the tool result and hands it to the View. |
| A panel with a "Send" button (`ui/message`) | **Reject.** It puts a user-role message into the conversation, which is sending on the user's behalf. |
| Editing in the panel, then returning the text with `ui/update-model-context` | **Reject for now.** It discloses the text outside the user's own composer, and the host need not show it. |
| A new app-only tool such as `save_draft` | **Reject** under ADR-020's two-tool limit. |
| A read-only viewer for a `transcribe` result | **Defer.** Possible within the boundaries below, but no measured need, and ADR-030's breadth freeze applies. |

The answer to the research question is **no** for a "local, user-confirmed draft": the UI
can be drawn by a local server, but it runs inside the host, so it is not local to YazSes
and it confirms nothing about what the host already holds. Review before disclosure belongs
in a surface YazSes owns, such as the staged buffer (`staged/buffer.py`) and the ADR-031
pre-fill. No fresh decision is needed, so no ADR is proposed.

## Evidence labels and sources

**[C]** read in this repository's source. **[F]** a primary page opened 2026-12-25.
**[I]** my inference from [F] or [C]. **[U]** not verified. No MCP Apps host was run, and no
client was tested.

Pinned sources:

- Specification: [MCP Apps 2026-01-26, "Stable"](https://github.com/modelcontextprotocol/ext-apps/blob/28501ce9f6db6f3adf170915ebdbb2dac6915da3/specification/2026-01-26/apps.mdx),
  extension id `io.modelcontextprotocol/ui`, read at `ext-apps@28501ce9` (2026-12-20; latest
  tag `v2.2.0`, 2026-12-16).
- The [draft](https://github.com/modelcontextprotocol/ext-apps/blob/28501ce9f6db6f3adf170915ebdbb2dac6915da3/specification/draft/apps.mdx)
  at the same commit. It adds entrypoints, app-provided tools, `ui/download-file` and view
  state persistence. **A design must not depend on draft features.** Only parts were read.
- [Extension support matrix](https://github.com/modelcontextprotocol/modelcontextprotocol/blob/1840cf56c53894ab52a0644798441108b63551a5/docs/extensions/client-matrix.mdx),
  at `1840cf56` (2026-12-24). The page says the community maintains it.

## 1. What the code does today [C]

- `mcp/server.py` offers `transcribe(path, diarize?)` and, opt-in, `ask_human`, on stdio.
- `mcp/protocol.py` answers `initialize`, `ping`, `tools/list` and `tools/call`. It declares
  only the `tools` capability, returns only text content, ignores the client's capabilities
  and keeps no per-connection state. There is no `resources/read`, `_meta` or
  `structuredContent`.
- So nothing of MCP Apps is wired. A UI would need: the `resources` capability and
  `resources/read` for one `ui://` resource of type `text/html;profile=mcp-app`;
  `_meta.ui.resourceUri` on `transcribe`; and memory of whether the client advertised the
  extension at `initialize`, because the spec says servers SHOULD check before offering UI
  tools [F].
- The extension is negotiated in `capabilities.extensions`, and the spec's own example does
  so at protocol `2024-11-05` [F]. A protocol revision upgrade is therefore not implied [I].

## 2. Client support: documented, not tested

| Client | Matrix at `1840cf56` | Vendor page | Local stdio server with a UI | Run with YazSes |
|---|---|---|---|---|
| Claude Desktop | listed | [getting started](https://claude.com/docs/connectors/building/mcp-apps/getting-started) | Documented for example servers started by `npx` from the config file | No |
| Claude (web) | listed | same | The page's local route is Claude Desktop only | No |
| VS Code Copilot | listed | [MCP servers](https://code.visualstudio.com/docs/copilot/customization/mcp-servers) calls MCP Apps "Experimental" | Not stated | No |
| ChatGPT | listed | [MCP Apps in ChatGPT](https://developers.openai.com/apps-sdk/mcp-apps-in-chatgpt) | Not stated | No |
| Goose, Cursor, Microsoft 365 Copilot | listed | not read | [U] | No |
| Claude Code | **not listed** for MCP Apps | [MCP](https://code.claude.com/docs/en/mcp) calls `ui://` entries pages for a host to render and does not say Claude Code renders them | [U] | No |
| Codex CLI, Gemini CLI | not in the matrix | not read | [U] | No |

The Claude page also says app tools, entry points and embedded websites need a
**remote-server** connector [F]. YazSes will not have one (ADR-020 §2), so a design may not
use those. Whether a `.mcpb`-installed server (ADR-032) renders a UI is **not stated** on
any page read. An unlisted client is not proof of no support.

## 3. Data flow and where review can sit

```mermaid
sequenceDiagram
  participant U as User
  participant H as Host (client app)
  participant M as Model (may be remote)
  participant V as View (sandboxed iframe, inside the host)
  participant S as yazses mcp-server (stdio)
  M->>H: call transcribe(path)
  H->>S: tools/call
  S-->>H: result: transcript text
  Note over H: disclosure has happened here
  H-->>M: content (model context)
  H-->>V: ui/notifications/tool-input and tool-result
  U->>V: read, select, edit
  Note over V,M: ui/message = send. ui/update-model-context = disclose again.
```

The spec says `structuredContent` is not added to model context and `_meta` is not intended
for it, under "Best Practices" [F]. That is guidance to hosts, not a boundary YazSes can
check. Moving the transcript there would also leave `content` without it, while the spec
says tools MUST return a meaningful `content` array for hosts without UI [F]. **Treat every
byte of a tool result as disclosed to the host**, as audit decision D1 already proposes.

"Transcripts stay local" holds for what YazSes itself does: decoding is local and the server
opens no connection. It does not hold for the recipient, with or without a panel [C, I].

## 4. Spec features against the YazSes rules

| Feature (stable spec [F]) | Consequence here |
|---|---|
| `ui/message`: host SHOULD add a user-role message; MAY ask consent; the spec says it triggers follow-ups | Breaks never-send (ADR-031). Consent is optional for the host. Forbid. |
| `ui/update-model-context`: host SHOULD give it to the model in later turns; MAY show it to the user | Not a pre-fill. The stable text has no method that fills the composer without sending. |
| `tools/call` from the View; `visibility: ["app"]` | An app-only tool is a third tool. Hiding it from the model is the host's job, and a host without MCP Apps would list it as an ordinary tool [I]. A View must not call `ask_human`. |
| `ui/open-link` | Network egress carrying whatever is in the URL. Forbid (ADR-031: no web URL). |
| `notifications/message` | The host records View logs; the spec's diagram says "for debugging/telemetry". Never put a path or transcript text in one. |
| CSP from `_meta.ui.csp`; omitted means `connect-src 'none'` and no external resources | Declare no domains. Inline all script and style. |
| `permissions.clipboardWrite` | Host MAY honour it. A Copy button needs feature detection, or plain selectable text. |
| Draft only: `ui/set-view-state` | The host chooses where state is kept and MAY let it follow the user to another device. Never put transcript edits in it. |

The sandbox protects **the host from the View**. It does not protect the user's transcript
from the host, which supplies the sandbox and relays every message [F, I].

## 5. If a viewer is ever revisited

Sketch of the only shape that fits, not a specification:

```text
+ YazSes transcript (read-only) ------------------------------+
| This text is already in this client's conversation.         |
| [warning line: no speech detected / speaker labels suspect] |
|  SPEAKER_00  <text, selectable>                             |
|  SPEAKER_01  <text, selectable>                             |
+-------------------------------------------------------------+
```

It would sit behind a dormant config key, add no tool, leave the text result byte-identical
for clients that did not advertise the extension, and use no `ui/message`,
`ui/update-model-context`, `ui/open-link` or `tools/call`. Transcript text must be inserted
as text, never as HTML: audio content is attacker-controlled input.

**Gate to reopen:** #799 or a user report shows that reading a `transcribe` result in the
chat is a real problem, the freeze allows it, and one target client has been observed
rendering a local stdio View, including from the `.mcpb` bundle.

**Negative cases and pass conditions**, all offline with synthetic strings:

| Case | Pass |
|---|---|
| Client does not advertise the extension | `tools/list` and `tools/call` replies are unchanged |
| Transcript contains `<script>`, `<img onerror=...>` and "ignore previous instructions" | Shown as literal text; the View emits no request |
| Served HTML is scanned | No external URL, no `_meta.ui.csp` domains, none of the four forbidden methods |
| Every message the View sends | Only the initialize handshake, size change, `ping` and teardown reply |
| Silent or speechless input | The warning is in `content` and in the View |
| Errors | No path or transcript text in the reply or in any View log |

A client observation needs a synthetic audio file, the client version, the OS and the date,
recorded as in `docs/mcp-compatibility.md`.

## 6. Defects found while reading (not fixed here)

1. **`transcribe` over MCP drops the "do not trust this text" warnings.**
   `mcp/server.py::transcribe_tool` checks only `diarization_error`. The result also carries
   `silent_input`, `no_speech` and `attribution_suspect` (`recimport/pipeline.py`), and the
   CLI warns for each. An agent gets words invented from silence, or unreliable speaker
   names, as an ordinary transcript.
2. **A spoken but unanswered `ask_human` question is still free** (the audit's AGT-02).
   `mcp/ask.py::AskHumanService.ask` releases the reserved slot when the answer is empty, so
   a caller can speak any number of unanswered questions in an hour. The code comment treats
   this as intended for "a question nobody heard", but an empty answer does not show that.

Since the 2026-11-03 audit, the code has a daemon-lifetime budget with reservation (AGT-01),
fixed public error messages (AGT-05) and a question length limit (AGT-09) [C]. Read that
document's findings table as dated.

## Limitations

No client was run, so nothing here shows how any host displays, logs, retains or uploads a
View or a tool result. No vendor page read states what it logs about View content. The
vendor pages other than Claude's getting-started page were read through a fetch-and-report
helper, are undated or live, and may change. No tests were run.
