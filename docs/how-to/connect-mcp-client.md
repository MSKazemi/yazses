---
title: Connect YazSes to an MCP client
description: Let an AI agent transcribe files on your machine, and optionally ask you a question out loud, by connecting yazses mcp-server to Claude Desktop, Claude Code or any other MCP client — by bundle, by hand, or from the MCP registry.
---

# Connect YazSes to an MCP client

`yazses mcp-server` is an [MCP](https://modelcontextprotocol.io) server. An MCP client,
such as Claude Desktop, Claude Code or an editor with MCP support, starts it as a child
process and talks to it over stdin and stdout. It opens no network port, and
transcription runs on your machine.

It offers two tools:

| Tool | What it does | Offered when |
|---|---|---|
| `transcribe` | Turns an audio or video file into text on this machine. Nothing is uploaded. | always |
| `ask_human` | Lets an agent ask you a question out loud and get your spoken answer back. | `[mcp] ask_human = true` |

On Windows, `transcribe` does not read network paths such as `\\host\share\x.wav`. Copy the
file to a local drive first.

`ask_human` needs the YazSes daemon running (`yazses start`). An hourly budget limits how
often agents may interrupt you, and your answer goes back to the agent, never into the
window you had open. See the [CLI reference](../cli-reference.md#yazses-mcp-server) for
the details.

**Install YazSes first.** Every route below runs the `yazses` command already installed
on your machine. None of them installs YazSes for you. If you have not installed it, start
with [Get started](../get-started.md), and check that `yazses --version` works in a
terminal.

**Which clients work.** [MCP client compatibility](../mcp-compatibility.md) is a dated table
of the protocol revision each major client asks for, and whether it still opens with the
`initialize` handshake that YazSes expects.

## Route 1: the one-click bundle (`.mcpb`)

An MCP Bundle is a single file a desktop client installs by double-click or drag-and-drop.
The YazSes bundle, `yazses-<version>.mcpb`, contains no copy of YazSes: it tells the
client to run `yazses mcp-server`, so your model, your settings and your microphone
permission stay with the install you already have.

1. Get the bundle. It ships with every release from **v2.45.0** on: download
   `yazses-<version>.mcpb` from the
   [GitHub release](https://github.com/MSKazemi/yazses/releases), where it sits beside
   the other downloads. Each release builds it from its own tagged source, lists it in
   `SHA256SUMS.txt`, and attaches its build provenance as
   `yazses-<version>-mcpb.intoto.jsonl`. You can check both as
   [Code signing & verification](../code-signing.md) describes. v2.44.0 and earlier
   releases do not include it. For those, build it from a checkout of the repository
   with `python3 scripts/build-mcpb.py`. The file is written to `dist/`.
2. Open the file with your client: double-click it, or drag it onto the client's
   extension settings.
3. Restart the client if it asks you to, then check that the YazSes tools appear.

The bundle's `manifest.json` follows version 0.3 of the
[MCP Bundle manifest spec](https://github.com/modelcontextprotocol/mcpb/blob/main/MANIFEST.md),
and the test suite checks every build against the spec's published JSON schema. If
`yazses` is not on the client's `PATH`, the bundle's launcher writes the address of the
[install page](../get-started.md) to its error output and exits with status 127,
instead of leaving only a bare "command not found".

On Windows, the `.exe` installer (also used by winget and Chocolatey) names the program
`yazses-cli.exe` and puts a `yazses.cmd` shortcut script beside it. The launcher tries
`yazses` first and then `yazses-cli`. Releases up to and including v2.52.0 tried only
`yazses`, so their bundle cannot start YazSes on such a machine; use
[route 2](#route-2-add-it-to-the-clients-configuration-by-hand) with `yazses-cli` there.

The bundle has not yet been tried in a real client, so if a step above does not match what
your client shows, please [open an issue](https://github.com/MSKazemi/yazses/issues).

## Route 2: add it to the client's configuration by hand

This works with any MCP client. The server entry is:

```json
{"command": "yazses", "args": ["mcp-server"]}
```

Clients that use an `mcpServers` map, such as Claude Desktop's
`claude_desktop_config.json`, take it under a name of your choice:

```json
{
  "mcpServers": {
    "yazses": {"command": "yazses", "args": ["mcp-server"]}
  }
}
```

With Claude Code, one command does the same:

```bash
claude mcp add yazses -- yazses mcp-server
```

If you installed YazSes on Windows with the `.exe` installer, winget or Chocolatey, write
`yazses-cli` instead of `yazses` in these examples. `yazses` is a `.cmd` script there, and
many programs cannot start a `.cmd` script directly.

## Route 3: the MCP registry

The official [MCP registry](https://registry.modelcontextprotocol.io) lists servers that
clients can search for. YazSes is **not listed yet**. The entry is ready, but
publishing it is switched off until the maintainer turns it on. Once it is listed, it will appear as
`io.github.MSKazemi/yazses`, pointing at the `yazses` package on PyPI with the argument
`mcp-server`.

YazSes is also listed in [mcpservers.org](https://mcpservers.org/servers/mskazemi/yazses), a
separate third-party directory. That is not the official registry, and a listing there is not a
security review or an endorsement of the code.

A client that installs from the registry may fetch its own copy of the `yazses` package,
for example with `uvx`, rather than use the one you installed. That copy reads the same
`config.toml`, but it can be a different version, and it has none of the optional
features you added to your own install, such as another speech engine. To use the
install you already have, prefer route 1 or route 2.

## If the client says `yazses` was not found

A desktop app started from the Dock, the Start menu or an application launcher does not
always see the same `PATH` as your terminal. This is common on macOS when YazSes was
installed with `pipx` or `uv tool`, which put `yazses` in `~/.local/bin`.

Use the full path instead. Run `which yazses` (macOS, Linux) or `where yazses` (Windows) in
a terminal, and put the result in the `command` field of route 2, for example
`{"command": "/Users/you/.local/bin/yazses", "args": ["mcp-server"]}`. On Windows, if
`where yazses` shows a file ending in `.cmd`, run `where yazses-cli` and use that result.
The bundle in route 1 looks the command up by name only, so this fix needs route 2.

## Turn on `ask_human`

`ask_human` is off by default and not listed until you turn it on. Add this to your
YazSes `config.toml`, then restart the MCP client so it starts a new server:

```toml
[mcp]
ask_human = true
ask_human_per_hour = 3   # spoken questions allowed per hour, shared by every agent
```

`ask_human` needs a working text-to-speech voice: without one, or when playback fails, it
refuses and does not listen. It also refuses during a meeting or voice enrolment, and takes
one question at a time. Holding the dictation key while it listens takes the microphone
back; the agent is told that a dictation interrupted the question. A question that was
spoken counts against the hourly limit even if you do not answer it. A question the client
cancels while it is still waiting behind another tool call is not asked. If the microphone is
disconnected while you answer, the partial answer is discarded and you get a notification.
The same applies to a Punch-In re-speak.
