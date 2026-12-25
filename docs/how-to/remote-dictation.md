---
title: Voice dictation over SSH — VS Code Remote-SSH, Cursor and remote terminals
description: Dictation that works in remote SSH sessions. Because YazSes types at the OS level rather than inside an application, it works in VS Code Remote-SSH panes, Cursor, integrated terminals and containers with no setup — and can forward text to a remote host's own display over an encrypted tunnel.
---

# Dictate into a remote SSH host

**Read this first — there are two different situations, and the common one needs
no setup at all.**

## Are you in VS Code, Cursor or a local terminal? Then it already works

If you use **VS Code Remote-SSH**, **Cursor**, a JetBrains remote workspace, or
just a terminal emulator with `ssh` open in it, **you do not need anything on
this page.** Install YazSes and dictate — it already works.

The reason is where the typing happens. YazSes does not type *into an
application*; it synthesises keystrokes at the **operating-system level**
(`ydotool` on Wayland, `xdotool` on X11) into whichever window currently has
focus. In a Remote-SSH session the editor window and its integrated terminal are
running **locally** on your laptop — only the backend is remote. So from the
injection layer's point of view there is nothing remote about it, and the text
lands exactly as it does in a local editor.

This is the practical difference between OS-level dictation and the
**in-application** dictation built into editors and AI coding tools. In-app voice
input is bound to that application's own input handling, and commonly does not
reach places the application does not own — Remote-SSH editor panes, integrated
terminals, SSH sessions, containers, VMs, or a second app you alt-tab to.
Keystrokes injected below the application have no such boundary: if a window can
receive a keypress, it can receive dictation.

Concretely, YazSes works in all of these with no extra configuration:

| Where you are typing | Works |
|---|---|
| VS Code / Cursor **Remote-SSH** editor pane | ✅ |
| VS Code / Cursor **integrated terminal** (remote shell) | ✅ |
| A terminal emulator with `ssh` / `tmux` / `mosh` open | ✅ |
| A shell inside a Docker container or VM | ✅ |
| Any other focused window — browser, chat, notes | ✅ |

### Dictating to a CLI tool running on the remote host

The clearest case is a command-line program — an AI coding agent, a REPL, an
editor like `vim` — that you started **on the remote server** through SSH.

A program running on the remote host **cannot reach your microphone.** Your
microphone is a device on your laptop; the remote process has no audio device, no
`/dev/snd`, and SSH does not forward audio. So a remote CLI tool structurally
cannot offer working voice input, no matter how good its dictation feature is
locally. This is a property of the connection, not a defect in the tool.

YazSes sidesteps it because nothing about the speech path is remote:

```
[ your laptop ]                                  [ remote server ]
 mic → STT → keystrokes ─┐
                         └─▶ local terminal window ──ssh──▶ the CLI tool reads stdin
```

The microphone, the model and the transcription all stay on your laptop. YazSes
types the finished text into your **local terminal window**, and SSH carries
those characters to the remote program exactly as if you had typed them. The
remote tool cannot tell the difference, because there isn't one.

So you can hold the hotkey and dictate a long prompt straight into a CLI agent
running on a build server, a GPU box or a cluster login node — with no
microphone, no GPU and no speech engine on that machine, and no audio ever
leaving your laptop.

**When you need the rest of this page instead:** you are sitting at a *different
physical machine* — a bare SSH console, a headless box, a machine with no
microphone — and you want the text to appear in an application running **on that
remote host's own display**. That is what `yazses remote` below is for.

---

## Forwarding to a remote host's own display

Run YazSes on your **local** machine — where the microphone and the STT engine
live — and have the transcribed text typed into an application on a **remote**
host you reach over SSH. Your voice never leaves your laptop as audio; only the
final text is forwarded over the encrypted SSH tunnel.

```
[ your laptop ]                                   [ remote host ]
 mic → STT → text  ──────SSH tunnel──────▶  yazses-agent → types into the focused app
```

## What runs where

| Machine | What runs | Why |
|---|---|---|
| Local (your laptop) | the YazSes daemon (`yazses start`) | captures audio, runs faster-whisper |
| Remote (SSH host) | `yazses-agent` | receives text and injects it into the focused window |

`yazses-agent` is deliberately lightweight — it has **no** audio or faster-whisper
dependencies, just a text injector. Install YazSes on the remote host the same
way you install it locally, in the same version as on your own machine.

!!! warning "Use 2.53.0 or later on both machines"

    In 2.52.0 and earlier the tunnel was forwarded the wrong way, so a session did
    not deliver text, and the ports at both ends were not authenticated. After
    upgrading both machines, stop any `yazses-agent` still running on the remote
    host (`pkill -f yazses-agent`): an old one accepts keystrokes without a token
    and holds the port the new one needs.

## 1. Start the daemon locally

```bash
yazses start
```

The `remote` command talks to a running daemon, so it must be up first.

## 2. Forward voice typing to the remote host

```bash
yazses remote dev.example.com                 # forward over SSH (default port 22)
yazses remote dev.example.com -p 2222         # non-default SSH port
yazses remote dev.example.com -i ~/.ssh/id_ed25519   # explicit private key
```

Under the hood this opens an SSH tunnel with a local port forward and launches the
agent on the remote host, roughly:

```text
ssh -L 127.0.0.1:9875:127.0.0.1:9875 dev.example.com yazses-agent --listen 9875 --token-stdin
```

`yazses remote` also makes a random token for each session and passes it to the agent
on its standard input; the agent rejects every request without it. The line above
shows what runs. It is not something to type.

Once connected, hold your hotkey and speak as usual — the text lands in whatever
window is focused **on the remote host**. Make sure the remote application you
want to type into has keyboard focus. `yazses status` shows
`remote:   ON — dictation is being sent to the host you connected to` while the
session is up.

If the tunnel drops, nothing more is sent, and what you dictate is not typed on
either machine. Run `yazses remote --stop`, then connect again.

!!! warning "Password fields on the remote screen are not detected"

    YazSes only looks at the focus on your own machine. With
    [`[fieldaware]`](../v2-features.md) on, it does not know that a password field is
    focused on the remote host, so check where the cursor is before you dictate.

## 3. Disconnect

```bash
yazses remote --stop
```

`--stop` needs no host: the daemon knows which session it holds.

## Do not start the agent yourself

`yazses remote` starts `yazses-agent` over SSH and the agent stops when that session
ends. An agent you start by hand has no session token, so every account on that host
could type into your session through it, and while it holds the port
`yazses remote` cannot connect.

## Defaults and config

Only one key in the `[remote]` section of `config.toml` changes what
`yazses remote` does:

```toml
[remote]
agent_port = 9875        # loopback port used at both ends of the tunnel
ssh_port = 22            # accepted, but see below
key_file = ""            # accepted, but see below
```

`ssh_port` and `key_file` are accepted, but `yazses remote` always passes its own port
(22 when you omit `-p`) and key file (none when you omit `-i`), so the config values never
apply. The `ssh` command line gets `-p` only when the port is not 22 and `-i` only when a key
file is given. Pass the port and key on the command line.

!!! warning "`default_host` is accepted but not implemented"

    The section also takes a `default_host`, and **nothing reads it**.
    `yazses remote` without a host (and without `--stop`) exits with *"Error: a host
    is required"* before any configuration is consulted, so there is no code path on
    which a default could apply. Setting it has no effect; naming the host on the
    command line is the only way.

    It is left in place rather than removed because the loader accepts it and removing
    a key people may already have set is a separate decision. It is listed in
    `KNOWN_UNREAD` in `scripts/config_status.py`, which
    `tests/test_config_keys_are_read.py` enforces: the test fails if the set of unread
    keys grows.

## Requirements

- `ssh` must be installed and on your `PATH` locally.
- Key-based SSH auth to the remote host (so the tunnel opens without a password
  prompt).
- YazSes (for `yazses-agent`) installed on the remote host, in the same version, on
  the `PATH` of a non-interactive SSH command, with a working text
  injector for its display server (the same injection prerequisites as a normal
  local install).

## See also

- [Configuration reference — `[remote]`](../configuration.md)
- [CLI reference — `remote`](../cli-reference.md)
