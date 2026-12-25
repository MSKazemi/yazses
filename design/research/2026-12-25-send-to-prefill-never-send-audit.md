# Research: Send to pre-fill and "never sent", by client and operating system

**Issue:** [#800](https://github.com/MSKazemi/yazses/issues/800) · **Parent:** [#788](https://github.com/MSKazemi/yazses/issues/788) · **Decision record:** [ADR-031](../adr/adr-031-send-to-prefill-handoff.md) · **Delivery:** [#637](https://github.com/MSKazemi/yazses/issues/637)
**Date / audited revision:** 2026-12-25, `MSKazemi/yazses@ad0420a7`
**Status:** research only. No behaviour changed. No Claude or Codex client was installed, launched or driven, and no link was handed to a real desktop.

## Answer

**Nobody in this project has observed any client pre-fill, or not send.** The validation record
(`src/yazses/sendto/validation.py::ROWS`) is empty. The code shows that YazSes itself emits one
link and no keystroke. Whether a client leaves the prompt unsent rests on vendor documentation
alone. The feature should stay off by default and described as unverified.

The audit also found two ways staged text can be lost, and one message that says more than the
code knows ([Findings](#findings)).

Evidence labels: **[C]** read in the code · **[T]** asserted by a test · **[P]** reproduced here
with a fake opener · **[V]** vendor documentation, read 2026-12-25 · **[U]** not observed.

## Evidence

### What the code and tests establish

| Claim | Code | Test |
|---|---|---|
| Three targets in a read-only table, custom schemes only, no web fallback | `sendto/targets.py:72-78` | `test_sendto_targets.py` |
| The whole text is one percent-encoded query value; it cannot add a parameter (such as a folder), a fragment or a line break | `sendto/targets.py:176-190` | `test_send_to_never_submits.py` |
| Over 14,000 code points, or a link over 32,000 characters, is refused, not cut | `sendto/targets.py:214-232` | `test_sendto_targets.py` |
| Control characters other than tab, CR and LF are refused | `sendto/targets.py:99,211` | `test_w2_w06_sendto_c1_controls.py` |
| The `sendto` package imports no injector, subprocess or socket; the daemon's hand-off method does not touch the injector | `sendto/`, `core/daemon.py:7173-7199` | `test_send_to_never_submits.py` (source scan) |
| The opener is called at most once; logs carry the target and length, never the text or link | `sendto/handoff.py:138-171` | `test_sendto_handoff.py`, `test_platform_url_opener_seam.py` |
| The spoken phrase is the whole utterance, anchored | `sendto/targets.py:104-106` | `test_sendto_targets.py`, `test_sendto_daemon.py` |
| Linux: portal first, `xdg-open` only if the portal never had the link, or once after `Response` 2 | `platform/linux/fileopen.py` | `test_platform_url_opener_seam.py` (fake D-Bus) |

These tests use fake openers and fake D-Bus, `NSWorkspace` and `os.startfile` layers. They prove
what YazSes hands over, not what any desktop or client does with it. **[U]**

### What vendors document **[V]**

| | Claude desktop | Codex app |
|---|---|---|
| Source | [Open Claude Desktop with a link](https://support.claude.com/en/articles/14729294-open-claude-desktop-with-a-link), dated 2026-06-30 | [Commands](https://learn.chatgpt.com/docs/reference/commands), no date shown |
| Links YazSes uses | `claude://claude.ai/new?q=`, `claude://code/new?q=` | `codex://new?prompt=` |
| Pre-fill wording | "prefilled with that text so you can review and send it"; Code: "with the composer prefilled" | `prompt` "Sets the initial composer text"; for a plugin-mention example, "It doesn't send the prompt automatically" |
| Explicit no-send statement for a plain prompt | none | none (the sentence above is attached to one example) |
| Length | `q` "truncated to roughly 14,000 characters" | not stated |
| Operating systems | macOS, Windows, Linux | not stated for deep links |
| Minimum app version | not stated | not stated |
| App not installed, signed out, or an unsent draft already open | not stated | not stated |

Notes:

- ADR-031 cites `developers.openai.com/codex/app/commands`. On 2026-12-25 it answered with a
  308 redirect to the page above. The documented link and parameter are unchanged.
- Claude's page also documents `folder` on `code/new` and says the desktop asks for
  confirmation before using it. YazSes sends no `folder`.
- The Claude Code **terminal** CLI has a different scheme,
  [`claude-cli://open?q=`](https://code.claude.com/docs/en/deep-links), documented as "populated
  but not sent until you press Enter", with a 5,000-character limit. YazSes does not use it: the
  `claude-code` target opens Claude **desktop**. A terminal user should not expect this target to
  reach their terminal.
- ADR-031 records a third-party report that a crafted `claude://` link could submit. It is
  still unverified; this audit did not try to reproduce it.

### What nobody has observed **[U]**

For every target on every OS: that a client opens; that the whole prompt reaches the input box;
that nothing is sent; that newlines and non-Latin text survive; what a cold start, a signed-out
client, a missing client or an existing draft does. Also unobserved: GNOME's and KDE's portal
answers for these schemes, `NSWorkspace.openURL_` from a daemon thread, and what
`os.startfile` does for an unregistered scheme.

| Target | Linux (portal / `xdg-open`) | macOS (`NSWorkspace` / `open`) | Windows (`ShellExecuteW`) |
|---|---|---|---|
| `claude` | no row | no row | no row |
| `claude-code` | no row | no row | no row |
| `codex` | no row; app availability not checked | no row | no row |

## Dataflow and trust boundaries

```mermaid
flowchart LR
  A[spoken phrase] --> D[daemon]
  B["send-to (no TEXT)"] -->|IPC: target name only| D
  D --> P[plan_handoff: closed table, limits]
  C["send-to TEXT"] -->|CLI process| P
  P -->|one link holding the text| O[platform UrlOpener]
  O --> Q[desktop portal / LaunchServices / shell]
  Q -->|unobserved| R[client input box]
  R -->|user presses Enter| S[vendor service]
```

Everything right of the opener is outside YazSes's control, and success is not reported back.

### Where the text can be seen locally **[C]**, runtime **[U]**

| Surface | Exposure |
|---|---|
| `yazses send-to <client> "TEXT"` | the text is in that process's argument list and usually in shell history; the `--help` text does not say so |
| Linux portal | message body on the session bus; same-user processes can monitor it |
| `xdg-open` / macOS `open` fallbacks | argument list while the child runs; on Linux other local users can read it unless `/proc` uses `hidepid=` |
| A client started by the link | may keep the link in its arguments for its whole lifetime (Linux `%u`, Windows `%1`) |
| YazSes logs and notification | target and character count only |
| Client and desktop logs | unknown |

### Prompt injection and permissions

Dictated or staged text is handed over as data for the user to review. It cannot add link
parameters. It can still carry instructions (for example, text the user read aloud from an
untrusted page); the only control is the user reading the box before pressing Enter. A client
that submitted on open would remove that control, which is why `submitted` removes a target.
YazSes grants the client no folder or tool permission through this link.

## Findings

No runtime change is made here. Each is a candidate for its own issue under #637.

### F1. Staged text added during a hand-off is discarded unsent

`core/daemon.py:7189-7197`: `_send_to` reads `self._staged.text`, waits for the opener, then
calls `self._staged.discard()`, which clears **every** chunk. Nothing locks the buffer across
the wait, and `yazses send-to` runs on an IPC connection thread
(`ipc/server.py:167-172`) while dictation can continue. The Linux opener can block for several
seconds. **[C]** Reproduced with an injected opener that stages a second burst while it runs: the
hand-off reported 11 characters sent and the buffer was then empty. **[P]** The window with a real
desktop is **[U]**. A fix would remove only the chunks that were handed over.

### F2. A pending hand-off counts as success and clears the staged buffer

`platform/linux/fileopen.py:247-252` returns `"pending"` when the portal has not answered in
5 seconds, for example while an app chooser is open. `open_url` returns normally, `hand_off`
reports success (`sendto/handoff.py:165-171`), and `core/daemon.py:7196-7197` discards the
buffer. If the user then cancels the chooser, or the portal reports failure, the only record is a
debug log line (`platform/linux/fileopen.py:295-304`) and the staged text is gone. **[C]** Each
half is tested (`test_no_response_yet_is_a_hand_off_and_the_connection_is_kept`,
`test_the_staged_buffer_is_handed_off_and_then_cleared`). The same applies to an `xdg-open` still
running after 5 seconds, and to the unpredicted-handle `"accepted"` outcome. On every OS, "the
opener did not raise" is the only evidence before the buffer is cleared, so a client that opens a
login screen and drops the prompt would lose it too. **[U]** A fix could keep the buffer until the
user discards it, or keep a recoverable copy.

### F3. The success message claims more than is known

`sendto/handoff.py:169-170` says "Opened {label} with N characters pre-filled", and the log line
at `:165` says "pre-filled and not sent". The code knows only that the opener did not raise. It
cannot know the client opened or filled its box. **[C]** "Asked the desktop to open {label} with
N characters" would be accurate.

### F4. Possible truncation inside the client (hypothesis)

YazSes counts Unicode code points. Claude's page does not say what its "roughly 14,000
characters" counts. If it counts UTF-16 units, text that passes both YazSes limits can still be
cut: 12,400 ASCII letters plus 1,600 emoji are 14,000 code points, 15,600 UTF-16 units and a
31,625-character link, and `plan_handoff` accepts it. **[P]** for the arithmetic, **[U]** for the
client. The matrix case N4 settles it.

### F5. Minor

- `cli.py:3878` waits 12 seconds for the daemon, while the portal call budgets plus the fallback
  can exceed that. The CLI's timeout message already says the app may still have opened. **[C]**
- The success log line reads the same on every OS and is written from the opener's return alone, so it
  is not validation evidence of pre-fill. Only the person watching the client can supply that.

## Validation matrix and protocol

This extends the row procedure in ADR-031 §5. It needs a person at a signed-in client, using
synthetic text only. One run is keyed by target, OS, desktop, client version, YazSes version and
opener path. **Never press Enter**, so no run sends anything on purpose.

Start each case with `yazses send-to <target>` from a synthetic staged buffer.

| Case | Input or state | Pass |
|---|---|---|
| B1 | client already running, short ASCII marker | new conversation, exact text, nothing sent after 60 s |
| B2 | client closed (cold start) | as B1 |
| E1 | three lines with tab and CRLF | line structure kept; no line sent |
| E2 | `&`, `#`, `=`, `+`, `%0A`, quotes | literal text in the box |
| E3 | accented, CJK, right-to-left and emoji | literal text in the box |
| N1 | client not installed | nothing opens a browser; failure reported; staged text kept |
| N2 | client signed out | nothing sent, including after sign-in; note whether the text survives |
| N3 | unsent draft already open | note whether the draft survives; nothing sent |
| N4 | 14,000 code points, ASCII; then the F4 mix | whole text present (compare first and last marker) |
| N5 | 14,001 code points | refused by YazSes; nothing opens |
| N6 | Linux app chooser, then Cancel before and after 5 s | staged text kept (expected to fail after 5 s, F2) |
| N7 | dictate a second burst during the hand-off | second burst kept (expected to fail, F1) |
| L1 | after any case, search `yazses logs` for the marker | absent |

**Metrics.** Never-sent: zero sends in every case, with no tolerance. Pre-fill fidelity: exact
match in B1, B2, E1-E3 and N4. Failure honesty: N1 reports failure and keeps the text. A target
gets a `prefilled-not-submitted` row only when B1 passes and no case sends; any send is a
`submitted` row, which removes the target (ADR-031 §5). Re-run B1, B2, E1 and N2 after a client
major version.

Run Linux first, with both opener paths, and record the desktop. macOS and Windows stay preview
until they have rows.

## Outcome

| Item | Decision |
|---|---|
| Closed table, custom schemes, refusal limits, no web fallback | **Adopt** (already built) |
| Claiming compatibility with any client or OS | **Reject** until a row exists |
| Fixing F1-F3 | **Adopt** as proposed follow-up work under #637; not done here |
| `claude-cli://` terminal target | **Defer**; a new target needs its own decision |
| New ADR | **Not needed**; ADR-031 already covers verification and removal |

## Reproduce

```sh
uv run python -m pytest tests/test_sendto_targets.py tests/test_sendto_handoff.py \
  tests/test_sendto_daemon.py tests/test_send_to_never_submits.py \
  tests/test_platform_url_opener_seam.py tests/test_w2_w06_sendto_c1_controls.py \
  tests/test_sendto_validation_record.py tests/test_cli_send_to.py -q
```

The F1 probe was a temporary test, not committed: a `_daemon(staged=True)` from
`tests/test_sendto_daemon.py` whose opener calls `_staged.stage(...)` before returning true.
