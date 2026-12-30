---
title: Jump to a symbol by voice
# No double quotes here: they are emitted unescaped into the meta description's
# content attribute, which truncates it at the first one (verified in site/).
description: Run yazses jump with a target such as go to line 240 or jump to function tokenize, and Neovim moves there, resolved offline through your editor LSP symbols.
---

# Jump to a symbol by voice

`yazses jump "<target>"` moves the Neovim cursor to a line, symbol or function. The target is written the way you would say it; YazSes resolves it through your editor's own LSP backend over the editor bridge, then moves the cursor, offline.

!!! note "A command you run, not yet a spoken one"

    The daemon does not call this feature from speech: you (or a script) run `yazses jump`. The separate spoken command *"go to line 42"* is part of the ordinary [voice commands](../use-cases/voice-commands.md): it sends your editor's go-to-line keystroke and does not use this bridge.

## Setup

Your editor has to be reachable from YazSes.

- **Neovim** — `yazses jump` finds it through the `$NVIM` environment variable only. Neovim sets it automatically inside its own terminal. From any other shell, start Neovim with `nvim --listen /tmp/nvim.sock` and run `NVIM=/tmp/nvim.sock yazses jump "go to line 42"`. YazSes talks to it through `pynvim`, which is in the `lsp` extra (`pipx install 'yazses[lsp]'`, or `pipx inject yazses pynvim` on an existing install).
- **VS Code** — not supported for jumping: its bridge supplies dictation context only and has no cursor motion, and no YazSes VS Code extension is published.

If Neovim is not reachable, `yazses jump` says so and exits rather than moving a cursor somewhere else.

## Usage

You can use the CLI command to jump:

```bash
# Jump to line 42
yazses jump "go to line 42"

# Jump to a function or symbol
yazses jump "jump to function tokenize"
```

The spoken jump target is parsed, the symbol list is fetched from the editor's LSP backend, fuzzy-matched, and the cursor is moved automatically.
