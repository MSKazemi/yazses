---
title: Privacy Statement
description: What YazSes does and does not do with your voice, camera, text, and data. Offline by design — nothing you say leaves your machine unless you turn on one of two opt-in features, and every network connection is listed with its trigger.
---

# YazSes Privacy Statement

**Last updated: 2026-12-25**

YazSes is designed from the ground up to keep your voice and text on your device.
**By default, no audio, transcripts, editor context, or usage data ever leave your
machine.** There is no cloud dependency, no telemetry, and no account. Everything
below describes local behaviour. Only two features can send anything you said, both off
until you turn them on: `yazses remote <host>` (the final typed text, to a host you name)
and dictation cleanup through Ollama (held to this machine unless you explicitly allow
otherwise). The other connections YazSes can make, such as model downloads, packages for
features you enable, updates you ask for and the optional bug-report form, are listed in
[What leaves your device](#what-leaves-your-device). Separately, if you connect an AI agent
to `yazses mcp-server`, that program receives the text it asks for; see
[Agents connected over MCP](#agents-connected-over-mcp). And if you turn on "send to", the
text you send is handed to an AI client installed on this machine; see
["Send to" an AI client](#send-to-an-ai-client-off-by-default).

## Audio

For ordinary dictation, audio is captured from your microphone **only while you hold the
hold-to-talk key** (or latch it in toggle mode, squeeze a connected EMG device, or, with the
opt-in Face-Gesture Switch, hold the facial gesture you chose), and for the length of a meeting
you started yourself (see [Meeting Mode](#meeting-mode-opt-in-off-by-default)). With the opt-in
Hands-Free Auto-Stop, one tap starts a recording that stops itself when you fall silent.

Some other things open the microphone without that key, and each is something you turned on or
ran yourself:

- Holding the separate command key, if you set `[hotkey] command_key`, records a command.
- Vocal Morse (while it listens for its entry hum or is in Morse mode), the Mouth-Sound Switch
  and the Vocal Joystick (while armed) keep the microphone **open** so that they can hear your
  sounds. `yazses handsfree pause` closes it.
- `ask_human` (see [Agents connected over MCP](#agents-connected-over-mcp)) records your answer
  after speaking a connected agent's question aloud.
- Punch-In records a re-spoken phrase.
- `yazses enroll`, `yazses enroll-voice`, `yazses verify`, `yazses mic-level`,
  `yazses doctor --mic`, the microphone step of `yazses setup` and the *Re-calibrate* button
  record when you use them.

Audio is processed in memory on your device and then discarded. Outside Meeting Mode, audio is
never written to disk, never logged, and never transmitted anywhere — unless you explicitly opt
in to the learning corpus (below) with audio capture enabled.

## Transcription (speech-to-text)

Transcription runs entirely on your device using
[faster-whisper](https://github.com/SYSTRAN/faster-whisper) (CPU, int8; no GPU
required). The model weights are downloaded once into the shared Hugging Face cache —
`~/.cache/huggingface/hub/` on Linux and macOS, `%USERPROFILE%\.cache\huggingface\hub\`
on Windows (or wherever `HF_HOME` / `HF_HUB_CACHE` points) — and run offline thereafter. That cache is shared with any other Hugging Face
tool you have, which is why it survives uninstalling YazSes and has
[its own step](uninstall.md#4-remove-the-speech-models) on the uninstall page. The resulting transcript is held in memory
only long enough to inject the text (and, if commands are enabled, to check whether
you spoke a command). At the default log level it is not written to any file, and it
is never transmitted anywhere.

The diagnostic log (`yazses logs`) records **metadata only** — timing and state,
never your dictated text — at the default `[general] log_level = "INFO"`.

!!! warning "`log_level = "DEBUG"` is the one exception"
    Setting `[general] log_level = "DEBUG"` in `config.toml` also writes each transcript
    into `daemon.log`, which is what makes a hard-to-reproduce dictation bug diagnosable.
    Nothing is uploaded either way — but that file then holds what you dictated, so treat
    it as you would the text itself. `yazses report` knows this and **omits every DEBUG
    line** from the bundle it builds for a bug report, stating how many it dropped. The
    same bundle also reports the daemon's **staged buffer** — text you have dictated but
    not yet committed — by length rather than content, for the same reason. To
    clear it: set the level back to `"INFO"` and delete the file at
    `yazses logs --path`.

## The learning corpus (opt-in, off by default)

YazSes can improve its accuracy for your voice over time, but only if you opt in.
The `[learning]` feature is **disabled by default**; when it is off, nothing is
captured.

When you enable it (`yazses features enable learning`), the daemon records one event
per hold-release into a **machine-bound, encrypted local corpus** at
`~/.local/share/yazses/corpus.db` (with audio clips under `clips/`). The transcript
text and any stored audio are encrypted with **AES-256-GCM** using a key derived from
your machine — there is no passphrase to remember and no cloud backup. Only coarse
metadata is kept in the clear. Capture happens on a background thread and nothing is
ever uploaded.

You stay in control of the corpus:

| Action | How |
|---|---|
| Never capture anything | Leave `[learning]` disabled (the default) |
| Turn capture off again | `yazses features disable learning` |
| Store text but not audio | Set `capture_audio = false` under `[learning]` |
| Auto-expire old events | `retention_days` / `max_corpus_mb` under `[learning]` |
| Scrub patterns from stored text | `redact_patterns` under `[learning]` |
| Inspect what is stored | `yazses corpus status` |
| Erase the corpus | `yazses corpus destroy --i-mean-it` deletes `corpus.db`, `clips/` and the plain-text examples `yazses tune` kept, and leaves `corpus.key`; to remove the key as well, delete `corpus.key` yourself (it also protects `voiceprint.enc` and `participants/`, so those become unreadable) |

`redact_patterns` are regular expressions removed from every transcript column before it is
encrypted — but a redaction cannot reach into a waveform. With `capture_audio` on (the
default), the clip still holds you *saying* the thing the pattern removes. If that matters,
set `capture_audio = false`; `yazses doctor` warns when patterns are set and the audio is
being kept anyway. An invalid pattern stops capture entirely rather than being skipped, so
a redaction you asked for is never silently dropped.

`retention_days` and `max_corpus_mb` are applied in sweeps — when the daemon starts, and
then every 200 captures — rather than on every write. So an event older than
`retention_days` can still be on disk until the next sweep, and `yazses corpus status` can
report a size above `max_corpus_mb`. Both are limits the corpus is pulled back to, not
ceilings it is prevented from crossing. The sweeps run only while `[learning]` is enabled:
turning capture off leaves the existing corpus as it is, however old, until you delete it.
If you need something gone *now*, use
`yazses corpus forget -m N` or `yazses corpus destroy --i-mean-it`, which act immediately.

In the snap, each revision has its own data folder (`~/snap/yazses/<revision>/`), and an
update copies the data into the new one while earlier folders are kept for a rollback.
`forget`, retention and `destroy` act on the current folder only.

A sweep will not empty the corpus to satisfy the size limit: it trims the oldest events
as far as reclaiming disk actually helps and then stops, leaving the rest in place.

Deleting an event — by `forget`, by retention, or by the size sweep — zeroes its stored
bytes rather than only unlinking the row, so the transcript is not left readable in a
freed page of `corpus.db`. That matters because the key is deliberately *not* kept
elsewhere: `corpus.key` is machine-bound and sits beside the database, so anything left
in the file is readable by anyone who has the machine. `forget` additionally compacts
the database, which clears residue left by earlier versions. Both `forget` and retention
also remove an audio clip in the deleted time range that no event refers to, which an
interrupted save can leave behind.

`forget` also deletes `few_shots.toml`, whole, if it was written in the deleted time range,
and `destroy` always deletes it. A running daemon drops what it had mined from the deleted
events at its next use, without a restart. Words you accepted into `config.toml` with
`yazses tune --apply` (`[stt] initial_prompt`, `[filters.disfluency] filler_words`) are
settings and stay until you edit them out.

What that does not cover is the filesystem underneath: the blocks of an unlinked audio
clip, or of a deleted journal, may survive on the disk until they are overwritten. If
that matters for your threat model, full-disk encryption is the control for it.

Spoken Recall (*"what did I say about X"*) queries this same encrypted corpus. Ambient
Scratch does **not**: a spoken note-to-self is appended to `scratch.jsonl` as plain
JSON, because a note you dictated in order to read it back later is a note, not a
capture. Neither leaves the machine, and both are off by default.

## Meeting Mode (opt-in, off by default)

`yazses meeting` records a whole meeting rather than a hold-to-talk burst, so it captures
**other people's voices as well as your own**. It is disabled by default and does nothing
until you set `[meeting] enabled = true` and start a meeting explicitly.

Everything it produces stays in `meetings/<id>/` under your data directory, in plain text:
the transcript, the live rolling transcript kept for crash recovery, and — if you turned
notes on — the generated minutes. The recording itself is deleted after the post-pass
unless you set `[meeting] retain_audio = true`; it is kept until then so that a crash
during transcription cannot lose the meeting. It is also kept when the transcript fails its
quality check, when part of the audio could not be saved, or when speaker labelling fails,
because a retry needs it; delete the meeting folder to remove it. Nothing is uploaded, and transcription and
minutes both run on-device.

Naming speakers is separate and explicit. Diarization alone labels people *Speaker 1*,
*Speaker 2*; a name appears only if you pass one, or if you have deliberately enrolled that
person with `yazses meeting enroll`. An enrolled participant is stored as an encrypted
voiceprint under `participants/` and never auto-created from a recording. Recording other
people may need their consent where you are — YazSes does not and cannot judge that for you.

## Camera (opt-in, off by default)

Glance-Type, the Face-Gesture Switch, the Head-Pointer, Gesture Chords, and the Hands-Free
preset that combines them read frames from your webcam. Each is off by default. Frames are
processed in memory on your device and are neither saved nor transmitted: the capture code
(`perception/camera.py`, `perception/source.py`) hands each frame to the face-landmark model
and keeps nothing, and none of the camera features writes an image or video file. With
`[camera] cover_detection` on, each measured frame is also reduced to two numbers, its average
brightness and how much it varies, to tell a closed privacy cover; the daemon log records
those two numbers when it decides a camera is covered or releases one to check. What *is* saved,
when you calibrate, is numbers: the screen mapping in `gaze_calibration.json` and your
resting face levels in `facegesture_baseline.json` and `facegesture_levels.json`, in your
data directory. The one network access is the one-time download of the face-landmark model
(`face_landmarker.task`, about 3.7 MB, from Google's MediaPipe model storage) when you first
enable one of these features. Lip-reading and sign-language input are listed as camera
features too, but they are not wired into this build and open no camera.

The gaze calibration also records which camera made it, as a short hash of the camera's name or
Linux by-id name, or as its index. Beside it YazSes keeps `gaze_calibration.previous.json` (the
map a refinement replaced) and, after `yazses camera use --save` found a calibration that names
only an index, `gaze_calibration.camera-unknown`, a one-line mark holding nothing about you or
the camera. Removing the data directory removes all of them.

## What is written to your data directory

Most of what YazSes persists lives in one directory — `~/.local/share/yazses/` on Linux,
`~/Library/Application Support/yazses/` on macOS, `%LOCALAPPDATA%\yazses\` on Windows — and
nothing in it is uploaded anywhere.

**Most, not all**, and the difference matters if you are deleting things: YazSes follows
the platform's directory conventions, so on Linux and macOS it writes under **four** roots,
not one. The other three are listed [below](#the-other-directories); the
[uninstall page](uninstall.md#3-remove-your-data) removes all of them.

| Path | Holds | Encrypted |
|---|---|---|
| `corpus.db` | the learning corpus: metadata in the clear, every transcript column encrypted | transcripts yes |
| `clips/` | source audio for corpus events, when `capture_audio` is on | yes |
| `corpus.key` | the machine-bound key for all four of the encrypted rows (the corpus, its clips, `voiceprint.enc` and `participants/`), mode `0600` | n/a — it *is* the key |
| `corpus.forgotten` | a random token written by `forget` and `destroy`, so a running daemon drops what it mined | n/a — no content of yours |
| `scratch.jsonl` | spoken notes-to-self (Ambient Scratch, off by default) | **no — plain JSON** |
| `few_shots.toml` | utterances you approved in `yazses tune` as command-router examples | **no — plain text** |
| `meetings/` | meeting transcripts, live transcripts, minutes, and retained recordings | **no — plain text** |
| `participants/` | voiceprints of people you enrolled by name for meetings | yes |
| `voiceprint.enc` | your own enrolled voiceprint | yes |
| `diarization/`, `tts/` | downloaded model files — no content of yours | n/a |
| `corpus.lock`, `daemon.lock`, `tray.lock`, `overlay.lock`, `overlay.takeover`, `tray-stderr.log` | single-instance locks, the token a newer overlay uses to replace an older one, and the tray's stderr | n/a |
| `gaze_calibration*`, `facegesture_*.json`, `biosignal_calibration.json`, `biosignal_ledger.json` | calibration numbers from your eyes, face or muscle sensor, and activation counts, for the features you used | not encrypted; nothing you said |
| `portal_remote_desktop_token*` | Linux Wayland: the desktop's permission token that lets YazSes type without asking again | not encrypted; nothing you said |
| `packs/` | add-on packs you installed (program code) | n/a |
| `daemon.pid`, `autostart-off`, `stop-requested`, `first-run-setup`, `shown-project-pointer`, `shown_notices.json`, `daemon_replacements.json` | small state markers: process id, your autostart and stop choices, which notices were already shown | n/a |
| `yazses-report.json` | the last `yazses report` bundle you generated, already redacted | n/a |
| `launch-agent-disabled.plist` | macOS only: a copy of the login item that `yazses autostart disable` removed (the start command and log paths, which can include your account name); the next `yazses autostart enable` deletes it | n/a — no dictated content |

The three marked **no** are the ones worth knowing about, and each is deliberate: a note you
dictated in order to read it back, examples you explicitly approved, and a meeting
transcript whose whole purpose is to be opened and edited. They are ordinary files with
your user's permissions. On Linux and macOS YazSes creates every file in the table above
that holds something of yours (`corpus.db`, the files in `clips/`, `scratch.jsonl`,
`few_shots.toml`, the files in `meetings/<id>/`, `participants/` and `voiceprint.enc`)
readable by your account only (mode `0600` for the files, `0700` for the folders, the data
directory included), and tightens an older, looser one the next time it writes to it; on
Windows access follows the permissions the folder inherits. If you want them at rest under a key,
that is what full-disk encryption is for.

## The other directories

| What | Linux | macOS | Holds |
|---|---|---|---|
| Settings | `~/.config/yazses/` | `~/Library/Application Support/yazses/` | `config.toml`, `vocabulary.txt`; and, if you use those commands, `cliphistory.json`, `outline.json` and `srscap.json` (plain text, owner-only on Linux and macOS) |
| Model cache | `~/.cache/yazses/` | `~/Library/Caches/yazses/` | downloaded model files — the gaze landmarker, and any GGUF the optional intent router uses (up to 2.2 GB) |
| Diagnostic log | `~/.local/state/yazses/log/` | `~/Library/Logs/yazses/` | `daemon.log` and its rotations |

On Windows all four are nested inside `%LOCALAPPDATA%\yazses\`, so there is only one
folder to think about.

Two of these are worth a second look. The **model cache** holds no content of yours, but
it is the largest thing YazSes leaves behind and it is not where people look. The
**diagnostic log** holds metadata only at the default log level — but `log_level =
"DEBUG"` puts every transcript in it, as the warning above says, and it does not live in
the data directory that the rest of this page is about.

YazSes reads `vscode-context.json` from the model-cache directory if it is there, to
pick up your editor cursor position. Nothing in YazSes writes it, and the companion VS
Code extension that was designed to write it has never been published — so in practice
the file is absent. Removing the cache directory removes it.

## The clipboard

YazSes uses the clipboard when `[injection] backend = "clipboard"` is set, and as a
fallback when it cannot type. On Linux, a spoken rewrite also copies the text it is about
to replace there. On Windows these copies are marked to stay out of clipboard
history and cloud sync. On macOS a copy made because typing failed stays on this Mac and is
marked as concealed, which a clipboard manager may ignore. On Wayland they are marked as
sensitive with wl-clipboard 2.3.0 or later, which KDE's clipboard history honours. X11 and
older `wl-copy` cannot mark a copy, so a clipboard manager may keep it.

## The encryption key is not replaced

If `corpus.key` goes missing while encrypted data still exists, YazSes does not make a new
one. It says what is still there and what to do. Dictation keeps working, and
`yazses corpus status` and `forget` still run. Restore the key from your backup to read the
old data again.

## Configuration file

YazSes reads a TOML configuration file at startup:

| Platform | Path |
|---|---|
| Linux | `~/.config/yazses/config.toml` |
| macOS | `~/Library/Application Support/yazses/config.toml` |
| Windows | `%LOCALAPPDATA%\yazses\config.toml` |

It holds your preferences (hotkey, microphone device, model selection, optional EMG
port, feature toggles, and so on). It is read locally and never transmitted anywhere.

## IPC (inter-process communication)

The daemon communicates with the CLI and tray through a **local, host-only** channel:
a Unix domain socket on Linux/macOS, a named pipe on Windows. YazSes does not open a
network port or listen on any external interface for this. The socket is readable only
by your account; the Windows pipe admits your account and the machine's administrators,
and refuses connections from other computers.

## Editor context (optional)

**Correction (2026-08-17):** this section previously described the daemon reading
your active file path, language and cursor line into every transcription prompt,
controlled by `lsp_enabled`. **That never happened.** The daemon does not construct
the editor bridge, and `lsp_enabled` is read by nothing — so no editor context has
ever reached the transcription prompt. The statement overstated what YazSes
collects, and the mitigation it offered protected against nothing.

What is true: the editor bridge is contacted **only when you run a command that
needs it** — `yazses jump` — which asks your editor for symbols and cursor position
to move the caret, on demand, for that one invocation. Nothing is stored, and
nothing leaves your device.

## On-device language models (optional)

Two optional features use a **local** language model. There is **no cloud LLM and no
OpenAI/Azure/Anthropic backend** in either:

- **SLM intent router** (`[commands] slm_model_path`) — a small local model, loaded from
  a model file on your disk via `llama-cpp-python`, that resolves a spoken command when
  the fast regex grammar is unsure. In-process only; it opens no socket.
- **Offline dictation cleanup** (`[filters.disfluency] llm_enabled`) — lightly reformats
  dictation. **Off by default.** It has two backends: a local GGUF file via
  `llama-cpp-python` (`llm_model`), or — if no model file is set — an **HTTP POST to
  Ollama** at `llm_endpoint`, which defaults to `http://localhost:11434`.

If you do not configure a model path, neither feature is active and no model runs.

### The one call that carries text, and what stops it leaving

Dictation cleanup's Ollama backend is one of only two paths in YazSes that send
*transcribed text* over a socket. The other is remote mode, below, which goes only to a host
you name. That is worth stating plainly rather than rounding down to "nothing
leaves your machine", because it is an HTTP request and `llm_endpoint` is a string you can
edit.

**YazSes refuses to send it anywhere but this machine.** A loopback request bypasses any
HTTP proxy, and redirects are not followed. Before any request is made, the
endpoint is checked to be a loopback address — `localhost`, anything in `127.0.0.0/8`, or
`::1`. Point it at a LAN box, a VPS, or a hosted API and **cleanup switches itself off and
logs why**, rather than quietly posting your dictation to it.

A hostname that merely *resolves* to `127.0.0.1` is not accepted either. DNS is not a
security boundary: the answer is controlled by whoever owns the zone and can change between
the check and the connection, so a guard that trusted resolution would depend on the network
it exists to avoid.

If sending dictated text off this machine is genuinely what you want, it takes a second,
separate, deliberate setting:

```toml
[filters.disfluency]
llm_endpoint = "http://ollama.my-lan-box:11434"
llm_allow_remote_endpoint = true    # off by default; `yazses doctor` warns while it is set
```

Two edits, not one, and never the default. Audio is never involved in any case — only the
already-transcribed text, and only when you have turned cleanup on.

## Agents connected over MCP

`yazses mcp-server` does nothing until an MCP client on your machine (an AI assistant or
editor that you configured) starts it. It talks to that client over pipes and listens on no network
port. Like `yazses transcribe`, it downloads a speech model that is not on your machine yet. It does hand text to the client: the transcript of a file the client asks it to
`transcribe`, and, only if you set `[mcp] ask_human = true`, your spoken answer to a question
it asked. **What the client does with that text is outside YazSes.** A client backed by a
cloud model will normally send it to that provider. Connect only a client whose handling of it
you accept.

## Remote mode (`yazses remote <host>`)

Remote mode lets you dictate into an application on another machine you control.
**Your speech is still captured and transcribed locally** — only the **final typed
text** is forwarded over an SSH tunnel to the remote host, where `yazses-agent`
injects it. Your audio never leaves your machine. The target host is always specified
by you on the command line; YazSes never connects anywhere automatically. Ensure you
trust and control the remote host before using this feature.

## "Send to" an AI client (off by default)

With `[sendto] enabled`, saying "send to Claude" (or Claude Code, or Codex), or running
`yazses send-to`, puts the dictated text into a `claude://` or `codex://` link and hands it
to that client on this machine. YazSes opens no network connection and never presses Enter:
the client shows the text pre-filled, and what that program does with it is covered by its
own policy. On Linux without a desktop portal, the link, and so the text, is an argument of
`xdg-open` while it runs, which other local users can read unless `/proc` is mounted with
`hidepid=`. The client the hand-off starts may also receive it as an argument.

## What leaves your device

| Data | Default (local-only) | Remote mode (`yazses remote`) |
|---|---|---|
| Audio | Stays on device | Stays on device (never forwarded) |
| Transcript / typed text | Stays on device | Final text forwarded over SSH to your host |
| Editor context | Stays on device | Not forwarded |
| Learning corpus | Stays on device | Not forwarded |
| Telemetry / usage stats | Never collected | Never collected |

In the default configuration, **nothing leaves your device**.

Two features can change that, and both are off until you turn them on and neither ever
moves audio: `yazses remote <host>` forwards the **final text** to a host you name, and
dictation cleanup can POST **transcribed text** to an Ollama endpoint — which YazSes holds
to loopback unless you also set `llm_allow_remote_endpoint = true`. YazSes opens no third
network path of its own, and the table above is what the test suite and the `--network none` check
below verify. A program you connect yourself is separate: see
[Agents connected over MCP](#agents-connected-over-mcp).

### Do not take our word for it — check

A privacy policy is a promise. This one is testable, and you should test it rather than
trust it. The strongest check takes one flag: transcribe with networking switched off
entirely and confirm it still works.

No Docker, or you would rather test the app you actually installed? The
[offline-inference challenge](launch/offline-challenge.md) walks through the same
demonstration on a normal desktop in about ten minutes, and there is a report template
if you want to publish what you saw. It is careful about one distinction that is easy to
blur and would make the result meaningless: **installing and downloading a model needs
the network; transcribing does not.**

```sh
# Once the model is cached, this container has no network at all.
docker run --rm --network none \
    -v yazses-models:/home/yazses/.cache \
    -v "$PWD/data/librispeech-sample:/data:ro" -v /tmp:/out \
    yazses transcribe jfk.wav -o /out/jfk-heard.txt
```

That transcribes correctly with no route to the internet, which is only possible if the
speech recognition is genuinely running on your own machine.
[Full instructions](try-without-installing.md).

On a normal install you can watch the same thing directly:

```sh
# Show every connection the daemon has open. After the model download, expect none.
ss -tunp 2>/dev/null | grep -i yazses || echo "no network connections"
```

Or cut it off at the source and keep dictating:

```sh
sudo ip link set <your-interface> down    # or just pull the Wi-Fi
```

The one time YazSes needs the network in its **default** configuration is the **first**
run, to download the speech model from Hugging Face. After that, dictation never needs it
again.

That default is most of the product but it is not all of it, and the distinction is worth
stating exactly rather than rounding off. **Every optional feature that runs a model of its
own needs that model downloaded once** — a different speech engine, speaker
diarization, read-back, gaze targeting, offline LLM cleanup. Each of those features is off
until you turn it on; the download happens on first use or when you run the command for it
([which is which](models.md#when-each-model-is-downloaded)); each fetch is a one-time download of weights; and **none of them
sends anything** — not audio, not a transcript, not an identifier.

One deserves naming on its own. The optional `pyannote` diarization backend uses a *gated*
model, so that download carries your Hugging Face token — the host requires it to check you
accepted the licence. It is still a download and it still carries nothing you said, but it
is the only fetch in the product that tells anyone **who** is asking, which is not the same
disclosure as an anonymous one.

Apart from model downloads, YazSes reaches the network only when you ask it to:
`yazses update` (or *Check for updates* in the tray or the Settings window);
`yazses features enable` / `features install` / `features repair` or a dormant feature's **Install now**, which
installs that feature's Python packages from PyPI (and, for the PyTorch-based features on
Linux, from download.pytorch.org); `yazses setup`, which runs your package manager; and a
dictated git command that you run with `--run`, which reaches your own git remote. None of
these sends anything you said. In addition, if you set `[general] update_check = true` (off
by default), it fetches a version string in the background and nothing else. On Windows, when you confirm
an update, YazSes also downloads the installer and the release's `SHA256SUMS.txt` from
the GitHub release. That download happens only after you say yes, never in the
background, and it sends nothing about you
([ADR-027](https://github.com/MSKazemi/yazses/blob/main/design/adr/adr-027-one-click-windows-update.md)).
In the Windows installer build, turning on a feature that needs extra libraries (Parakeet,
for example) downloads that feature's **add-on** and the same `SHA256SUMS.txt` from the
release of the version you are running, after showing you its size and asking. That is
the only time it happens: never in the background, never after an update without your
click. The request says which add-on and version you downloaded, as a download from the
releases page would, and nothing about you or anything you said
([ADR-028](https://github.com/MSKazemi/yazses/blob/main/design/adr/adr-028-feature-addon-packs.md)).

All of it is enumerated — module, destination, direction and trigger — in the project's
[egress inventory](https://github.com/MSKazemi/yazses/blob/main/design/adr/adr-019-egress-inventory-and-escalation.md), and a test fails the build when any module gains a
connection that is not on that list.

## Telemetry, analytics, and updates

YazSes collects **no telemetry, no usage analytics, and no crash reports**, and makes no
automatic outbound connections in its default configuration. Update checks are a manual,
explicit action (`yazses update`); YazSes does not phone home on its own. The one thing
that can become automatic is the release watcher, `[general] update_check`, which is off by
default and which — when you switch it on — reads a version string and announces a new
release once. It carries nothing about you or your machine, and a firewall makes it a
silent no-op rather than a delay.

**"Prepare a bug report" is not automatic, but it does send something**, and it is worth
being exact about what. When YazSes cannot identify a failure, its notification offers a
button. Nothing happens unless you click it. When you do, YazSes builds a short summary
from the same redacted data `yazses report` collects (see below) and **opens your
browser** at GitHub's issue form with that summary already filled in. The summary is
part of the form's web address, so **it reaches github.com as soon as the page opens**,
before you press submit. Closing the tab means no issue is filed, but it does not
un-send the summary. YazSes opens no connection itself; your browser makes the request.
The project's [egress inventory](https://github.com/MSKazemi/yazses/blob/main/design/adr/adr-019-egress-inventory-and-escalation.md)
lists it under "handoff" (YazSes picks the address and the browser sends it), and a
test enforces that inventory on every build.

## Bug reports (`yazses report`)

**Running `yazses report` sends nothing. No file leaves your machine.** The command opens
no network connection and does not start a browser. It writes one file, prints where it
put it, and prints the address of the issue tracker as plain text. You decide whether to
attach the file to an issue, and you do the attaching yourself.

What it reads, and what each source contributes to the file:

| Source | How it is read | What goes into the report |
|---|---|---|
| `config.toml` | opened and parsed | your settings, except that paths, addresses and identifiers are replaced by `<redacted>`, your own text (such as `initial_prompt`) is reduced to a length, and lists and tables are reduced to a count. Any problems the config check found are listed too, under the same rules |
| `daemon.log` | the last 200 lines (change this with `--log-lines`) | metadata lines. **Every DEBUG record is dropped whole** and only counted, because DEBUG records can hold dictated text |
| the running daemon | one `status` request over the local IPC channel described above. Notifications waiting for the tray are left where they are | state, versions and counters. Text you have dictated but not yet committed (the staged buffer) appears only as a length, and lists appear only as a count |
| `corpus.db` and `clips/` | **file sizes only**. Neither is opened or decrypted | whether the corpus exists, and its size in MiB |
| your system | Python's `platform` module, plus `XDG_SESSION_TYPE` and `XDG_CURRENT_DESKTOP` | OS, kernel release, Python version, session type, desktop and YazSes version |

In the config values, daemon fields, log lines and config problems that are kept, your
home directory becomes `~` and your account name becomes `<redacted>`. Very short or
generic account names, such as `root` or `ubuntu`, are left alone because they do not
identify anyone.

What it writes: exactly one file, `yazses-report.json` in your data directory, or the
path you pass with `-o`. With `--print` it writes no file at all and prints the same JSON
to your terminal.

The "Prepare a bug report" button described above sends less than this file. Its
summary contains the diagnosis YazSes showed you, the environment lines (versions,
platform, session, daemon state and model), the config problems, and up to the last 40
lines of the filtered log tail (fewer when they would not fit in the form's address). It
does not include the config section or the rest of the daemon block.

## Third-party dependencies

YazSes builds on open-source libraries — faster-whisper, sounddevice, and (optionally)
llama-cpp-python, among others — all of which run on your device. You can audit them
through the project's dependency manifest (`pyproject.toml`).

**A machine-readable inventory ships with the project**, for anyone whose organisation
requires one before software may be installed:

- [`sbom.cdx.json`](https://github.com/MSKazemi/yazses/blob/main/sbom.cdx.json) — a
  **CycloneDX 1.5** SBOM listing every resolved dependency with its version, package URL
  and, where the lock file records one, the SHA-256 of its source distribution.

Every component carries a CycloneDX `scope`, so the inventory distinguishes what you
receive from what only the maintainer builds with:

| `scope` | Count | What it means for you |
|---|---|---|
| `required` | 58 | Installed by `pip install yazses`, across every supported platform |
| `optional` | 154 | Installed only if you enable the matching feature (`yazses features enable …`) |
| `excluded` | 56 | Test, type-check, benchmark and docs tooling. Never installed by a user |

That distinction matters if you feed the SBOM to a vulnerability scanner: without it,
every advisory against a test or documentation package would be reported against your
installation, and there would be no way to tell which findings apply to you.

It is generated from `uv.lock` rather than from whatever happens to be installed on a
build machine, so it describes what *you* will actually resolve to, and a test fails if
it drifts out of step with the lock file. Regenerate it yourself with
`python scripts/gen-sbom.py`.

## Your rights and controls

| Action | How |
|---|---|
| Disable the learning corpus | Leave `[learning]` off (default), or `yazses features disable learning` |
| Erase the learning corpus | `yazses corpus destroy --i-mean-it` (deletes `corpus.db`, `clips/` and `few_shots.toml` only; everything else YazSes stores is listed under [What is written to your data directory](#what-is-written-to-your-data-directory)) |
| Disable editor context | Nothing to disable — the daemon never reads your editor; only `yazses jump` contacts it, when you run it |
| Disable the offline cleanup LLM | Set `llm_enabled = false` under `[filters.disfluency]` (the default) |
| Inspect stored data | `yazses corpus status` |

Because all data is stored locally and no account is required, there is no
server-side data to request deletion of. You have full control over every file
YazSes writes.

## Contact

YazSes is an open-source project. If you find a privacy concern or a discrepancy
between this statement and the software's actual behaviour, please open an issue on
the project's GitHub repository so it can be investigated and corrected.
