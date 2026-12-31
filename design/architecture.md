# YazSes Architecture

## v1.0 Rust-core Architecture (archived — git history, `61025cca^`)

> This Rust architecture is **not on `main`** anymore. The crates were removed in commit
> `61025cca` and paused in early stages; the last commit that has them is `61025cca^`.
> `main` is the Python app (Part 1; see `docs/cli-reference.md` and the README). Kept here
> for reference.

### Workspace crates

| Crate | Role |
|---|---|
| `yazses-ipc` | JSON-RPC 2.0 over Unix socket / named pipe; `handler!` macro; `SyncIpcClient` |
| `yazses-core` | Daemon orchestrator, state machine (9 states), config paths, doctor, enroll |
| `yazses-cli` | `yazses` binary — all v0.4 subcommands via `clap` |
| `yazses-inputs` | `InputBackend` Protocol; `HoldDetector`; evdev `KeyboardHoldBackend`; `EmgYespBackend` |
| `yazses-audio` | `AudioCapture` (cpal); `VadGate` (RMS; or `SileroVad` with `--features silero`); `PaddingBuffer` ring buffer |
| `yazses-stt` | `STTBackend` Protocol; `STTRouter` (4 s threshold); `MoonshineV2Backend` (PyO3 0.28, ~9 ms P50); `WhisperBackend` (whisper-rs 0.16; state reused) |
| `yazses-llm` | `LLMBackend` Protocol; `LlamaCppBackend`; `OllamaBackend`; `OpenAICompatibleBackend` (feature-gated); `Tier` enum (`Fast`/`Deep`); 20-tool registry; GBNF compiler; `CleanupEngine` (offline dictation reformatting, mode-based, reuses the loaded backend — ADR-013) |
| `yazses-editors` | `EditorBridge` Protocol; 5-tier `WindowDetector`; `NeovimBridge` (nvim-rs); `VSCodeBridge` (TCP port 57843); `EditorContext.to_llm_block()` |
| `yazses-memory` | `PersonalMemory` (SQLite BLOB KNN); PBKDF2 key + passphrase lockout (5 attempts → 15 min); SQLCipher; `OnnxEmbedder` (BGE-small-en 384-dim, ONNX mean-pool + L2-norm) |
| `yazses-atspi` | Linux AT-SPI / speech-dispatcher screen-reader announcer |
| `yazses-nvda` | Windows NVDA controller DLL + SAPI fallback |

### v1.0 Pipeline

```
Hold-key / EMG squeeze (yazses-inputs / InputBackend)
  → HoldStart event → DaemonState: Idle → Recording
  → AudioCapture (cpal) + VadGate (RMS; or SileroVad with --features silero)
  → PaddingBuffer prepends pre-speech ring buffer
  → HoldEnd event → DaemonState: Recording → Transcribing
  → EditorBridge.get_context() [async, parallel with audio]
      └─ 5-tier WindowDetector (Hyprland → Sway → WLR-toplevel → X11 EWMH → Null)
      └─ NeovimBridge (nvim-rs, $NVIM socket) / VSCodeBridge (TCP push, port 57843)
      └─ EditorContext.to_initial_prompt(224 BPE tokens) → ASR initial_prompt
      └─ EditorContext.to_llm_block() → LLM <editor_context> block
  → STTRouter (duration ≤ 4 s → streaming / > 4 s → long-form)
      ├─ MoonshineV2Backend  (PyO3 0.28, moonshine-voice, ~9 ms P50)
      └─ WhisperBackend      (whisper-rs 0.16, whisper.cpp; state reused across calls)
  → TranscriptReady event (stays in Transcribing)
  → LLMBackend.complete(LLMRequest { system_prompt, messages, grammar, editor_context, tier: Tier::Fast })
      ├─ LlamaCppBackend             (llama-cpp-2, GGUF, prompt caching on LSP prefix; --features llama-cpp)
      ├─ OllamaBackend               (reqwest, localhost:11434; --features ollama)
      └─ OpenAICompatibleBackend     (opt-in only; --features openai-compatible; never default)
  → LLMOutput: ToolCall | Text
  → CleanupEngine.clean(text, mode)   (dictation/type_text branch only; off by default;
                                       YAZSES_CLEANUP_* env; guards + fallback — ADR-013)
  → ToolCallReady event → DaemonState: Transcribing → Injecting
  → Dispatcher.dispatch(call) — 20 tools, all implemented:
      ├─ type_text / key_sequence        (xdotool/wtype/ydotool; trailing space appended)
      ├─ commit_to_memory / recall / forget_last  (PersonalMemory)
      ├─ open_file                       (xdg-open)
      ├─ git_commit                      (git subprocess, SHA extracted)
      ├─ goto_symbol                     (nvim --server $NVIM --remote-send)
      ├─ app_launch                      (direct spawn → xdg-open fallback)
      ├─ window_focus                    (wmctrl → xdotool fallback)
      ├─ volume_set                      (wpctl → pactl fallback)
      ├─ media_play_pause                (playerctl → xdotool XF86AudioPlay)
      ├─ screenshot_named                (grim → scrot → gnome-screenshot)
      ├─ note_quick                      (async append ~/notes.md with ISO timestamp)
      ├─ time_set_timer                  (tokio::spawn + sleep + notify-send)
      ├─ dismiss_notification            (dunstctl → notify-send fallback)
      ├─ mode_switch                     (logged; daemon mode wiring next release)
      ├─ send_message                    (stub — platform messaging future)
      └─ clarify / cancel_request        (immediate returns)
  → DispatchComplete event → DaemonState: Injecting → Idle
  → LatencyTracker.record(elapsed_ms)   [P50/P95 over last 100 turns; visible in `yazses status`]
```

### State machine

```
Loading ──ModelsLoaded──→ Idle ──HoldStart──→ Recording ──HoldEnd──→ Transcribing
                           ↑                                              │
                     DispatchComplete                            TranscriptReady (loop)
                           │                                    ToolCallReady ──→ Injecting
                        Injecting ◀─────────────────────────────────────┘
                           │
                     DispatchComplete → Idle

Idle → EnrollStart → Enrolling → EnrollComplete → Idle
Idle → RemoteStart → RemoteSetup → RemoteConnected → RemoteActive → RemoteStop → Idle
Any state + ErrorOccurred → Error → ErrorResolved → Idle
```

### IPC methods (v1.0 additions)

| Method | Description |
|---|---|
| `memory_commit` | Store text + source into PersonalMemory |
| `memory_recall` | KNN search over PersonalMemory |
| `memory_forget` | Delete records from the last N minutes |
| `latency_stats` | Return P50/P95 latency over last 100 turns (from `LatencyTracker`) |

### Latency budget (v1.0.0-dev.5)

```
Hold-key down ─ 0 ms
├─ Input event dispatch          5 ms
├─ Editor bridge query (async)   ≤ 100 ms (warm cache)
├─ Audio capture + VAD           continuous, 30 ms/frame
├─ STT: Moonshine v2             9 ms P50   (streaming path, ≤ 4 s utterance)
├─ STT: Whisper-large-v3-turbo   200–500 ms (long-form path, > 4 s)
├─ LLM prompt-eval               50 ms (cached prefix) / 200 ms (cold)
├─ LLM decode ≤ 50 tokens        200 ms at ~25 tok/s
├─ Tool dispatch                 10–100 ms (OS subprocess)
Tool action visible ────────── ~750 ms P50 (streaming path)
```

`LatencyTracker` maintains a 100-sample VecDeque; P50 and P95 are reported by `yazses status`.

### New features in v1.0.0-dev.5

| Feature | Crate | Notes |
|---|---|---|
| `Tier` enum on `LLMRequest` | `yazses-llm` | `Tier::Fast` (default) selects inline GGUF/Ollama; `Tier::Deep` reserved for v2 multi-turn flows |
| `LatencyTracker` | `yazses-core` | 100-sample VecDeque; P50/P95 surfaced via `yazses status` |
| `SileroVad` feature gate | `yazses-audio` | Build with `--features silero` to replace RMS gate with Silero ONNX VAD |
| Passphrase lockout | `yazses-memory` | 5 failed unlock attempts trigger a 15-minute cooldown (`key.rs`) |
| `OnnxEmbedder` | `yazses-memory` | BGE-small-en-v1.5 (384-dim); tokenizers + ONNX runtime; mean-pool + L2-norm |
| `OpenAICompatibleBackend` | `yazses-llm` | Feature-gated (`--features openai-compatible`); never compiled by default; opt-in only; zero-egress guarantee maintained |
| `yazses bugreport` | `yazses-cli` | Collects daemon logs, config (secrets stripped), sysinfo into a tarball |
| `yazses memory destroy --i-mean-it` | `yazses-cli` | Irreversibly wipes the encrypted PersonalMemory database |

### Test coverage

94 Rust unit tests across all workspace crates (up from 85 in dev.4).

---

## Python pipeline (the shipping build)

### System overview

```
┌────────────────────────┐   ┌──────────────────┐
│ Hotkey hook            │──▶│ Audio recorder   │
│ (per-OS API)           │   │ PortAudio/16kHz  │
│ OR activation source   │   │ PreSpeechRingBuf │
└────────────────────────┘   └────────┬─────────┘
                                      │
                    ┌─────────────────▼──────────────────────────┐
                    │ STT pipeline                                 │
                    │  1. vad_calibrated (silence gate)           │
                    │  2. STT engine (faster-whisper, CPU / int8, │
                    │     by default) + initial_prompt:           │
                    │     vocabulary and opt-in context terms     │
                    │  3. clean_text                              │
                    │  4. disfluency filter                       │
                    │  5. grammar.classify()                      │
                    │     Tier 1: regex rules (< 5 ms)            │
                    │     Tier 2: SLMRouter (llama-cpp, optional) │
                    └───────────────────┬────────────────────────┘
                                        │
                       ┌──────────────────────────────────────────┐
                       │ Dispatcher                                 │
                       │  DICTATE  → llm_cleanup (optional)         │ ← ADR-013
                       │           → continuation spacing           │
                       │           → injector.inject(text)          │
                       │  COMMAND  → inject_key_sequence()           │
                       └────────────────┬───────────────────────────┘
                                        │
             ┌──────────────────────────▼─────────────────────────┐
             │ Injector (local or remote)                           │
             │  Local:  xdotool / ydotool / wtype / SendInput      │
             │  Remote: RemoteInjectorProxy → SSH → agent          │
             └─────────────────────────────────────────────────────┘

Daemon owns the state machine and IPC server. The states are
`platform/base.py::TrayState`:

  LOADING → IDLE ↔ RECORDING → TRANSCRIBING → INJECTING → IDLE
  INJECTING → READBACK → IDLE        speaking a dictation back ([tts])
  IDLE ↔ MEETING → TRANSCRIBING      whole-meeting capture, then the post-pass
  REMOTE_SETUP → REMOTE_ACTIVE
  ENROLLING
  ERROR                              start-up failed; held with IPC alive
  PAUSED                             defined; nothing sets it

  Opt-in [stt] idle_unload_s > 0 (ADR-029), model released while idle:
  RECORDING → LOADING (ready=true) → TRANSCRIBING   while the reload finishes
```

**The speech model is resident for the daemon's life by default.** With `[stt] idle_unload_s`
positive, `stt/resident.py::IdleUnloadEngine` wraps the engine and the model may be released
after that many idle seconds; every holder of the engine (`StreamingEngine`, the latency
governor's `EnginePool`, meeting capture) keeps the wrapper, so nothing has to be rebuilt and a
decode reloads it transparently. Every recording the daemon starts for a decode of its own (a hold, the
`ask_human` listener, Punch-In's re-speak) calls `_prefetch_stt_engine`, which restarts the keep-alive or
begins the reload beside the capture. An unload never races a decode: decodes count themselves in, and
the release happens only at zero, from the `stt-idle-unload` tick, while the daemon state is
IDLE or PAUSED under `_lock`.

**The latency governor's second model is released by pool eviction, not by the wrapper.** With
`[residency] latency_keep_alive_s` positive (ADR-029 step 2, off at `0`), `EnginePool.evict_idle()`
drops every non-base engine whose last use is at least that many seconds old (a use is a `get` that returned the engine, or the end of its load; a `get` that found nothing is not a use), and removes it from
both `_engines` and `_pending`, so the next `get` reloads it in the background. The base key is never
evicted. The `latency-pool-evict` tick calls it, runs `gc.collect()` if anything was dropped, and logs
one INFO line on a tick that released something. The `status` reply carries `latency_residency` (the pool's snapshot, `null`
at `0`), which `yazses status` prints as one `memory:` line when an extra model is loaded. Only the governor's extra model
is affected; the dictation engine keeps its `[stt] idle_unload_s` behaviour.

**What residency has and has not shown (ADR-029, *Implementation status*).** Both keys are
off at `0`, so a default install is unchanged. Neither has been measured for the thing the ADR
is about: **how much RSS a release or an eviction actually returns is UNMEASURED**
(CTranslate2 may keep its arena after a model is dropped; no run has checked). The only figures
in the repository are the baseline loaded sizes in `residency.MEASURED_FA058766_MB`, taken on one
Linux x86_64 build. The RSS budget gate (`scripts/check_runtime_budget.py`, ceilings in
`scripts/runtime_budget.json`) checks a measured-results file and measures nothing itself, and no
nightly workflow feeds it yet (no file under `.github/workflows/` references it); only the `stt`
and `latency` rows carry a ceiling, every other unit's is `null`. `ResidencyBudget`
and the out-of-process table (`WORKER_UNITS`) are policy code with no caller outside
`system/residency.py`, and `[residency] max_resident` is not a config key yet.

**DICTATE-path post-process chain (`core/daemon.py::_on_hold_end`).** After
`_clean_dictation` (the optional LLM cleanup), the cleaned transcript flows through a chain of
**opt-in, OFF-by-default** text transforms, each guarded by its own config flag
(`if self._config.<x>.enabled: text = transform(text)`). Order:
self-repair (ADR-058) → inline compute (086) → phonetic corrector (027) → correction
dictionary (079) → voice punctuation → entity ITN (045) → redaction (046) → symbols (055) →
unit convert (056) → temporal (057) → grammar repair (050) → diacritize (122) →
transliteration (116) → semantic line breaks (111) → structured markup (067) → style guard
(109) → SafeGlyph warn (123) → auto-pairing (088) → prosodic auto-punctuation (104) →
prosody (002) → smart paste (036). Verbatim mode (078) then restores the text as it was before
this chain, so every change the chain made (redaction included) is discarded. Adding a new
pure-text feature = one guarded stanza here plus a `test_v2_daemon_wiring.py` case that
enables the flag and asserts the effect. (Many other v2 cores are built + tested but not yet
wired into a runtime path — see an internal planning note.)
structured markup (067) → auto-pairing (088) → prosody (002) → smart-paste (036) → verbatim
restore (078) → SafeGlyph warn (123). Adding a new

**Verbatim turns formatting off, never protection.** Verbatim (the spoken toggle, a `[profiles.app]`
`verbatim` entry, or Focus-Class Auto-Profile) restores the text captured after `clean_dictation`,
discarding every transform in the chain. A formatting step belongs above that restore. A step that
protects the user must act on the restored text: Redaction Ink is re-applied by the restore itself,
SafeGlyph reads the text after it, and the command-safety, check-digit, re-ask, no-text-target and
field-aware guards already run later. Redaction Ink in `mask` mode also covers the other paths that
type dictated words (`daemon.py::_redact_for_typing`: spoken capabilities except stored snippets,
Spoken Edit, Punch-In), and no live streaming partial is typed while it masks, because a secret split
across partials cannot be recognised.

---

## Module map

### `src/yazses/core/`

| File | Role |
|---|---|
| `daemon.py` | Orchestrator — owns state machine, IPC, pipeline wiring, signal handling |
| `inflight.py` | Pure: counts the threads transcribing or typing a dictation, so `daemon.py::_shutdown` can wait for them (bounded) before it closes what they use |
| `takeover.py` | Pure: a starting daemon replaces the one holding the lock only when that one is strictly older |
| `dictation_pause.py` | Pure rules for pausing dictation ([ADR-037](adr/adr-037-dictation-pause.md), **Proposed**): which capture paths a pause refuses, what happens to an open burst, and tickets that void a recording a pause interrupted. **Not wired**: nothing imports it, and `TrayState.PAUSED` is never set |

### Guards between the transcript and the injector

These run in `daemon.py::_on_hold_end`, **in the order listed**, and the order is load-bearing.

| Module | Role |
|---|---|
| `cmdsafety/classify.py` | Risk-classify a dictated shell command; `ConfirmGate` holds a dangerous one pending a spoken confirm (ADR-v2-065) |
| `cmdsafety/spoken.py` | Match the confirm/cancel word — anchored at **both** ends, because "cancel the meeting" is dictated text |
| `checkdigit/guard.py` | Is this utterance a checkable number that failed? Bare numbers only, ≥12 digits, failing every applicable scheme (ADR-021) |
| `checkdigit/validate.py` | Luhn / ISBN-10 / ISBN-13 / Verhoeff + single-edit fix suggestion (pure) |
| `reask/gate.py` | Opt-in `[reask]`: hold a burst with one uncertain confusable word until a spoken pick patches it, releasing it if nobody answers (ADR-v2-077) |
| `staged/buffer.py` | Review buffer — runs **after** the guards above, which would otherwise have their confirm word swallowed as ordinary text |

Each is judged on **how rarely it fires**. A guard that interrupts a house number teaches
the user to dismiss it, and a dismissed guard costs attention while catching nothing —
so each holds only on a specific, checkable signal, never a heuristic.

**Predictive Completion's answer step** (`predict/`, ADR-v2-016, experimental, off by
default) is not a guard but consumes control utterances the same way, so its place is
fixed too. After a dictated burst is typed, `predict/runtime.py` asks a local llama.cpp
model (`predict/generator.py`) for the rest of the sentence on its own worker thread,
and the offer is shown in a notification. The next burst is resolved by the pure
`predict/session.py` **before** the timeline and "scratch that" handlers: a whole-utterance
accept types the suggestion (never the word), a decline types nothing, anything else
withdraws the offer and is dictated. It steps aside while a `cmdsafety` hold or a re-ask
is pending, which own "cancel that" and "never mind". Invariants: nothing is typed
without an accept; a result for an older burst is never offered (an epoch moves on every
hold start); the offer expires after 10 s; and its notification body, the one derived
from dictation, is kept out of the log (`notify(..., log_body=False)`).

`cmdsafety` judges the *command text* and deliberately **not** the focused window: focus
detection needs AT-SPI or X11, so on Wayland without AT-SPI the window class is empty, and
a guard that silently stops protecting on a whole display server is worse than none.

### Feedback surfaces

| Module | Role |
|---|---|
| `tray/menu.py::level_ring` | Live input-level ring with the silence gate **anchored at a fixed point**, so "past the notch" means the same thing on every microphone (pure) |
| `tray/menu.py::fix_entry`, `tray/fix.py` | The one fix at the top of all three tray menus. Invariant: the tray never decides this itself. `fix_entry` (pure) asks `settingsui/overview.py::health`, the window's Overview rule, and only translates `TrayModel.daemon_reach` into the two replies the window gets without a status: `None` (no daemon process, offer Start) and `UNRESPONSIVE` (offer nothing). The poller sets `daemon_reach` only on a reported fault, so a daemon that is starting or restarting is offered nothing. `fix.py` carries the click out: `yazses start --no-autostart` (never on a running daemon, which `start` would restart), `yazses restart`, or the `recalibrate_mic` IPC call |
| `earcon/tones.py` | Non-speech motif grammar + numpy synth (pure) |
| `earcon/play.py` | Playback seam — never blocks the hot path, never raises, drops a concurrent cue rather than queueing a late one |
| `bidi.py` | Display-only bidi isolation (FA-07, #516). `wrap_user_text` puts FSI..PDI around user, transcript or OS-supplied text quoted inside an English UI sentence, **only** when it holds a right-to-left character (bidi class R/AL/AN), per paragraph, after dropping any embedding/override/isolate control from the display copy; `quote_user_text` replaces `!r` at those sites (`repr` escapes ZWNJ). Used by the tray tooltip and mic menu, the settings microphone list, save and filter messages, bookmark messages and the window-focus toast. Invariant: display copies only -- the raw value is what is stored, typed or copied, and `tests/test_bidi.py` fails if the injector, post-processing, clipboard, config-write or transcript-file modules import it. Never reverses a string; layout is the toolkit's (Qt honours isolates, measured in `tests/test_settingsui_bidi_render.py`). The CLI and transcript files get no isolates (pure, stdlib only) |
| `settingsui/overview.py`, `meetings.py`, `files.py`, `commands_view.py`, `privacy.py` | Pure view models of the app pages. `overview.py` turns a `status` reply into one state and at most one fix, reusing the tray's no-text-field rule (the tray menu takes its fix from here in turn); `meetings.py` reads and relabels only through `meeting/store.py` and never exports into a meeting folder; `files.py` builds the `yazses transcribe` argv and output path; `commands_view.py` lists example phrases that a test runs through the real grammar; `privacy.py` states the ADR-019 paths that can carry dictated text, from config |
| `settingsui/*_page.py`, `switches.py`, `widgets.py`, `background.py`, `context.py` | Thin Qt shells for those pages. Invariants: no new IPC method; a capability card only drives the Features checkbox for its slug, so there is one staging path; IPC runs on `background.py` (one call per key at a time, so a hung daemon never freezes or floods the window); transcription is a child process, so the decoder never loads into the window; no page stores dictated text |
| `settingsui/first_run.py`, `settingsui/setup_dialog.py` | The first-run setup guide: `first_run.py` (Qt-free) decides when it is offered and what each of its four steps says; `setup_dialog.py` is the Qt shell. Invariants: it opens by itself only on a new install (no config at all, or a `first-run-setup` marker that `system/firstrun.py` left as `pending` in the last seven days) and at most once; a config without a marker is never offered it; anything unreadable means "do not offer". Before the window reads a config that does not exist, `prepare` seeds it exactly as the daemon's first start would. No new IPC method (`status`, `recalibrate_mic`), the key is saved through `SettingsController.set_hotkey`, and nothing dictated is stored |
| `settingsui/palette.py`, `theme_qt.py`, `check_style.py`, `icons.py` | The `[window] theme` looks. Palettes are data whose AA contrast is tested; `system` paints nothing. Icons and the brand mark are drawn, so no asset is packaged |
| `settingsui/theme.py` | Secondary-text colour computed from the desktop palette to stay above WCAG AA 4.5:1; Qt-free maths |
| `settingsui/pages.py`, `settingsui/shell.py` | The Settings window's sidebar frame. `pages.py` (pure, no Qt, no I/O) holds the `PAGES` list and the small decisions navigation makes: page labels, which pages hold unsaved changes, which categories can be picked under a filter, what each category's count says. `shell.py` is the thin Qt painting of it (sidebar, page on show, footer); `app.py` builds each page's contents and owns every setting |
| `settingsui/single_window.py`, `single_window_qt.py` | One window per user and config file. `single_window.py` (pure) holds the claim loop (own it, hand over, or report no answer), the one-line request (page, activation token) and the names; `single_window_qt.py` holds a `SingleInstanceLock` (`settings-window-<tag>.lock` in the data directory), a `QLocalServer` on `Platform.local_endpoint` and the raising of the window. Invariants: the OS lock alone decides who is first, so a crashed window's socket file is removed by the next holder; a later launch never builds a window; the lock is released on `aboutToQuit`, before the wait for worker threads; local sockets only (ADR-019). A lock that cannot be taken at all opens the window unguarded |
| `system/servicehealth.py` | Why the daemon is *not running*, asked of the service manager rather than the daemon: `classify_service` (unit state → findings: missing `ExecStart`/203, `start-limit-hit`, crash loop) and `classify_log` (journal/log signatures → cause, exact commands, distro-correct packages via `install_command`), falling through to `diagnosis.diagnose` for runtime causes. Pure apart from `collect_service_state`. Used by `yazses start` (`_explain_start_failure`) and a `yazses doctor` "Service health" row. Complements `system/diagnosis.py`, which only sees failures the *running* daemon catches |
| `system/wayland_env.py` | Pure: the environment for a `wl-*` clipboard command inside a strict snap, whose private `XDG_RUNTIME_DIR` does not hold the Wayland socket. Applied to those commands only, so the Qt processes keep the daemon's environment. The matching hotkey choice (`/dev/input` on Wayland when a keyboard opens, else the X11 grab) is `platform/linux/snap_hotkey_listener`, shared with `yazses doctor` |
| `system/service_escape.py` | Run a command outside the daemon's systemd unit. `systemctl --user stop yazses` kills the whole `yazses.service` cgroup, which holds the tray and Settings, so a restart launched from them died between its stop and its start. `inside_unit_cgroup` (a `/proc/self/cgroup` listing places the process in the unit, matched on a whole path component) decides; `systemd-run --scope` moves the command into a scope the stop leaves alone. The cgroup read and the process run are injectable |
| `system/depsize.py` | What enabling a feature will download — *marginal* against what is installed, from a committed table of resolved closures, plus the model files it fetches on first run (ADR-018) |
| `system/dormant.py` | Which **enabled** capabilities cannot run because their optional libraries are missing — derived from the feature registry, never a hand-kept list — with the one command that fixes each (`yazses features enable <slug>`, `--force` when experimental; the refusal reason in a snap or frozen bundle). Desktop-only rows (`tray`, `overlay`) are not findings without a graphical session. A camera feature (its registry row checks for `cv2`) whose libraries all import is also not ready when `opencv_health` finds `cv2` half-deleted; that finding is `installable=False` (no **Install now**), carries `problem`, and its remedy is the pinned repair from `updater.cv2_repair_here`. Read by the daemon at start (log + one rate-limited toast), `yazses doctor` and the `yazses features` ◐ marker; `preserved_requirements` feeds the uv-tool upgrade. Pure apart from injected probes; installs nothing |
| `system/opencv_health.py` | Is `cv2` half-deleted? `cv2_half_deleted` is the one decision the start-up dormant check and `yazses doctor`'s **OpenCV** row share: an OpenCV distribution is installed and `cv2` is a namespace package, or a package without its native module (left behind when removing one of two OpenCV builds deletes the files they share). Never imports `cv2`; a whole install costs one `find_spec` and one directory listing, and package metadata is read only when the directory already looks broken. Owns `CV2_DISTRIBUTIONS` / `installed_cv2_versions`, which `updater.py` re-uses. Stdlib only, never raises |
| `system/ondemand.py` | The one-action install for a dormant feature: the daemon toast's **Install now** / **Not now** buttons and their handler (one install at a time), the `yazses start`/`restart` terminal prompt, `yazses features install`, and `yazses features repair` (`repair_plan` splits the dormant set into installable and blocked before anything runs; `repair_summary`/`repair_exit_code` report per feature). Installs only on a click, a typed yes or the command; no button where `dormant.py` says nothing can install |
| `settingsui/maintenance.py`, `settingsui/maintenance_panel.py` | The Settings window's **About and updates** box. `maintenance.py` (pure) turns an update check plus `installer_update.one_click_offer` into one action (one-click hand-off, verified pip-family upgrade, open the releases page, or none) and routes each dormant feature to the install that can work here (`ondemand.install_one`, an ADR-028 pack via `packs.manage.install` in a frozen build, or a disabled button with `dormant.py`'s reason); it reads the transaction's undo outcome from `deps._undo`'s own lines. `maintenance_panel.py` owns the widgets and runs every check, hand-off, upgrade and install on a `QThread`, delivering results through a UI-thread `QObject` relay (a signal connected to a plain callable would run it on the worker thread). Implements no update or install logic: it calls `tray.updates.check_updates`/`hand_off_outside_tray`, `updater.run_upgrade_checked` and the functions above |
| `system/install_txn.py` | Pure decisions for a feature install as a transaction: the install channel (`uv-tool`, `pipx`, `editable`, `venv`, `system`, `snap`, `frozen`) and `METHOD_CHANNELS` from every `updater` install method; YazSes's base requirements as `--constraint` lines; markers evaluated for pipx (which ignores them); snapshot/diff of the installed set and the undo specs. `system/deps.py` runs the subprocesses |

### `src/yazses/platform/`

| File | Role |
|---|---|
| `base.py` | Protocol interfaces: `HotkeyBackend`, `InjectorBackend`, `LifecycleBackend`, `IpcServer`, `IpcClient`, `PermissionsBackend`, `TrayBackend`, `FileOpener` (opens a file with the default app; one per OS family, the BSDs share Linux's), `UrlOpener` (hands a custom-scheme URL to its registered program for "send to", [ADR-031](adr/adr-031-send-to-prefill-handoff.md): on Linux and the BSDs the xdg-desktop-portal `OpenURI` over the session bus via `jeepney`, falling back to `xdg-open` only when no portal received the URL, or once after the portal's `Response` 2 / `NSWorkspace` / `os.startfile`, in the same `platform/<os>/fileopen.py`; `require_local_scheme` refuses web, file and script schemes before anything starts), `ClipboardWriter` (leaves dictated text on the clipboard for the copy-instead-of-type fallbacks, marked to stay out of history and sync). Also `Platform.camera_cover_factory` (#923) — the optional `CameraCoverSignalFactory` building a `CameraCoverSignal` whose `covered(index)` is the hardware's word on a privacy shutter (`True` / `False` / `None` = no signal; never captures, never raises): Linux `linux/camera_cover.py`, `None` elsewhere. Also `Platform.injection_backends` — the `[injection] backend` values an OS acts on (`None` = all; Windows names `auto` and `clipboard`), which the settings window lists instead of offering Linux tools the OS ignores. Also `Platform.pointer_factory` — the optional `PointerSinkFactory` a bundle registers, `None` on an OS with no pointer backend yet (a factory, so nothing is constructed and no permission asked until a pointer consumer is enabled), with `Platform.absolute_pointer_unavailable_reason` (Linux on Wayland: the portal pointer is relative-only), which makes the voice mouse grid refuse without calling the factory. And `Platform.accessibility_factory` (#164) — the optional `AccessibilityFactory` building an `AccessibilityBackend` (`snapshot()` = ADR-v2-151's `SemanticSource.snapshot` over the focused window, plus `perform(entity_id, action)` on a node of the latest snapshot only); `None` with `accessibility_unavailable_reason` where it cannot work, and `None` on every OS but Linux (`NO_ACCESSIBILITY_BACKEND_REASON`). And `Platform.local_endpoint` — names the local socket through which a second `yazses settings` reaches the open window (a socket file in `state_dir` by default; `windows/ipc.py::window_endpoint_name` names a pipe). And `Platform.primary_modifier` — the modifier the OS's application shortcuts use (`PRIMARY_MODIFIER_CTRL` by default, `PRIMARY_MODIFIER_CMD` on macOS); `commands/dispatch.py` and `commands/profiles.py` pick their macOS keymaps from it, so neither branches on the OS. And `Platform.focused_app_factory` — the optional `FocusedAppFactory` building a `FocusedAppProvider` whose `app_id()` names the focused application and nothing else (an identifier, never a title or path): macOS `macos/focused_app.py` (NSWorkspace frontmost app's bundle id, AppKit imported lazily, the factory raises with its reason without it), Windows `windows/focused_app.py` (foreground window's process image name via `QueryFullProcessImageNameW`, basename only); `None` on Linux and the BSDs, where the text-target detector answers instead, with `focused_app_unavailable_reason` for a platform that knows it cannot. And `Platform.focused_cwd_factory` — the optional `FocusedCwdFactory` building a `FocusedCwdProvider` whose `cwd()` is the focused window's process working directory, for `[context] use_git`: Linux `linux/focused_cwd.py` on an X11 session only (xdotool `getwindowpid`, then `/proc/<pid>/cwd` of the youngest descendant); `None` on Wayland and every other OS |
| `factory.py` | `get_platform()` — detects `sys.platform`, returns `Platform` dataclass. `get_file_opener()` — the `FileOpener` for this OS, without building a `Platform` (`yazses fileopen`). `get_url_opener()` — the `UrlOpener` likewise (`sendto/handoff.py`). `get_clipboard_writer()` — the `ClipboardWriter` for Windows (`windows/clipboard.py`) and macOS (`macos/clipboard.py`), `None` elsewhere (`system/clipboard.py`). `get_selection_unavailable_reason()` — why this OS cannot read the selected text (Windows, macOS), `None` where `system/clipboard.py` can; Offline Command Mode refuses on a reason instead of typing over an unread selection |
| `*/permissions.py` | Keyboard capture, microphone and (ADR-v2-145 / #414) **camera**. `check_camera()` returns a `CameraPermission`, never a bare boolean, and returns `NOT_DETERMINED` — never `GRANTED` — when it cannot answer |
| `emg/backend.py` | `EMGBackend` — `HotkeyBackend` over USB CDC serial YESP protocol (v0.4.0); requires `pyserial` optional dep |
| `linux/` | evdev hotkey, LinuxInjector (xdotool/ydotool/wtype/clipboard), systemd lifecycle, Unix socket IPC. `camera_cover.py` reads the V4L2 privacy control of `/dev/videoN` and the `SW_CAMERA_LENS_COVER` input switch (the latter only while the machine has exactly one camera, since it names none), by `ioctl`, stdlib only. `accessibility.py` decides at bundle build whether AT-SPI can work (a desktop session and a locatable `pyatspi`, found with `find_spec`, never imported there) and says why not; `atspi_tree.py` is the backend, imported on first use: the active window only, showing nodes only, names/roles/action names, text content only for an unnamed node and never from a password field, a terminal or an editable field, bounded by `grounding/treewalk.py`, ids prefixed per snapshot so a stale id is refused |
| `bsd/` | FreeBSD/OpenBSD/NetBSD/DragonFly: a thin composition over the Linux backends, with its own autostart answer. Experimental, never run on real BSD hardware |
| `macos/` | CGEventTap hotkey, MacosInjector (CGEvent Unicode), launchd lifecycle, rumps tray, `pointer.py` (`MacosPointerSink` over CoreGraphics) |
| `windows/` | WH_KEYBOARD_LL hotkey, WindowsInjector (SendInput UTF-16), named-pipe IPC, pystray tray (messages that arrive before the icon is visible are held, newest five; the icon is reassigned only on a colour change), `lifecycle.py` (**invariant**: the daemon's `daemon.lock` answers "is it running, and which PID" first; the PID file outlives a signed-out daemon and is trusted only where no lock file exists or the holder wrote no PID; the `HKCU\Run` entry names a windowed program wherever the install has one), `integrity.py` (`Platform.input_block_probe`: "elevated" when the foreground window's integrity level is above ours, the UIPI block `SendInput` never reports, so the no-text-target guard sends the dictation to the clipboard), `pointer.py` (`WindowsPointerSink` over SendInput mouse events), `update_handoff.py` (`WindowsUpdateLauncher`: the `UpdateLauncher` Protocol — a detached `-EncodedCommand` PowerShell job that waits for YazSes to exit — and installs nothing if it has not within 300 s — re-checks the installer's SHA-256, runs the silent, never-elevated in-place upgrade or the choco/winget/scoop command by absolute path, records the exit code and relaunches YazSes either way; also reads the Inno uninstall key for the install scope and asks each package manager which version its feed carries; ADR-027) |

### `src/yazses/cameraperm/` (EYE-PERM-001, #414 — camera permission + packaging contract)

One answer to "may this install open the camera, and if not, why?", shared by every
camera feature so that gaze, the face-gesture switch and the head pointer cannot each
invent their own. Pure and dependency-free; the OS probe is injected from the platform
seam and the heavy camera libraries are never imported here.

| File | Role |
|---|---|
| `contract.py` | `CameraPermission` (granted / denied / not-determined / unavailable / unsupported-platform), `CameraBlocker`, `CameraFacts`, `CameraGate`, `evaluate()`, `needs_permission_probe()` |
| `matrix.py` | The checked-in packaging matrix: which install format can run a camera feature, and what it must declare (`NSCameraUsageDescription` + the `com.apple.security.device.camera` entitlement, MSIX `webcam`, snap `camera`, flatpak `--device=all`). Cross-checked against the real manifests by `tests/test_camera_packaging_matrix.py` |
| `probe.py` | `resolve()` — gathers config, installed runtime and install format, and asks the OS **only** after the first two allow it |

**Invariants.** (1) With every camera feature off — the shipped default — the OS is never
asked, so no camera permission prompt can occur. (2) A format that cannot run a camera
feature declares no camera capability (R-21), and one that can must declare it before the
feature is claimed to work. (3) A probe that cannot determine the state reports
`NOT_DETERMINED`; nothing but `GRANTED` opens a camera. (4) A format the matrix marks
`can_add_runtime = False` never runs pip: `system.deps.install_blocked_reason` reads the
same row, so every enablement surface refuses a camera feature there before writing config.

### `src/yazses/handsfree/` (hands-free composition, ADR-v2-148)

What the camera-driven inputs must *share* rather than each reinvent: one suppression
state, and one privacy-safe way to report their health. Pure and dependency-free — no
camera, no clock, no config import, no thread of its own.

| File | Role |
|---|---|
| `safety.py` | The global stop + stale-signal watchdog (#417): `HandsFreeSafety`, one ACTIVE/PAUSED/FAULTED `SafetyStatus` with per-source `SourceHealth`, and `gate_from_config()` returning `None` until the user opts into `[handsfree_safety]` |
| `switchhold.py` | One switch-held turn (`[emg]`) that a pause ends exactly once: a press is refused while paused, the device's later release is a no-op, and a pause set on the gate by a chord or face switch is polled for while a hold is open. Start, end and paused checks are injected |
| `holdowner.py` | Which activation source (hotkey, command key, face switch, `[emg]`, biosignal) owns the open hold. A press or release from another source is ignored; a tapped auto-stop turn, with nothing physically held, can be taken over to stop it. Pure |
| `observability.py` | EYE-OBS-001 (#416). `HandsFreeFacts` → `HealthRow`s, rendered once and consumed three times: `doctor_rows()` for `yazses doctor`, `render_status_lines()` for `yazses status` and the controls window's health rows. The Head-Pointer's controller states live in one table (`HEAD_STATES`) all three read, and `tests/test_handsfree_surfaces_agree.py` drives one fabricated machine through each surface's *real* gathering path and fails if they disagree. `as_payload()`/`facts_from_payload()` are the IPC wire, a whitelist rather than `asdict`. Invariant: a sample older than the stale window (the watchdog's `stale_after_ms`, else `DEFAULT_STALE_AFTER_MS`, which a test holds equal to every consumer's own freshness limit) is never reported as tracking valid. A failed shared source's remedy is chosen by its `failure_kind` (`FAILURE_REMEDIES`, held total over the producer's kinds) |
| `preset.py` | The `[handsfree]` preset (#410). A pure expander (stdlib + config schema only) that rewrites the raw config before any section is built, so the result is ordinary per-feature config; a user-written key always wins and weakening the safety floor refuses the preset naming the key. `config.py` is its only caller and an AST test asserts nothing reads `cfg.handsfree` at run time. The preset is also the `features` registry row `handsfree` (experimental, off): `enable_refusal()` is the safety-floor gate that `yazses handsfree enable`, `yazses features enable handsfree` and the settings window all apply before writing, and `floor_unmet()` lets `inactive_reason` say when a requested preset was refused. `config.handsfree_preset()` is the registry's one status read of the section, and a test limits its callers to `system/features.py` |
| `recovery.py` | The recovery hierarchy as a pure rule: a destructive action never falls back to an inferred stand-in such as the focused window; every degraded result carries feedback |
| `stopword.py` | The voice stop word, pure and stdlib-only: `matches(utterance, phrase)` is an equality test on the WHOLE normalised transcript (case, edge punctuation and hyphen/space variants only; never a substring), `problem()` validates a configured phrase (2-6 words; checked at load by `configcheck`). It decides only; `Daemon._try_voice_stop` acts, by asking the `handsfree` IPC handler to *pause* (there is no resume phrase), before any other handler sees the utterance, and types nothing |
| `panel.py`, `panel_io.py` | The accessible controls view-model (banner, Pause/Resume/Recover/Recenter, health rows, face-switch mappings — every state a word, no action takes a pointer position) and its gather/perform layer, which reuses existing probes and never opens the camera. The Qt shell is `settingsui/handsfree_panel.py` |
| `probe.py` | The impure gatherer: config → requested features, the feature registry → whether a runtime path drives each one, an optional platform seam → the pointer backend's name and capabilities, and the stored gaze calibration's validity. Opens no camera and starts no pointer session |

**Invariants.** (1) With every camera feature off — the shipped default — `health_rows()`
is empty, no `doctor` row is printed, and the `handsfree` status field is `null`. (2) Only
names, states, ages, counts and capability flags reach the output: `HandsFreeFacts` has no
field able to hold a gaze coordinate, head angle, blendshape score, landmark, frame or
window title, which is how R-09 is kept by construction rather than by review. (3) A probe
that cannot determine a state reports `unknown` — never a default that reads as OK — and
does so as a `SKIP` so it cannot become a permanent warning on a working install
(ADR-021). (4) A cause is reported once: a blocked camera produces one failure, and the
perception row points at the Camera row rather than restating it. (5) A state the running
daemon holds is never reported as `unknown` by a surface that could have asked: `doctor` and the
window read the daemon's `status`, and a shared camera source that *failed* is a failure, not
"running". (6) Every continuous consumer honours the gate's one-shot `clear_pending` latch, so
no half-made activation crosses a stop or a re-arm: the Head-Pointer drops its dwell and treats
the next frame as a settling frame; the face switch's `SwitchMapper.frame()` reads the gate on
every frame that carries a face (a faceless frame counts nothing toward a hold) and returns the latch, and `FaceGestureBackend` then calls
`GestureSwitch.discard_pending()` on every detector before that frame is counted (an open hold
stays held, so a face still gesturing across a Resume must relax and gesture again); Gesture
Chords do the same (#408): `ChordEngine.frame()` reads the gate on every tick that carries a
signal (and on every tick while an engagement is open), taints an engagement in flight so only
the stop path can complete it, and returns the latch, and `SensorTokens` then calls
`GestureSwitch.discard_pending()` on every face-token detector and
`HeadGestureDetector.discard_pending()` on the head detector before the tick's frame is counted.
A local `yazses gesture pause`/`resume` is the same boundary. (7) Shutdown closes the gate before anything is stopped:
`Daemon.shutdown` closes it before stopping the activation sources, and `Daemon._shutdown`
closes it again (idempotent) before the pointer and camera backends.

### `src/yazses/inject/` (Linux sub-backends)

| File | Role |
|---|---|
| `registry.py` | The one backend table and the pure `select()` over it. `auto` takes, by session: Wayland ydotool → portal (only with consent) → wtype; X11 xdotool; otherwise clipboard. `unicode` is used only when named. `[injection] backend` values derive from it |
| `auto.py` | `get_injector()` (asks the registry), the ydotool socket and readiness probes, and the `[injection]` environment bridge |
| `base.py` | `BaseInjector` protocol (inject, inject_backspaces, inject_key_sequence) |
| `xdotool.py` | X11 via `xdotool type` / `xdotool key` |
| `ydotool.py` | Wayland via `ydotool` |
| `wtype.py` | Wayland via `wtype` |
| `portal.py` | Wayland via the XDG RemoteDesktop portal (`PortalInjector`), the only path a strictly confined snap can type on. Holds the one `_PortalSession` — consent copy, restore token (with the device mask it answers for, so a request that adds the pointer asks again), idle release — and, per ADR-v2-146 rule 6, the pointer backend `PortalPointerSink` that extends that same session |
| `clipboard.py` | Universal fallback via clipboard + Ctrl+V. Any failure after the copy succeeded raises `PasteUnavailable` (also used by the Windows paste backend), so the notice says the words are on the clipboard. `LinuxInjector` never replays a *timed-out* backspace or key run through it: part of the run may already have been sent |
| `streaming.py` | `StreamingInjector` — tracks the partial text; correction-on-commit via BackSpace, never more presses than visible characters |
| `replace.py` | Pure. Replacing text YazSes typed (erase with backspaces, then type), shared by Interruptible Proofreading, Spoken Edit and Punch-In. `run_replacement` runs erase → type → restore → clipboard with the injector and clipboard passed in; `settle_replacement` maps the results onto the undo record and the notice. Invariants: a failed retype types the erased words back; an erase that stopped part-way is never typed over; the ledger/`[timeline]` record never claims more characters than are certainly on screen; no notice quotes the dictation |
| `payload.py` | Pure. `hide_payload()` / `describe_argv()`: a failed or timed-out tool call re-raises with every argument after `--` (the text being typed) described by its length, so the exception that `LinuxInjector` and the daemon log at WARNING, and `last_error` keeps, never quotes the transcript |

### `src/yazses/pointer/` (pointer output boundary, ADR-v2-146)

The sibling of `inject/` for the *pointer* rather than the keyboard, and for the same
reason: Head-Pointer, the voice mouse grid and future gaze-assisted control all produce
pointer intent, and none of them may contain a platform command. Pure and
dependency-free — standard library only, no camera/gaze/head-pose concept, no
subprocess. Platform backends arrive one at a time (X11, the existing XDG RemoteDesktop
portal session, macOS, Windows), each living with its own OS code and reached through the
platform layer. The sink is deliberately dumb: dwell, confirmation and global pause all
live above it.

| File | Role |
|---|---|
| `base.py` | `PointerSink` protocol (`capabilities`, `move_relative`, `move_absolute`, `click`, `scroll`, `close`), `PointerButton`, `PointerCapabilities`, `PointerError`/`PointerUnsupportedError`/`PointerBackendError`, and the `check_finite`/`require_*` guards every backend validates with |
| `consent.py` | The permission vocabulary for a backend that has a consent step (`PointerConsent`: `not_required` / `pending_consent` / `granted` / `denied` / `unavailable` / `unknown`), the pure `classify_portal_session` that maps a RemoteDesktop session's record onto it, and the optional `ConsentReporting` protocol (`pointer_consent()`) a sink implements. A separate optional protocol, not a seventh `PointerSink` method, because `PointerSink` is `runtime_checkable`. The Head-Pointer asks it before it moves, so an unanswered dialog is a state, not a fault |
| `route.py` | `plan_pointer_route` — a pure prediction of which backend would drive the pointer (`portal` / `x11` / `sendinput` / `quartz` / none) from the session type, the typing backend and whether python-xlib is importable. What `yazses doctor`'s Pointer output row shows; held equal to `platform/linux/_pointer_factory` by `tests/test_pointer_route.py`. `uinput` and `xdotool` are not pointer backends in this build and are never named |
| `subpixel.py` | `SubPixelAccumulator` — pure, carries the remainder when a native API only takes whole steps (Windows' `LONG` pixel delta, CoreGraphics' `int32` line count), so a head-driven fraction of a pixel per frame is accumulated rather than rounded away. A taken step is spent, which is ADR-v2-146 rule 4 in arithmetic: a motion whose platform call fails is lost, never folded into the next one |

Unsupported is explicit, never a silent no-op: every implementation defines every method
(including `move_absolute`, which many backends cannot offer) and raises
`PointerUnsupportedError` for what `capabilities()` already said it cannot do.

**The backends live with their platform, not in this package.** `src/yazses/pointer/` is
held to an import-purity test (`tests/test_pointer_contract.py`): standard library only,
and no `subprocess` or `ctypes`. A backend needs exactly those things, so each one sits
beside the rest of its OS's code and is reached through the platform layer:

| Backend | Where | Mechanism |
|---|---|---|
| X11 | `platform/linux/pointer_x11.py`, opened by `platform/linux/build_pointer_sink()` | XTEST via python-xlib (already a Linux/BSD base dependency, already used by `hotkey_xgrab.py`) — no subprocess per motion, which `xdotool` would cost once per camera frame |
| Wayland | `inject/portal.py`, opened by `PortalInjector.pointer_sink()` | XDG RemoteDesktop `NotifyPointer*` on the **existing** session |
| macOS | `platform/macos/pointer.py` | CoreGraphics `CGEvent*` via PyObjC |
| Windows | `platform/windows/pointer.py` | `SendInput` mouse events via ctypes |

Wayland sits in `inject/` for a stronger reason than purity: ADR-v2-146 rule 6 requires
**one** RemoteDesktop session, so the pointer extends the session dictation already types
through. `POINTER` joins the single `SelectDevices` call only while a sink is open, and a
pointer consumer therefore raises no second consent dialog. Capability is read from the
`Start` response's granted-device mask rather than from having asked; absolute motion is
refused because `NotifyPointerMotionAbsolute` addresses a position inside a ScreenCast
stream, which this session deliberately does not have.

Sharing the session means sharing its one D-Bus connection between two threads: dictation
types on the daemon's thread while the Head-Pointer moves on the perception thread. That
connection is a `jeepney.io.blocking` one, whose `send` takes no lock, so every `Notify*`
goes out through `_PortalSession._notify`, which holds `_send_lock` for one message (never
across a keystroke's delay). The grant is gated on what the negotiation *asked* for, not on
which consumers are still registered when `Start` returns. The keyboard's wire is held
byte-identical with and without a pointer consumer by `tests/test_portal_shared_session_wire.py`.

The X11 backend injects its display connection (`X11PointerConnection`), so the shared
contract suite runs in CI with no display server, and it keeps the X11 dialect where it
can be asserted on: button 1/2/3 for left/middle/right, buttons 4-7 for one wheel notch
each (`+dy` down is button 5, so the sign never flips at the boundary), integer device
coordinates rounded half away from zero at the Xlib call with no remainder carried, and a
flush after every operation — including a failed one, so a queued press cannot ride out
on the next action a user asks for.

⚠ **The backends disagree about sub-unit motion, and whoever wires Head-Pointer (#404)
must reconcile it.** macOS and Windows carry the remainder through `SubPixelAccumulator`;
X11 rounds half away from zero and carries nothing, so a head movement producing under
half a device unit per frame moves an X11 pointer not at all while it moves a Windows one.
Both choices are defensible at the backend — accumulating inside a sink adds hidden state
to something ADR-v2-146 keeps deliberately dumb — but the consumer must accumulate, or the
same head motion behaves differently per platform.

No fake ships in `src/`. `tests/pointer_fake.py` holds `FakePointerSink`, which records
`PointerAction` values instead of moving anything — a click records a press **and** a
release, and `fail_with()` models a dead backend — and `tests/pointer_contract.py` is the
shared behaviour suite: each backend subclasses `PointerSinkContract`, supplies four
hooks (`make_sink`, `recorded`, `induce_failure`, `clear_failure`), and inherits the whole
contract rather than re-describing it. The recorded-action vocabulary itself
(`PointerAction`, in `yazses.pointer.actions`) is data and does ship, so the suite imports
nothing from `tests/`: an out-of-tree backend copies that one file next to its own tests.
`tests/test_pointer_contract_mutants.py` keeps the suite honest by running it against
deliberately wrong sinks (swallowed errors, reordered or dropped releases, success after
`close()`, replayed or queued commands, silent no-ops, a flipped scroll sign, a clamped
absolute position, a capped or split long move, a capability reported as an outage) and
requiring a named test to go red for each.

**Bounds are not the sink's.** A sink passes positions and deltas through unchanged apart
from its documented unit conversion: no clamp to zero or to the primary display, because a
display left of or above the main one has negative coordinates (ADR-v2-149), and no
per-call cap or split, because speed limits belong to the feature. An unsupported operation
raises `PointerUnsupportedError` in every sink state, failing or closed, so "cannot ever"
is never reported as "cannot right now". Spec: `design/specs/eye-pointer-output.md`, *Bounds*.

One thing the contract does **not** pin: whether a click
whose release fails after its press makes a best-effort release. The portal sink does; the
X11, macOS and Windows sinks leave the button down and say so — a maintainer decision.

**Platform backends (EYE-PTR-003, #402).** Each is two layers: a sink holding the whole
contract and knowing nothing about the OS, over an injected native-API object holding
nothing but the platform calls. That seam is why the shared contract suite runs on Linux CI
against the real sink classes, and why the native layer can be driven by a fake Quartz
module or a fake `SendInput` — the ctypes struct packing is genuinely exercised, since
ctypes works everywhere.

| Backend | Capabilities reported | Notes |
|---|---|---|
| `platform/macos/pointer.py` (`quartz`) | relative + **absolute** motion, three buttons, vertical scroll | No relative mouse event exists, so motion is read-cursor-then-post-absolute. Vertical scroll is negated (Apple's axis 1 is up-positive). **Horizontal scroll is reported absent on purpose**: Apple documents no sign for axis 2 and no Mac is available to settle it, and an inverted horizontal scroll makes a head-driven pointer fight its user. The platform factory is `build_macos_pointer_sink`, not the bare class: it refuses at open time with `PointerUnsupportedError` when the Quartz bridge is missing and `PointerBackendError` when `CGPreflightPostEventAccess` says no, so the Head-Pointer reports the Accessibility pane before the first head movement |
| `platform/windows/pointer.py` (`sendinput`) | relative motion, three buttons, vertical + horizontal scroll | **Absolute motion is reported absent on purpose**: `MOUSEEVENTF_ABSOLUTE` takes 0-65535 normalised coordinates over a multi-DPI virtual desktop, which ADR-v2-146 names as the case absolute coordinates get wrong. Vertical scroll is negated, horizontal is not — both signs are documented by Microsoft |

**Neither backend has ever run on its own OS.** No Mac and no Windows machine exists in
this project's CI or on the maintainer's desk, so every native call in both is written from
vendor documentation and verified only against a fake. `SendInput` in particular returns the
count of events it *inserted*, which UIPI can discard afterwards, so a full return count is
treated as "Windows accepted this" and never as "the pointer moved". Both module docstrings
say so, and the live-smoke evidence `design/specs/eye-pointer-output.md` asks for is still
outstanding for both.

### `src/yazses/stt/`

| File | Role |
|---|---|
| `faster_whisper.py` | `FasterWhisperEngine` — wrapper around `faster_whisper.WhisperModel`; accepts `initial_prompt` (vocabulary and opt-in context terms; no editor/LSP context reaches it) |
| `vocabulary.py` | Built-in STT vocabulary. `merge_initial_prompt(*parts)` always primes the coined app name `YazSes` (`BUILTIN_PROMPT`), placed **after** the configured/personal vocab because faster-whisper keeps only the last `PROMPT_TOKEN_BUDGET` = 223 tokens of a prompt and silently drops the front — first meant first to be discarded, so a large vocabulary cost exactly the priming this module exists for. Single chokepoint used by `daemon._effective_initial_prompt`, which also merges the user's personal dictionary (`system/vocabulary.py`, `yazses vocab`) |
| `resident.py` | `IdleUnloadEngine` — `[stt] idle_unload_s` (ADR-029 §1, off by default: `0` builds no wrapper). Wraps the built engine; decodes count in/out under one condition (never held across a decode, so decodes still run side by side); one thread reloads through the daemon's `build_engine` while others wait; `detach_if_idle()` never blocks and hands back the engine only when the residency `IdleTracker` says it is due and nothing is in flight; `prefetch()` at a press starts the reload in the background while the user speaks. Delegates unknown attributes to a resident engine without loading one |
| `profiles.py` | Pure speech profiles (#930, [ADR-036](adr/adr-036-speech-profiles.md)): `fast`/`balanced`/`accurate` name `tiny`/`base`/`small` (`.en` when `[stt] language` is English), and `recommend(Machine(ram_gb, logical_cpus), engine=, language=)` suggests one with its reasons. Installed RAM decides (`fast` below 3 GB); the CPU count is reported and never decides; another engine, or a language none of the three covers, gets no suggestion. The error-rate, memory and size figures are copies of `docs/benchmarks.md`, held equal by `tests/test_speech_profiles.py`. `yazses model recommend` is the only caller; it probes through `platform.describe_host()` and neither writes config nor downloads |
| `streaming.py` | `StreamingEngine` — background decode thread, LocalAgreement stable-prefix policy (ADR-002). `prefix_stable_for_ms()` accessor + `prewarm()` feed Ghost Ahead endpoint anticipation |
| `filters/disfluency.py` | Disfluency filter: filler removal → 2-gram dedup → **opt-in collapse pass (Rule B.5, ADR-015): sub-word repetition + prolongation collapse for Dysfluency-Friendly Mode, off by default, `_is_protected`-guarded** → self-correction rollback |
| `endpoint.py` | Ghost Ahead pivot (spec-ghost-ahead): `EndpointAnticipator` (with debounce) — predicts end-of-utterance from partial-transcript stability + trailing silence. **Wired** into `_partial_poll_loop` via `daemon._endpoint_prewarm_tick`: on a likely endpoint, pre-warm (eager, discardable decode); `[endpoint]` off by default. Speculative finalize (Phase 2) gated |
| `parakeet.py` | `ParakeetEngine` — NVIDIA Parakeet TDT over `onnx-asr` (`[stt] engine = "parakeet"`; default checkpoint `nemo-parakeet-tdt-0.6b-v2`, English-only). Opt-in (`yazses features enable stt-parakeet`); `onnx_asr` is imported lazily in `__init__`, and `factory.build_engine` turns a missing package into a warning plus a faster-whisper fallback. Ignores `initial_prompt` (no prompt conditioning), so personal vocabulary is recovered afterwards by `postprocess/vocab_correct.py` |
| `moonshine.py` | `MoonshineEngine` — Moonshine over `useful-moonshine-onnx` (`[stt] engine = "moonshine"`; default `moonshine/base`), built for short CPU segments. Keeps inside upstream's 0.1–64 s audio bounds: a shorter buffer returns `""`, a longer one is split on the silence gate and the pieces joined. Takes `transcribe()`'s list-of-strings result and passes un-batched 1-D audio. Also ignores `initial_prompt` |
| `latency.py` | Pure, dependency-free decode-latency percentiles per model (#296): `LatencyWindow` (a bounded in-memory window, 200 samples per model, owned by the daemon, nothing written to disk), `summarise`/`percentile`, and `render_status_lines` for `yazses status`. `p95_ms` is `None` below `MIN_SAMPLES_FOR_P95` = 20 samples rather than a number nobody should trust. Needs no `[learning]` opt-in |
| `errors.py` | Failures the user can fix, phrased so they can (#310). `ModelUnavailableError` carries the printable guidance and a `notification()` for the toast, and `core/daemon.py` catches it to hold the process in ERROR state with IPC alive instead of dying with a traceback. Subclasses: `ComputeTypeUnsupportedError` (`[stt] compute_type` the CPU refuses) and `LanguageUnsupportedError` (raised by `factory.py` before any model loads, #515). `looks_like_a_blocked_network` only adds a hint; it never decides whether to fail |
| `decoder_settings.py` | Pure: `file_decoder_settings(stt, section)` -> frozen `DecoderSettings` (model, language, task, device, compute_type, threads, beam, conditioning, `chinese_script`, `persian_normalisation`, warnings) for every **file** decode — `yazses transcribe`, `meeting recover`, the meeting post-pass without an engine, and the MCP `transcribe` tool. An empty `[recimport]`/`[meeting] model` inherits `[stt] model` (never another engine's checkpoint); the section's `language` is authoritative. `require_section()` raises `TypeError` on a whole `Config` where a section belongs — the substitution that made the MCP tool decode `small.en` English silently |
| `faster_whisper.py` | `FasterWhisperEngine.transcribe` (fast path) + `transcribe_words()` — opt-in word-timestamp path returning `(text, list[Word])`, used by Prosody Ink (`[prosody]`) and by Diarized Recording Import (`recimport/pipeline.py`, `yazses transcribe <file>`) |

### `src/yazses/models/` (#929, epic #928 — one model registry)

| Module | Role |
|---|---|
| `registry.py` | Pure, lazily-importing read model over `stt/download.py`, `commands/model_manager.py`, `tts/download.py`, `recimport/download.py` and `gaze/download.py`: `build_registry()` lists every model kind (stt, vad, slm, tts, diarization, gaze) with size, on-disk state and owning feature; `remove_entry`/`disk_usage` back `yazses model remove|disk`. Removal invariant: an entry carries a `keep_reason`, and `remove_entry` raises `KeptModelError` without deleting anything, when a model setting (a field with `model` in its name, or `voices_path`/`adapter_path`) names its files, a folder holding them or something inside them, when removal would delete a path any other string setting names (`configured_paths` walks the whole config; `~` and environment variables are expanded, empty results skipped, relative values also read from the home folder, and a relative model path is also matched by its parts, since the daemon's working directory is unknown), when a link directly inside a folder a model setting names leads to them or that folder cannot be read (one level, no link is entered), when the model's file or folder (for loose files, also their folder) is a link, or when `config.toml` cannot be read; a speech model is deleted as its one Hugging Face repo folder, complete or `partial` (no snapshot holds `model.bin` and a `vocabulary.*` file). `ensure_model(kind, name, policy, is_cached=, download=)` (`auto`/`ask`/`never`) decides without ever touching the network itself; a failed fetch keeps the original exception (`EnsureResult.raise_for_failure()`). Routed through it so far, all at `auto`: the Read-Back voice (`tts/kokoro.py`), the FaceLandmarker asset (`gaze/download.py`, one place for the gaze, perception and face-gesture backends), and the pyannote pipeline and ECAPA encoder, through `system/hfcache.load_cache_first(kind=, name=)`, where the cache-only load answers "is it cached". [ADR-035](adr/adr-035-model-download-policy.md) (Proposed) lists the fetches still outside it and proposes the config key that would feed the policy; the key is not added (ADR-030, L3). The Read-Back, FaceLandmarker, GGUF and sherpa downloaders install through `system/partfile.part_file` (a private temp file, renamed into place only when whole), and `system/hfcache` holds one lock around its process-wide offline switch. |

### `src/yazses/recimport/` (Wave O, ADR-v2-125 — Diarized Recording Import)

Reached from `yazses transcribe <file>`, `yazses meeting recover`, the meeting post-pass
and the MCP `transcribe` tool; no IPC/hotkey involvement. Decoder settings come from
`stt/decoder_settings.py` (one rule for every entry point). Off by
default; diarization is lazy behind the `diarization` extra. `pipeline.py::transcribe_file`
is pure orchestration with injected backends, so every stage is unit-testable without models.

| File | Role |
|---|---|
| `pipeline.py` | `transcribe_file()` — orchestrates decode → STT words → optional diarize → align → name → render |
| `audio_io.py` | `load_audio()` — PyAV via `faster_whisper.decode_audio` (any format → 16 kHz mono), ffmpeg-CLI fallback; **no new dep** |
| `diarizer.py` | `SherpaDiarizer` (sherpa-onnx int8 ONNX); `factory.build_diarizer()` returns `None` when dormant |
| `pyannote_backend.py` | `PyannoteDiarizer`, the optional accuracy backend (`[recimport] backend = "pyannote"` / `[meeting] backend = "pyannote"`, `diarization-pyannote` extra; torch plus a gated Hugging Face download). Same contract as `SherpaDiarizer`, speaker ids normalised to `speaker_N`. Sets `PYANNOTE_METRICS_ENABLED=false` *before* importing pyannote, whose usage tracking is otherwise on by default; its one network access is the one-time gated model download (ADR-019 dependency fetch), with the token read from the environment or the Hugging Face cache and deliberately not a config key |
| `factory.py` | `build_diarizer()`, `diarization_status()` / `diarization_advice()` (readiness per backend without importing the heavy one) and `speaker_count_advice()` |
| `plausibility.py` | `attribution_problem()`: after a run, does the diarization look like people or like fragments? Judges the *shape* of per-label speaking time, not the speaker count; advisory and one-directional, it never edits or suppresses a transcript ([ADR-v2-133](adr/adr-v2-133-diarization-clustering-default.md)) |
| `subtitles.py` | Pure word-timestamp segmentation and SRT/VTT formatting, CJK-aware (ADR-v2-083) |
| `align.py` | Pure-numpy max-overlap word↔turn assignment + `merge_utterances()` |
| `naming.py` | Speaker naming: `--names`/`--rename` > enrolled voiceprint (`voiceprint/` centroid + `nearest_profile`, gated ≥`min_speaker_seconds`/≥`name_threshold`) > "Speaker N" |
| `render.py` | txt / md / srt / vtt / json writers (reuses `subtitles.py`, `diarize/labels.py`) |
| `download.py` | Fetches the ~15 MB sherpa segmentation + embedding models |

**Evidence and limits.** The sherpa clustering defaults were re-set by
[ADR-v2-133](adr/adr-v2-133-diarization-clustering-default.md) (Accepted) after being scored on the
AMI test split and VoxConverse: `[recimport] cluster_threshold` is `1.0` and `[meeting]
cluster_threshold` is `1.2` in `config.py`. The ADR records that no single value is best across
domains, so the speaker count is advisory, which is why `plausibility.py` exists. The ADR's
measurements cover only those two public corpora; any other audio is unmeasured.

Privacy (ADR-011/012): fully offline; diarization labels are transient; voiceprint naming is
opt-in, consent-gated, on-device, and never auto-enrolls third parties. Cloud escalation is
designed but deferred (ADR-v2-126).

### `src/yazses/meeting/` (Meeting Mode, [ADR-v2-127](adr/adr-v2-127-live-meeting-mode.md), [ADR-v2-128](adr/adr-v2-128-meeting-minutes-generation.md))

Whole-meeting capture: the daemon keeps owning the microphone and forwards each chunk to one
`MeetingController`; the controller streams audio to disk, shows a rolling live transcript,
and at stop hands the recording to the same batch pipeline `yazses transcribe` uses
(`recimport/`, above). Every heavy backend (STT engine, diarizer, embedder, notes LLM, VAD,
clock, session) is injected, so the whole flow is unit-tested with fakes and no model.

| File | Role |
|---|---|
| `controller.py` | `MeetingController` — `feed()` per chunk, `tick()` for the watchdog, `stop_capture()`, `finalize()`, `status()` |
| `session.py` | `MeetingSession` + `WavFileSink` — streams 16-bit mono WAV to disk (bounded memory), injected clock, rolling live lines. Never transcribes |
| `segmenter.py` | `UtteranceSegmenter` — **pure** VAD state machine cutting continuous audio into utterances (hangover / min / max length) |
| `vad.py`, `silero_vad.py` | `build_is_silent()` picks the `is_silent` predicate: calibrated RMS gate by default, Silero only when selected **and** its optional `silero` extra loads; otherwise falls back, never breaks capture |
| `finalize.py` | `finalize_meeting()` — delegates to `recimport.pipeline.transcribe_file` (no duplicated diarization/alignment/naming), then quality check, then optional minutes |
| `quality.py` | Pure decode-collapse detector (`assess`, `warning`): repetition-loop and live-vs-batch disagreement verdicts. Stdlib only |
| `notes.py` | Local-LLM minutes by turn-aware map-reduce; dormant (returns `None`) with no LLM configured |
| `stall.py` | Pure policy for the "meeting is not hearing audio" notice: after `STALL_NOTIFY_S`, once per stall, re-armed when audio resumes |
| `store.py` | Per-meeting folder I/O (`meeting.json`, `transcript.json`, `live.jsonl`, rendered outputs, `attempts/`), `relabel` (re-render, never re-diarize), capture/quality summaries |
| `recover.py` | Retry of a post-pass that never completed; refuses a finished meeting unless forced or its quality check failed |
| `lock.py` | `MeetingLock` / `is_busy` — one owner per meeting folder, over `system/single_instance.SingleInstanceLock` |
| `participants.py` | Opt-in enrolment of a named speaker cluster as an encrypted voiceprint (needs `retain_audio`) |

Invariants (read from the code at the cited places):

- **The audio callback never blocks on a model.** `feed()` only appends to the WAV sink and
  queues a finished utterance; transcription runs on the `meeting-live` worker thread
  (`controller.py::_live_loop`), drained and joined at `stop_capture()`.
- **The cap is owned by the controller, not the recorder**, so audio up to the cap is
  finalized rather than dropped. `on_auto_stop` fires at most once (`_auto_lock`,
  `_check_auto_stop`) and the real stop is deferred to a worker, so the mic stream is never
  stopped from its own callback. `tick()` re-checks the cap because a lost input device means
  `feed()` is never called again.
- **The live transcript is rendered before the batch pass** (`controller.py::finalize` calls
  `store.write_live_transcript` first), so it survives a post-pass that raises.
- **The transcript is never sacrificed to the notes.** `finalize_meeting` wraps minutes
  generation in a broad guard, and skips the notes pass for silent / no-speech audio and for
  `degenerate` / `thin` transcripts, so no invented minutes are written over a bad decode.
- **The recording is kept whenever it is the only way to a better transcript**:
  `audio_kept = retain_audio or quality.suspect or capture_gap > 0 or audio_write_failed or diarization_error`
  (`controller.py::finalize`).
- **A failed audio write is counted, not raised** (`session.py::MeetingSession.append_chunk`):
  the live transcript keeps receiving audio, and the loss reaches `meeting.json`, the
  summary, `meeting status` and the finishing notification.
- **A stored transcript is replaced whole.** Rendered outputs, `meeting.json`, `quality.json`,
  `summary.md` and `notes.md` go through `system/private_files.replace_private_text`
  (temporary file, fsync, rename), so a full disk or a crash leaves the previous version.
  `relabel` and `meeting notes` first copy what they replace into `attempts/`.
- **Recovery never opens a `MeetingSession`** (its constructor truncates `audio.wav`) and never
  deletes the recording; a previous result moves to `attempts/` instead of being overwritten
  (`recover.py` module docstring, `store.archive_outputs`). The move happens only after the
  new decode succeeded, and is undone if the new outputs cannot be written.
- **One owner per meeting folder** (`lock.py`). The daemon takes the lock when it creates
  the folder and releases it when the post-pass has ended, successfully or not
  (`core/daemon.py::_handle_meeting_start`, `_handle_meeting_stop`); `meeting recover`,
  `relabel` and `notes` hold it from their first check to their last write, and
  `meeting summary` writes only while holding it (`cli.py::_locked_meeting`). The `store`
  and `recover` functions do not lock: a new caller that writes must. It is an OS file lock
  on `<meeting>/.lock`, released by the kernel when its holder dies, so it cannot go stale;
  the file is never deleted. A filesystem without file locks degrades to unlocked with a
  warning. `list_meetings` marks a held, unfinished meeting `busy` instead of `recoverable`.
- **One folder per meeting**: `store.reserve_meeting` creates the folder exclusively and
  moves to the next free second when the `%Y%m%d-%H%M%S` id is taken.
- **Biometrics stay local**: participant voiceprints are stored only encrypted with the
  machine-bound key and enrolled only by explicit user action (ADR-011/012).

IPC methods for this package are listed in the table under *IPC methods* below.

### `src/yazses/packs/` (ADR-028 — feature add-on packs for frozen installs)

Windows installer build only (Phase 1). A heavy feature's libraries arrive as a `.yazpack`
built by the same release job as the installer and pinned to that exact base build; the
index of every pack's SHA-256 is built into the installed app. **Invariant: no stale pack is
ever loaded** — a pack mounts only into the base whose `base_build_id` it names, never into
an elevated process, and never with `YAZSES_NO_PACKS=1`. Nothing under `packs/` reads
`sys.platform`; the OS facts come from `PackRuntime` (`platform/base.py`,
`platform/windows/packs.py`). **Invariant: a pack never brings its own copy of a library
the base already loads** — a DLL the build dropped is named in `pack.json`'s
`bind_to_base`, and the pack runs only against the base's own file of that name, loaded
by absolute path from the frozen app's folder before the pack's first module, at a version
no lower than `bind_min_versions`; otherwise it is refused with a reason. The loader is
never asked to *search* for that name.

| File | Role |
|---|---|
| `manifest.py` | Pure. Parses the index, `pack.json`, `RECORD.json`; `ManifestError` with a user sentence |
| `abi.py` | Pure. `match()` → `ok` / `stale` (another build) / `refused` (same build, wrong field), one reason per field |
| `layout.py` | Pure. Paths below `data_dir/packs`, `b-<12hex>` build folders, the `MAX_PATH` budget |
| `archive.py` | Pure. Member checks before extraction (traversal, UNC, symlink, length, counts, ratio, case duplicates); `check_tree` against `RECORD.json` |
| `state.py` | Pure. Per-feature state for every surface (*waiting for add-on* never reads `on`); `state.json` |
| `policy.py` | Pure. Size ceiling, disk space, deadline, capability (`PACK_INSTALL_METHODS`), GC and rollback |
| `catalog.py` | Pure. `_FEATURE_DEPS` ↔ extras ↔ `packaging/packs/packs.toml` consistency |
| `context.py` | Reads only: the facts above for this process |
| `fetch.py` | **Egress (ADR-019 `FETCH_VIA`)**: the two release URLs, through ADR-027's `download_verified` |
| `install.py` | The transaction: lock → disk → download → extract → match → child-process probe → `os.replace` → `COMPLETE` |
| `mount.py` | `mount_at_startup()`, called by `packaging/windows/rthook_yazses_packs.py`; appends to `sys.path`, keeps DLL-directory handles, puts a first-use binder on `sys.meta_path` for a `bind_to_base` pack, never raises |
| `bind.py` | ADR-028 M1. Pure decisions (one base copy, or the only one inside a package folder named after the DLL, else refuse; version floor, nothing else of that name loaded) plus `bind_pack()` through `PackRuntime` and `FirstUseBinder`, which loads the base's DLL on the pack's first import, never at start-up. `OutOfProcessHost` is the typed, unbuilt ADR-028 §1 fallback |
| `probe.py` | `yazses packs probe`: binds `bind_to_base` first, imports `entry_modules`, re-checks the loaded modules; exit code names the Phase 0 risk that failed, and success names the DLL file and version that bound |
| `manage.py` | What the `yazses packs` commands and `features enable` do |
| `refetch.py` | ADR-028 Q3: the update question's add-ons line (`addons_for_update`), the consent file written once the update hand-off started, and on the new version's first start the one-time re-download through `manage.install` against the new build's own index; the old build is retired only after every new tree verified, and a start with nothing to download writes `started_ok` and retires it (`mark_first_start`) |

User-initiated only: the daemon, the update watcher and the runtime hook cannot reach
`fetch.py`, `install.py` or `manage.py` (`tests/test_egress_inventory.py`). `refetch.py` downloads only on a consent the user gave in the update
question, from a tray worker thread, at most once per consent; it has no downloader of
its own (`install`/`verify` are bound by `tray/app.py`, which the daemon cannot import).

**Build side** (`scripts/build-packs.py`, `packaging/packs/packs.toml`). The frozen base
is exactly the extras `packs.toml` decides `bundled` (`desktop`, `overlay`, and since
ADR-028 Q1 `parakeet` and `chinese`); `scripts/build-windows.ps1` syncs that set and
`build-packs.py validate` holds the two together. A bundled extra is never packed, and its
closure is subtracted from every pack. **Invariant: a pack never ships a DLL whose
basename the base also ships**, unless the bytes are identical (the pack's copy is
dropped) or the basename is on that pack's reviewed `bind_to_base` allow-list (every
pack copy is dropped, and `pack.json`'s `bind_to_base` tells the runtime to load the
base's copy first). The `diarization` pack binds `onnxruntime.dll` this way; any other
differing collision withholds the pack.

**Build-side invariant (ADR-028 Q7): no pack is published whose licences the build could
not classify.** `scripts/pack_licences.py` (pure, standard library only) classes every
distribution in a pack as permissive, LGPL, GPL or UNKNOWN; `scripts/build-packs.py`
withholds the pack on UNKNOWN, a missing licence file, a copyleft distribution with no
source URL, or GPL without a matching owner approval in
`packaging/packs/licence-approvals.toml`. A copyleft pack carries `LICENSES/SOURCE.md`.
The only stand-in for a missing licence file is a `[[licence_text]]` there: a committed
copy under `packaging/packs/licence-texts/`, pinned by SHA-256 and copied into
`LICENSES/<dist>/` only for the exact version, the declared licence, and a non-empty
`reviewed_by`; it never overrides a licence file the distribution ships. **An entry with
an empty `reviewed_by` honours nothing**, so a prepared entry cannot release a pack until
a person signs it. The runtime does not re-check licences.

### `src/yazses/commands/`

| File | Role |
|---|---|
| `grammar.py` | `classify(text, profile, slm_router=None, macro_table=None)` — Tier 0: user macros (whole-utterance exact match); Tier 1: 28+ regex rules → `CommandIntent`; optional Tier 2: SLMRouter fallback |
| `macros.py` | Say-Macro (spec-say-macro): `MacroTable`/`load_macros`/`expand`/`build_macro_table` — user-defined trigger→`text`/`snippet` expansions from `macros.toml`; `None` (dormant) unless `[macros] enabled` |
| `revise.py` | Mid-Thought Undo (spec-mid-thought-undo): `parse_revise` (whole-utterance "scratch that" family) + `DictationLedger` (LIFO of injected-burst char counts **and text** via `last_text()`/`replace_last()` — the latter feeds Punch-In); daemon backspaces the last burst |
| `slm_router.py` | `SLMRouter` — Tier 2 llama-cpp-python classifier (v0.4.0); disabled when `slm_model_path` unset; decodes under the `slm_schema` grammar when the binding has one |
| `slm_schema.py` | Pure. The Tier 2 output contract built from the English Tier 1 rule table, filtered by the `TIER2_ACTIONS` allow-list (22 actions, no keystroke actions such as `press_enter`): action table, JSON Schema, prompt catalogue, and `validate()`, which re-checks every decoded answer (known action, typed and bounded args, free text grounded in the utterance) |
| `lsp_context.py` | `LspContextProvider` — reads editor context via `EditorBridge` (NeovimBridge, NullBridge); 50 ms timeout. Used by `yazses jump` for its bridge; the daemon never constructs it |
| `dispatch.py` | Routes `DICTATE` to `inject()`, `MACRO` to expand-and-inject (+caret `Left`), all others to `inject_key_sequence()` via `DEFAULT_KEYMAP` (`ACTION_KEYS` + the `LEAD_KEYS` that open structured actions). An optional `keymap=` (an editor profile) overrides per action; an override of `None` raises `CommandRefused` before any key is sent, and nothing is typed |
| `profiles.py` | Editor command profiles (pure): built-in `jetbrains`/`sublime`/`vscode`/`default` key overrides, `match_app(app_class)` (exact `APP_IDENTIFIERS` — macOS bundle ids, Windows image names — then keywords), `ProfileRegistry.choose(app_class) -> ProfileChoice`, `load_profiles(CommandsConfig)`. **Wired** only when `[commands] editor_profiles`: `Daemon._build_command_profiles` builds the registry at start; `_command_keymap` reads the focused app at dispatch time through the platform's `FocusedAppProvider` (macOS, Windows) or else the text-target guard's detector (AT-SPI / X11 xdotool; none on Wayland-without-AT-SPI → default keys, reason logged once) and passes the profile to all three `cmd_dispatch` call sites |

### `src/yazses/remote/`

| File | Role |
|---|---|
| `forwarder.py` | `RemoteForwarder` — spawns `ssh -L` (local forward) and the remote agent, makes the per-session token, returns only once the agent reports it is listening, monitors the subprocess |
| `local_proxy.py` | `RemoteInjectorProxy` — `InjectorBackend` that sends JSON-RPC `inject`/`keys`/`backspaces` with the session token over TCP to localhost:9875; sends nothing once the tunnel is down |
| `agent.py` | `yazses-agent` entry point — asyncio TCP server on loopback; with `--token-stdin` it requires the token on every request and exits when stdin (the SSH session) closes |
| `inject.py` | `get_remote_injector()` — same probe as `inject/auto.py` but zero faster-whisper imports |

### `src/yazses/sendto/` (Send to, [ADR-031](adr/adr-031-send-to-prefill-handoff.md) — off by default)

Hands dictated text to a desktop AI client **pre-filled, never sent**: the Claude desktop
app (`claude`, `claude-code`) or the Codex app (`codex`) opens a new conversation with the
text in the prompt box, and the user presses Enter. Reached by the whole-utterance phrases
"send to Claude / Claude Code / Codex" in `daemon.py::_on_hold_end` (after "scratch that",
**before** the staged buffer, which would otherwise swallow the phrase), by the IPC method
`send_to`, and by `yazses send-to <client> [TEXT]`. Switched on by the registry slug
`sendto` (`yazses features enable sendto` writes `[sendto] enabled`).

| File | Role |
|---|---|
| `targets.py` | Pure. The **closed** target table (custom schemes only — no `https://`, nothing configurable), `parse_send_phrase` (anchored at both ends), hand-rolled percent-encoding pinned to `urllib.parse.quote` by the tests, `plan_handoff` (refuses over 14,000 characters or a 32,000-character URL, empty text, control characters, invalid Unicode — never truncates), and `choose_text` (the staged buffer when staged mode is on, else the last burst) |
| `validation.py` | Pure. ADR-031 §5's "never sent" record: `ROWS` (one row per real run — target, OS, client version, opener path, outcome, tester, evidence link; **empty**, nothing has been tried against a real client), `row_problems`, `submitted_targets` (a target seen to submit may not stay in `TARGETS`) and `verification_sentence`, which `system/features.py` puts on the `sendto` card. ADR-031's record table must match `ROWS` (`tests/test_sendto_validation_record.py`) |
| `handoff.py` | The opener seam (`Callable[[str], bool]`, injected) and `hand_off`. The default opener checks the scheme against the closed table, then calls `platform.get_url_opener().open_url(url)` — the platform `UrlOpener` seam — so this package spawns nothing and imports no network primitive itself. Logs the target and the length, never the text or the URL, including when the opener raises |

Invariants: the staged buffer is cleared only after a successful hand-off; the last burst
is kept in memory only while `[sendto] enabled` is on; the IPC method takes a target name
and no text, and explicit CLI text is handed off in the CLI's own process; the opener
never accepts a web scheme (the closed table, then the seam's own refusal). On Linux the
URL goes to the desktop portal's `OpenURI` over the session bus, so no argument list of
ours holds it; once the portal has it, an error, a cancelled chooser or no answer is a
failed hand-off and never a second attempt through `xdg-open`, which could open the client
twice. Only when no portal received it (no `jeepney`, no session bus, no portal service or
method), or once after the portal answered `Response` 2 (it did not open the client), is
it an `xdg-open` argument while it opens (visible through `/proc` to the user's
processes, and to other local users unless `/proc` has `hidepid=`). On every path it is
the client's argument if the hand-off starts it — the exposure ADR-031 §3 records. macOS
passes it in-process (`NSWorkspace`), Windows through `ShellExecuteW`.

### `src/yazses/mcp/` (MCP server, [ADR-020](adr/adr-020-agent-protocols.md), [ADR-032](adr/adr-032-mcp-discoverability.md) — off by default)

Lets another agent call YazSes. `yazses mcp-server` (`cli.py::mcp_server`) is not a service: an
MCP client spawns it as a child process and speaks newline-delimited JSON-RPC 2.0 over its
stdin/stdout. There is no port and no bind address; stdio, never HTTP, is the ADR-020 §2 decision.
**stdout carries the protocol and nothing else** (diagnostics go to stderr). The tools are
registered by `build_tools` in `mcp/server.py`; the server answers `initialize`, `tools/list`
and `tools/call` only.

| File | Role |
|---|---|
| `server.py` | The stdio loop (`serve`, streams injectable) and the two tools. `transcribe(path, diarize?)` is always offered: it decodes a file the caller already has through `recimport.pipeline.transcribe_file`, with `[recimport]` and `[stt]` settings (`stt/decoder_settings.py`), and touches no microphone, window or network. `ask_human(question, timeout_s)` is listed **only when `[mcp] ask_human = true`**; it holds no audio, and forwards to the daemon's `ask_human` IPC method (`caller="mcp"`). A refusal comes back as ordinary tool text; `IpcUnreachableError` becomes "YazSes is not running" |
| `protocol.py` | Pure request to response mapping with no I/O: hand-written rather than from an SDK ([ADR-016](adr/adr-016-dependency-budget.md)). A JSON-RPC error means the call itself was wrong; a tool that ran and failed returns a result with `isError` |
| `ask.py` | `AskHumanService`, the policy half of `ask_human`, with the speaker, listener, clock and hold probe injected. Raises `Refusal` (carrying `retry_after_s` and `deferred`) when disabled, empty, over budget or mid-hold; speaks `"<caller> asks: <question>"`; caps the wait at `MAX_TIMEOUT_S` = 120 s; charges the budget only after an answer is heard. It has no injector, so the answer goes back to the caller and is never typed into the focused window |
| `budget.py` | Pure. `InterruptBudget`, a sliding one-hour allowance (`[mcp] ask_human_per_hour`, default 3, shared by every caller; 0 means never). A hold in progress defers the question without charging a slot |

The daemon, not the MCP process, owns the microphone: `Daemon._handle_ask_human` and
`_ask_human_listener` (`core/daemon.py`) record one answer without going through the injector, use
the daemon's TTS backend to speak the question (without one, the call is refused), and end the
answer with the pure `endpoint/answer.py::AnswerEndpoint` once the user stops speaking (ADR-032 §3,
`[mcp] ask_human_end_silence_s` / `ask_human_no_speech_s`). ADR-032 §1's one-click `.mcpb` bundle
(`packaging/mcpb/`, built by `scripts/build-mcpb.py`) contains no YazSes; its launcher runs the
installed `yazses mcp-server`, trying `yazses-cli` second on Windows, where the `.exe` installer
puts only a `yazses.cmd` shim beside it on PATH.

Send to is **not** an MCP tool. It lives in `sendto/` (below) and is reached by phrase, by the IPC
method `send_to` and by `yazses send-to` ([ADR-031](adr/adr-031-send-to-prefill-handoff.md)).

### `src/yazses/audio/`

| File | Role |
|---|---|
| `recorder.py` | `AudioRecorder` — sounddevice → numpy buffer, max_seconds cap. An open stream is registered with `devices.hold_portaudio` until it is closed; the last of the three open attempts re-initialises PortAudio first when nothing else holds it. Invariant: every consumer receives audio at the requested rate; an input that refuses it is opened at a rate it accepts (`devices.open_at_supported_rate`, also used by `system/miclevel.record`) and converted by `resample.py` in the stream callback. `stop()` sets `stream_stalled` when a stream open for at least 1 s delivered no block |
| `devices.py` | Input enumeration, name pinning, the default-input readers, and the process-wide PortAudio guard. Invariant: `reinit_portaudio` runs under `portaudio_lock` (which also covers a stream open) and does nothing while any stream or playback holds PortAudio, so new code that opens a stream or calls `sd.play`/`sd.rec` registers with `hold_portaudio` or `portaudio_in_use` |
| `resample.py` | `StreamResampler` / `resample` — **pure** NumPy polyphase windowed-sinc rate conversion with an anti-alias low-pass; chunk-size independent |
| `vad.py` | `is_silent(audio)` — RMS-based silence gate (hardcoded threshold) |
| `vad_calibrated.py` | `is_silent_calibrated(audio, config)` — uses `config.vad_threshold` |
| `padding.py` | `PreSpeechRingBuffer` — fixed-capacity ring buffer, `prepend_padding(audio)` for voice-onset recovery |
| `device_monitor.py` | `SilentStreakTracker` and `DeviceMonitor` (the default-input watcher). Invariant: PortAudio is never re-initialised while dictation records or under an open stream. When a hands-free level stream (`LevelStreamOwner`) is open, the pure `plan_device_poll` picks a peek without re-init, or a cycle that closes the streams, re-inits and reopens them — deferred while a user is mid-gesture on a stream still delivering audio. A stream that will not reopen after a cycle is retried at the re-scan cadence and on a device change |

### `src/yazses/accessibility/`

| File | Role |
|---|---|
| `enroll.py` | `run_wizard()` — records 20 utterances, derives `vad_threshold` + `min_silence_ms`, writes config.toml |

### `src/yazses/learning/` (v0.5.0, ADR-012 — opt-in self-improvement loop)

Off by default. When `[learning] enabled = true`, the daemon writes one event per
hold-release (every text stage + optional audio, including discards) to a local
encrypted corpus, off the dictation hot path. `yazses tune` turns it into
reviewable config diffs.

| File | Role |
|---|---|
| `crypto.py` | Machine-bound AES-256-GCM key (`corpus.key`, `0600`, created atomically and never overwritten) + `Cipher` |
| `store.py` | Encrypted SQLite `events` + `clips/<id>.wav.enc`; CRUD, stats, `prune`, `forget`, `destroy`. A clip is found by file name under the store's own `clips/`, never by the absolute path stored in the row (the data directory moves, e.g. per snap revision); `forget` and retention also remove unreferenced clips in the deleted time range, under the write lock |
| `capture.py` | `CorpusWriter` background-thread writer (never blocks the pipeline); `build_writer()` returns `None` when disabled |
| `analysis.py` | `analyze()` → `Proposal`s (vocabulary / VAD / model / disfluency / few-shots); `retranscribe()`; TOML writers |
| `tuner.py` | `run_tune()` — propose → per-proposal approve → `apply` |

### `src/yazses/hotkeys/`

| File | Role |
|---|---|
| `hold_detector.py` | State machine: key-held-for-≥N-ms fires `on_hold_start(leaked_count)` / `on_hold_end()` |
| `callback_worker.py` | One thread that runs the hold callbacks off the OS keyboard listener (Windows hook, macOS event tap) |
| `toggle.py` | Pure press-to-start / press-to-stop latch for `[hotkey] mode = "toggle"` (#869). With it on, the daemon wires the dictation backend to `_on_toggle_press` / `_on_toggle_release`, which call the ordinary hold handlers; a release never ends anything, and a watcher thread ends a latched recording at `[audio] max_record_seconds` |

**Optional dedicated command key.** When `[hotkey] command_key` is set (≠ the dictation
key), the daemon builds a *second* hotkey backend (`_make_command_hotkey`) and runs it in
a background thread; the dictation key keeps the main thread. Holding the command key sets
a per-burst `_command_mode` flag (`_on_command_hold_start`), which `_on_hold_end` consumes:
the utterance is always parsed as a command and **never typed as literal text** — an
unmatched phrase is discarded (`discard_reason="command_unmatched"`). Live streaming is
suppressed in command mode so command words are never partially injected.

### `src/yazses/ipc/`

| File | Role |
|---|---|
| `protocol.py` | Minimal JSON-RPC 2.0 over newline-delimited JSON |
| `server.py` | `register(method, fn)` + `serve_in_thread()` |
| `client.py` | `call(method, **params)` + `is_reachable()` |
| `ownership.py` | Unix only: whose socket directory and peer are trusted (current user, root; as root also `SUDO_UID` and the owner of `HOME`) |

Trust boundary: only the user who runs the daemon may connect (an elevated daemon on
Windows: Administrators). The Unix socket is created `0600`. Server and client refuse a
socket whose directory, or the one above it, is another user's (or is world-writable
without the sticky bit; the server tightens its own), and on Linux the client checks
`SO_PEERCRED` before it writes. The Windows named pipe
(`platform/windows/ipc.py`) grants its own owner and nobody else, and is **never opened
without that descriptor**; it refuses remote clients and claims its name with
`FILE_FLAG_FIRST_PIPE_INSTANCE`. A pipe name is not a permission, so the client also checks
the pipe object's owner **before it writes** and connects at identification level only.
Both servers bound what a connection can hold: 1 MB per request, 10 s to send it, and 64
connections at once. On Windows a client that finds every instance taken waits for one
within its own time limit.

### `src/yazses/postprocess/`

| File | Role |
|---|---|
| `cleaner.py` | `clean_text(text)` — strips Whisper artefacts (hallucinated prompts, leading/trailing noise) |
| `spacing.py` | `continuation_prefix(text, had_recent_injection, previous_tail)` — returns the separating space prepended before a dictation that continues a recent hold-to-talk burst, suppressed before closing punctuation and where `cjk.needs_space` says an unspaced script takes none. Prevents successive bursts gluing together (`...togetherI mean`). Window-gated by `[injection] continuation_window_ms` in `core/daemon.py`. |
| `cjk.py` | Pure, stdlib only (#501). The one rule for unspaced scripts: `needs_space`/`join_pieces` (seams), `display_width`, `break_units`/`render_units` (line breaks, Punch-In spans), `glue_word_tokens`, and `count_words` (the count shown in "N words" messages). Invariant: **text with no CJK character behaves as the whitespace-only code did.** A new stage that joins, splits or counts transcript text goes through it. |
| `llm_cleanup.py` | `LlmCleaner` / `build_cleaner()` — optional offline LLM reformatting of dictation (ADR-013); dormant unless `[filters.disfluency] llm_enabled`. Length-ratio + token-preservation guards reject unsafe rewrites. |
| `prosody.py` | Prosody Ink (spec-prosody-ink): `format_prosody` formatter + `annotate(text, audio, sr, words, config)` — **wired** into `_on_hold_end` (batch dictation only): pause->paragraph (no dep) + emphasis->bold via `_prominence_scores` (needs `parselmouth`; degrades to pause-only when absent). `[prosody]` off by default. Pitch->question excluded as unreliable. Text holding CJK is returned untouched (word timings are not whitespace tokens), as `prosodypunct/apply.py` also does. |
| `output_profile.py` | Language output profiles (FA-01, #509; design PR #483, merged 2026-09-23): `profile_for(stt.language)` -> `PassThroughProfile` (every language by default, builds no normaliser) or `PersianProfile` (`fa`, delegates to the opt-in `persian_text` gate). Keyed by the **STT** language, never the UI locale. Consumed at the one seam `stt/factory.py::_with_persian_normaliser`; shaped like `han_script.build_han_normaliser` so Chinese script normalisation can migrate in later (not moved yet). |
| `punch_in.py` | Punch-In (spec-punch-in): `propose_corrections` + `apply_top_candidate(buffer, respoken)` — difflib alignment -> corrected full burst. **Wired** via `daemon._apply_punch_in`/`_handle_punch_in` + `yazses punch-in` CLI (record respeak -> align -> backspace + retype; `--dry-run`/`--choose N`). Spans are `cjk.break_units`, so inside Chinese or Japanese they are characters. `[punch_in]` off by default |

### `src/yazses/language/` (language profiles, ADR-v2-140, #497)

A profile (`en`, `zh-CN`/`zh-Hans`, `zh-TW`/`zh-Hant`) is a **preset over canonical config**, never a stored
`active_profile`. `zh-HK` and Cantonese requests are refused, not aliased. Importing the package loads no model,
OpenCC, Qt or Mandarin grammar module.

| File | Role |
|---|---|
| `profiles.py` | The P1 profile table and alias resolution (pure) |
| `plan.py` | `resolve_profile(...) -> LanguagePlan` — the minimal `[stt]` mutations (engine, model, language, chinese_script), preserve-first or `recommended`, plus the command grammar before/after and warnings (pure) |
| `capability.py` | **Language/model compatibility table** (#515). Pure data: for every checkpoint YazSes knows by name (the faster-whisper names are exactly `stt/download.WHISPER_MODELS`; Parakeet v2/v3; Moonshine tiny/base), the language codes it transcribes plus a cited source URL and quoted evidence. A row without a source is marked `verified=False` and never refuses anything. `check(engine, model, language)` resolves the checkpoint that would actually load (an unknown engine is faster-whisper; Parakeet/Moonshine ignore a Whisper name) and answers `supported` / `unsupported` / `unknown`. That one answer is used by `stt/download.language_model_problem` (and so Settings and `yazses language set`), by `configcheck.language_pairing_problems`, by `stt/factory.refuse_unsupported_language` and by doctor's **Speech language** row. Tests hold the table equal to `WHISPER_MODELS`, faster-whisper's language codes and the engines' `DEFAULT_MODEL`s |
| `status.py` | `derive_status(cfg)` — profile match, coherence problems, and the Tier-1 command grammar resolved by `commands/grammars/registry.resolve_command_language`, the resolver the daemon calls. An explicit `[commands] language` that contradicts speech is a *warning*, not incoherence (pure) |
| `service.py` | The one side-effect ordering shared by CLI and Settings: stable snapshot -> resolve -> prerequisite preflight -> optional install/download -> `system/configedit.set_config_keys_atomic`. Its `validate` hook (`committed_candidate_validator`) re-reads the temporary candidate **through `load_config_checked`** and refuses the replace unless `[stt]` is exactly the plan, no other section changed, and the result derives as the requested profile |
| `settingsui/language_view.py` | The Settings row as a Qt-free view-model: profile choices from the registry, staged-change hint and the download/install question, all rendered from the same `PreparedLanguageChange` the CLI previews |

Invariant: a high-level switch is all-or-nothing. Speech language, model compatibility, Han-script output and
(with `[commands] language = "auto"`) the command grammar move in one atomic write, or the original file stays
byte-for-byte. Injection keys are not owned by a profile: the injector receives Unicode text either way (target
architecture §12). `yazses doctor`, `yazses language status` and Settings read the same `derive_status`.

Invariant (#515): a `[stt] language` that the resolved engine/model cannot transcribe, according to a *cited*
`capability.py` row, is never decoded. The config loader reports it (`ConfigProblem.refused`), Settings refuses
to write it, and `stt/factory.py` raises `LanguageUnsupportedError` before any model loads. That error subclasses
`ModelUnavailableError`, so the daemon holds in ERROR state with a toast. It is the one exception to the factory's
fall-back-and-stay-up rule, because every fallback ends on an English-only checkpoint. An `unknown` verdict (custom
checkpoint) is only reported.

### `src/yazses/tts/`

Read-Back Loop (spec-read-back-loop): offline TTS that speaks the transcript back. Permissive engines only (Kokoro Apache-2.0 default). All deps in the optional `tts` extra, imported only when `[tts] enabled`.

| File | Role |
|---|---|
| `base.py` | `TtsBackend` Protocol (`name`/`synthesize`/`speak`/`cancel`) — no third-party import, always importable |
| `chunking.py` | `sentence_chunks(text)` — regex sentence split so audio streams sentence-by-sentence (optimise time-to-first-audio, not full RTF) |
| `kokoro.py` | `KokoroTtsBackend` — Kokoro-82M int8 ONNX via `kokoro-onnx`, plays each chunk through `sounddevice`; barge-in `cancel()`. A missing voice is fetched through `models.registry.ensure_model` (policy `auto`) |
| `null.py` | `NullTtsBackend` — silent no-op used when the engine import/model is unavailable |
| `factory.py` | `build_tts(cfg.tts)` — `None` when dormant, `NullTtsBackend` when enabled-but-unavailable (degrade, never crash) |

Wired in `core/daemon.py`: built at startup; after a **dictation** injection, `_maybe_read_back` truncates to `max_readback_chars` and `_speak_readback` enters the `READBACK` state and speaks on a background thread. Commands are never read back. `yazses say` / `readback_speak` IPC speak on demand. `status` exposes `read_back` + `tts_backend`.

**Interruptible Proofreading** (`src/yazses/proofback/`, ADR-v2-108, `[proofback]` off, experimental): `timeline.py` turns the backend's optional playback listener (`KokoroTtsBackend.set_playback_listener`) into a per-word timeline; `bargein.py` (pure, clock-injected) decides whether a hold during `READBACK` of a dictated burst is a barge-in, which word it hit, and the replacement span — always from that word to the end of the burst, so the edit is backspaces from the end (never a caret move). `_on_hold_start` arms it, `_on_hold_end` takes it for exactly the next burst, and `_proofback_prepare` erases the span and rewrites the ledger/`[timeline]` record; any refusal types the burst as ordinary dictation.

### v2 perceptual & personalization layer (off by default; `design/v2-cognitive-layer/`)

Four advanced features. Each follows the optional-extra + dormant-factory pattern; the dependency-free cores are fully tested, the model/sensor/training parts are behind extras and gated.

| Module | Role |
|---|---|
| `src/yazses/voiceprint/` | **Shared** speaker enrollment. `embedding.py` (cosine + `is_target_frame`), `base.py` (`SpeakerEmbedder` Protocol), `ecapa.py` (speechbrain ECAPA, `voiceprint` extra), `factory.py` (`build_embedder` dormant→None), `enroll.py` (`yazses enroll-voice`), `store.py` (encrypted save/load, ADR-012). |
| `src/yazses/personalize/` | **Voiceprint Mind** (spec-voiceprint-mind). `prompt_builder.py` — `mine_terms` + `build_prompt` compose a biased `initial_prompt`. P1 wired via `daemon._effective_initial_prompt` (`[personalize]`, `YAZSES_VOCABULARY`). P2 LoRA pipeline gated. |
| `src/yazses/audio/personal_vad.py` | **Cocktail Filter** (spec-cocktail-filter). `gate()` drops non-target-speaker frames; wired via `daemon._maybe_cocktail_gate` before STT (`[cocktail]`, needs an enrolled voiceprint). |
| `src/yazses/gaze/` | **Glance-Type** (spec-glance-type) look-to-pane. `calibrate.py` (least-squares gaze→screen), `zones.py` (`grid_zone`/`window_at_point`/`resolve_window`), `l2cs.py` (L2CS-Net backend, manual-install), `factory.py`. `yazses gaze calibrate`, `status`, `rollback`, `measure`. Glance-Type leases the shared perception source (#396) when `[perception]` is on and both camera indexes match; otherwise it keeps its own capture. A gaze backend with its own capture stays off a camera another feature owns (asked at each use, so `camera use` is covered). `clicks.py`/`association.py`/`capture.py` collect timestamped click+gaze pairs behind a `ClickObserver` protocol (#397), from a gaze ring bounded in count and age that is dropped when the ADR-v2-149 context fingerprint changes (`ThrottledFingerprint`, read on a click, at most once a second); `refine.py` applies an implicit refinement only when the held-out error beats the explicit baseline (the verdict is the pure `decide_promotion`, the split the pure `routes_to_holdout`), writes atomically and keeps the previous file for `gaze rollback` (#398); `refine_runtime.py` owns the opt-in `[gaze_refine]` lifecycle. `Platform.click_observer_factory` is set on Linux X11 (`platform/linux/click_observer_x11.py`, #607: XInput2 `XI_RawButtonPress` on the root window, no grab, `QueryPointer` for the position, `time.monotonic` stamps, buttons 1–3 only, awaiting a real-desktop smoke report), on Windows (`platform/windows/click_observer.py`, `WH_MOUSE_LL`; producer smoke-tested once) and on macOS (`platform/macos/click_observer.py`, listen-only event tap; never run on a Mac), and `None` on Wayland; the daemon's `status` carries a `gaze_refine` block (active, reason, click/pair counts only) so `doctor` and `gaze status` name a hook that failed to start; where it is `None` the platform may state why in `Platform.click_observer_unavailable_reason` (Wayland: no global click stream), and the refiner is dormant with that reason logged and shown by `yazses doctor`. `yazses gaze measure` writes the eyeeval envelope with derived metrics only (#399). `topology.py` — pure, stdlib-only display model for ADR-v2-149 (#415): one named canonical space (`desktop-logical-px`: the platform's own virtual-desktop coordinates, the X11 framebuffer today, never re-origined), `Display`/`DisplayTopology` with explicit HiDPI scale, a virtual-desktop `origin` that may be negative, the only canonical↔physical↔desktop-relative conversions (a point between monitors converts to `None`), the context fingerprint, `check_context` (VALID / UNVERIFIED / STALE; any determinable difference is stale) and `SessionTopologyGuard`, which suspends routing when the layout changes mid-session until a recalibration accepts it. `display.py` is its backend half (the `DisplayTopologyProvider` Protocol and the `xrandr` reader, X11 only). `store.py` persists the map with its context and refuses damage: a non-finite or coerced map is no map, a `version` that is not a positive integer is a damaged file (a newer-schema file routes but is never re-encoded by a promotion), and a context that fails the strict rebuild or no longer hashes to its stored fingerprint is a damaged binding, never VALID. `camera_binding.py` — pure (#924): which camera a calibration belongs to (a hashed identity of the physical device wherever cameras can be listed without opening them, else the index) and whether the live one is it. The daemon re-selects it before every reopen (`CameraSwitch.set_before_open`, which also follows a saved or chosen camera to its new index, except where nothing is moved: at an uncover and at an idle probe beside a cover. On Linux a replug during a cover then reopens nothing on an index that holds another camera than it did, see the `perception/` row; on macOS, Windows and the BSDs, where cameras cannot be listed without opening them, the face switch may still reopen at its old index, possibly on another camera), and on Linux each routed gaze sample re-reads the non-opening listing, so a camera swapped by a replug or a backend's own reopen fails closed; while it is not the calibrated camera, routing and refinement pause, an own-capture backend releases its device (`release_camera`) and the stored map is left alone. A `dev:` calibration is refused on another camera even when the layout check can only say "unverified", and waits when nothing is saved and no camera is listed at its index. An index-only calibration is trusted for a saved camera at that index with a standing note, until `camera use --save` writes `gaze_calibration.camera-unknown`, which stays through refinement and rollback until `save_calibration` removes it. `grounded.py` — the optional semantic-grounding seam (ADR-v2-151 P2): `GazeGrounder` turns one confident, gaze-routed sample into a `TargetSnapshot`, asks an **injected** `SemanticSource` what is under it and hands the resolver's tri-state answer back; `refine()` collapses that to `RefinedTarget`, whose `window_id` is always the route decision's and whose `entity_id` is filled only for a `GROUNDED` result that is not a window-geometry fallback (`source` carries the provenance, so `is_exact` is never true for the window's own rectangle); `GazeGrounder(region_px=...)` is the opt-in way to state the sensor's uncertainty as a region instead of asserting a precise point (no default is chosen — that size is a measurement). `GazeTargeter(grounder=...)` is the whole injection point and defaults to `None`, so with no grounder — every install today — the routing path is unchanged; a source that raises costs one warning per failure streak and the window-level target. |
| `src/yazses/perception/` | **Shared camera perception** (ADR-v2-145, spec-eye-shared-perception). `signals.py` — frozen value types (`GazeSignal`, `HeadPoseSignal`, `FaceSignal`, `PerceptionSample`) plus the `FacePerceptionSource` Protocol, so gaze, head pose and face switches consume one webcam's derived numbers instead of each opening their own. Pure and dependency-free: no cv2/mediapipe, no thread, no frame-shaped field; a missing channel is `None`, never a zero. `source.py` — `SharedPerceptionSource` is the one camera owner: consumers take a `PerceptionLease`, the first lease opens the camera and the model once, the last release closes both, `status()` reports state/backend/consumers/open-count for `doctor`, and a camera failure is contained rather than raised at the feature. A contained failure carries a `failure_kind` from `FAILURE_KINDS` (`camera`, `dependency`, `model`, `processing`) because the camera and the face model are opened in two separate attempts: a model download refused by a firewall is not reported as a camera that would not open (#416). A `FAILED` source is never reopened by itself or by a new consumer; only `resume()` (`yazses camera on`) retries it (#922). Capture and processor are injected seams (`FrameCapture`, `FrameProcessor`), so the lifecycle and its tests need no webcam; the capture loop runs on a daemon thread by default and the driver is injectable too. `factory.py` — `build_perception_source` returns `None` when `[perception]` is off, which is the shipped state. Frames live only inside one observation (ADR-011). The MediaPipe adapter derives gaze, head pose and blendshapes from one FaceLandmarker result (#395); a missing transform or blendshape disables only that channel. Leased today by Glance-Type gaze, the Head-Pointer and the face switch; the face switch leases it only when `[facegesture] camera_index` equals `[perception] camera_index` (`facegesture/shared.py`, wired in `core/daemon.py`), and otherwise opens its own capture. **Saved camera** (#924): `saved.py` (pure, listing injected) looks `[camera] device` up before any camera feature is built, using only the sysfs listing that opens no device (`devices.list_without_opening`); missing or ambiguous falls back to the configured index with a note, and where there is no sysfs the saved index applies. **Covered camera** (#923, `[camera] cover_detection`, off by default): `cover.py` (pure) reduces a frame to mean luminance and its spread and calls it covered only when both stay low without a gap for several seconds (thresholds provisional, not measured across webcams); `coverwatch.py` combines that with the platform's `CameraCoverSignal` and drives `CameraSwitch.cover`/`uncover`, which release and resume only the owners of that camera index. Frames reach it through `SharedPerceptionSource.set_frame_observer` and the face switch's own-capture tap, on capture threads that only measure; the switch is driven from the watch's own thread, because releasing a camera joins the loop that delivered the frame. A covered camera is re-checked by `camera.probe_camera_cover` after 5 s, doubling to every 30 s, never while the hardware signal says closed. Invariants: the user's switch wins (while off nothing is measured or probed; `on`/`off`/`use` forget the verdict and `camera off` waits for a probe to let go); a covered camera suppresses hands-free inputs through the existing stale-signal watchdog, never by pausing or re-arming the gate. A feature that reads one frame per hold (gaze on its own camera, `set_frame_observer` on both gaze backends through `GazeTargeter`) cannot build a run of frames: `CoverWatch.observe_sparse` adds its blank frames up without the gap rule, releases the camera for a check (`CameraSwitch.cover(confirmed=False)`, not reported as covered) and confirms only if an immediate probe also sees a blank picture (`PROBE_BLANK`; `unclear` or no frame gives it straight back, and the next check then needs a longer run, `cover.sparse_detector`: frames and seconds grow with the probe schedule to its cap, until a picture arrives or the user switches). When gaze lets go of a camera that is not the calibrated one, its uncounted run goes with it (`GazeTargeter.set_frame_observer(observer, discard)`, `CoverWatch.discard_sparse`), so that camera is not checked on frames read before the swap. After `UNREADABLE_AFTER` probes in a row with no frame a covered camera is also marked unreadable (`CameraSwitch.set_unreadable`) and reported as one that cannot be checked; probing continues with the same backoff on the same index. A cover stays with its camera (#924): the daemon gives the switch an identity lookup (`set_identity`, `gaze/camera_binding.listed_camera` over the listing that opens nothing), every `cover` remembers who was listed at each owner's index, and while `CameraSwitch.same_camera` finds another camera or none there, the index is not probed, its signal is not read (reading it opens the device node), a reading it was swapped under is dropped, a probe it was swapped under counts as no frame (a gaze check overtaken that way is confirmed covered), `uncover` refuses, and `prepare_probe` beside a cover refuses that index. The camera is never followed to another index; a user transition forgets what was remembered. Where nobody could be named when the cover began (no listing, not listed, lookup failed) the index decides. **Withheld owners** (#1017): `CameraSwitch.withhold`/`restore` release named owners for `handsfree pause` with the global stop off, a third reason beside OFF and a cover; an owner holds its camera only while the switch is ON, its camera is not covered and it is not withheld, so `camera on`, `use`, an uncover, a retry and an idle probe leave a withheld owner released, and `restore` reopens it only while ON and uncovered. |
| `src/yazses/headpointer/` | **Head-Pointer** (ADR-v2-052). `pointer.py` — the pure `pose_to_cursor` math and `DwellClicker`. `controller.py` — the pure state machine over them: neutral centre and `recenter`, pause, clutch, signal-loss freeze (never replays the last delta), no click on startup or recovery, dwell armed only after real movement and independently disableable. `runtime.py` — leases the shared perception source and drives a `PointerSink`; it accumulates sub-unit motion itself because the X11 sink carries no remainder. Honours `handsfree.safety` (global pause/kill, stale-signal watchdog). Opt-in `[headpointer]`; enabling it implies the shared source. Dwell is refused unless the overlay can show its progress ring. `yazses headpointer status\|recenter\|pause\|resume\|clutch\|dwell`. The Linux pointer factory is X11-only; native Wayland has none until the portal sink is selected. Motion is **per second**: gains are units per second per radian, integrated over the real gap between accepted samples (clamped by `max_dt_s`, so a stall is one bounded step), with per-axis and overall speed caps that cannot be disabled (`max_speed_x`/`_y`/`_overall`); `pointer.limit_velocity`/`elapsed_s` are the pure helpers. Dwell is **real time** too: `[headpointer] dwell_ms` is summed from the gaps between accepted samples that stayed inside the radius (`DwellClicker.update(x, y, ts)`), and a gap longer than `max_dt_s` restarts the dwell instead of counting; the old frame-counted `dwell_hold_frames` is read as frames at a nominal 30 fps. `freshness_ms` is bounded (`(0, 60000]`, otherwise repaired to the default and reported) via `effective_freshness_s`. All magnitudes are provisional. On native Wayland the pointer is the deferred portal sink (`inject/portal.py`) on the keyboard injector's own session. |
| `src/yazses/facegesture/` | **Face-gesture switch** (ADR-v2-135, ADR-v2-147). `detector.py` — `GestureSwitch` with separate hold/release thresholds, debounce, refractory window, an optional per-user neutral baseline and a confidence floor that is a distinct input; `gesture_reading()` turns a shared-perception `FaceSignal` into a reading (NaN, stale or missing channel = no reading, a release candidate). `calibration.py` — baseline capture and JSON persistence of derived numbers only (`yazses facegesture calibrate\|reset`). `switches.py` — `SwitchIntent`, `parse_bindings`, `SwitchMapper`: `backend.py` emits intents only, hold-to-talk is one binding among several, an unmapped gesture reaches no daemon action (a test forbids `facegesture/*.py` importing the daemon, injector, commands or pointer). `actions.py` — the pure decisions behind `select` / `confirm` / `cancel` (`select_refusal`, `SelectLimiter`, `perform_select`, `resolve_confirmation`, `SwitchOutcomeLog`): `select` is one left click through the Head-Pointer's own sink (`HeadPointerController.commit_click`), only when it is running, tracking, unpaused, unclutched and the hands-free gate is open, rate-limited to one per `SELECT_MIN_INTERVAL_S` (provisional); `confirm` / `cancel` answer the daemon's existing `ConfirmGate` hold and are a no-op when nothing is pending. Every outcome (done / refused with a reason / no-op) is kept and shown by `yazses facegesture status` and the hands-free state; the daemon's handlers (`_switch_select`, `_switch_confirm`, `_switch_cancel`) are glue only. `pause_pointer` pauses the global gate when `[handsfree_safety]` is on, otherwise a running Head-Pointer only (`_switch_pause_pointer`, as a chord does), otherwise it runs `handsfree pause` on a thread of its own (`_switch_pause_all`, #1017), which stops the face switch itself, gaze and the microphone inputs; it is wired in every configuration; the two holds enter through the hotkey's own `_on_hold_start` / `_on_command_hold_start`, so the cmdsafety confirmation still applies to a command made with a face. The landmarker reports no per-frame confidence, so a floor above 0.5 blocks every frame on the backend's own camera path. `levels.py` — the pure *active-level* capture (`calibrate --active --talk`): derives hold/release between the user's rest and active levels, keeps hold above a recorded speech peak, and returns a specific reason instead of thresholds for every degenerate case (opt-in `use_active_levels`). `camera_lease.py` — the pure idle/probe policy behind opt-in `[facegesture] release_when_idle` (#922): `CameraLeasePolicy` takes the clock as an argument and decides only when the backend's own camera is handed back (no face for `idle_timeout_s`) and when to probe it again (every `PROBE_INTERVAL_S`, kept only if a face shows in the `PROBE_WINDOW_S` window; both provisional). It has three states (held, idle, suspended) and is suspended by the user's `camera off`, a covered or lost camera, so an idle probe never reopens a camera another owner released; the backend does the open and release and starts no thread. Before a probe opens, the backend asks the check wired by the daemon (`set_before_probe`, `CameraSwitch.prepare_probe`), which runs the same lookup as `camera on` on the capture thread (#924): it holds the switch's transition lock without ever waiting for it (a transition may be waiting for that thread; the probe is then skipped, and the wake-up of a user's resume arriving as the timer expires is kept, so it is still answered), moves the other owners if the saved or chosen camera moved (or, when it is missing, if their indexes differ: all go to gaze's index, else the lowest, which can move the face switch itself, as on `camera on`), only points the face switch itself, moves nothing while a camera is released for a cover, does not repeat the missing-camera warning or renew the gaze token when nothing differs, and is refused after `end_probes` at daemon shutdown; a check that outlives that bounded wait starts no further move of an owner. Own-capture path only; the shared source is unchanged. The backend leases the shared camera when `[perception]` is on and the camera indexes match. |
| `src/yazses/gesture/` | **Gesture Chords from sensor tokens** (WIRE-GESTURE-001, #408). Pure: `chords.py` (the resolver), `headmotion.py` (nod / shake / tilt from `HeadPoseSignal` over a window; stale or non-finite pose yields no token), `engine.py` (`ChordEngine`, which freezes the Head-Pointer through its public clutch from the first disturbed frame until 300 ms after, names the camera frame that began the freeze so the clutch can take back the controller's own step for that frame (`since_s`/`max_rewind_s`, never past `REWIND_LIMIT_S`; face tokens only), and makes the `hold` token itself from the clock the caller passes in: the held tokens, unchanged for `hold_s`), `sensors.py` (face tokens through the face switch's own `GestureSwitch`). `runtime.py` leases the shared camera. A chord may name only `pause_pointer`, `recenter` or `command:<phrase>`; an unmapped token and any action under a global pause reach nothing; non-reversible actions are refused. |
| `src/yazses/eyeeval/switch_replay.py` | **False-activation replay** (#409). Pure replay of numeric face-switch traces (`switch_trace.py` is the versioned document + validator, structurally no place for frames) reporting phantom actions per non-deliberate hour with an exact Poisson upper bound, recall, latency and chatter, plus a threshold sweep. Refuses empty input; a zero denominator is a missing marker, never 0.0. The activation policy is injected (`Detector`: a name plus a factory, default the shipped `GestureSwitch` built as the backend builds it), so a candidate detector is scored over the same traces by the same rules. |
| `src/yazses/grounding/` | **Grounded target resolution** (ADR-v2-151, spec-eye-grounded-targets). `contracts.py` — frozen vocabulary (`TargetSnapshot`, `SemanticCandidate`, `IntentHint`, tri-state `GroundingResult`, the `SemanticSource` Protocol) with no thresholds in it; `resolver.py` — the deterministic `TargetResolver` that enforces the spatial envelope, lets an intent hint *filter* what survived it, ranks lexicographically (focus > source > containment > geometry) and abstains when nothing separates the winner from a runner-up. Pure: no pyatspi/AX/UIA, no screen capture, no clock, no randomness; every number is a field on `ResolutionPolicy` and none of the defaults is measured. Turns a coarse pointing region into one exact control so webcam gaze does not have to pretend to be pixel-precise. `trace.py` — a versioned, privacy-safe trace document (target + candidates + intent hint + ground-truth entity id, and structurally nowhere to put a screenshot or a window title) with a pure validator; `replay.py` — the P4 evaluation harness that replays those cases through the same resolver under a `window_only` and a `semantic_grounding` strategy and reports grounded-correct/wrong, ambiguity, abstention, the target-source vs semantic-source split and the candidate-count distribution around an intent hint. An empty trace is refused rather than reported on, a zero denominator is a missing marker rather than `0.0`, and no product threshold may be read off a synthetic fixture. Run it with `scripts/replay_grounding_trace.py`; the committed report is `tests/fixtures/grounding_replay_report.json`. Wired from `gaze/grounded.py` (#443) as an optional, absent-by-default seam — nothing in the daemon constructs a grounder, so the spec's coverage study (P3) comes first. `treewalk.py` — the pure, bounded accessibility-tree walk (node count, depth and an injected-clock budget; hidden subtrees skipped; reading order; reports which bound stopped it) that produces `SemanticCandidate` copies through a per-toolkit `NodeOps`; `onscreen.py` — `OnScreenReader`, one backend per consumer, probed on first use, every read and action under a wall-clock deadline with at most one call outstanding. Together with `platform/linux/atspi_tree.py` they are the one producer behind the Voice Pilot and Screen-Grounded Dictation (#164); the gaze grounder does not use it yet. `coverage.py` — pure, counts-only report for the coverage study (#444: bounds, actions, standard roles, candidates per caller-stated region), collected on Linux by `scripts/measure_semantic_coverage.py`. The package's `__init__` deliberately does not re-export the harness. |
| `src/yazses/polyglot/` | **Polyglot Switch** (spec-polyglot-switch) — **not wired**. `lid.py` — `parse_pair`/`dominant_language`/`is_code_switched` routing scaffolding (`[polyglot]`); the per-pair CS adapter is trained out-of-band and gated. Nothing imports the package at runtime: no decode path produces the per-span language IDs `PolyglotRouter.should_route` needs. |

New config sections: `[voiceprint]`, `[cocktail]`, `[personalize]`, `[gaze]`, `[perception]`, `[polyglot]` (all off by default). New extras: `voiceprint` (speechbrain); `gaze` deps are manual-install (l2cs pins an old torch). `doctor` reports each enabled extra's importability.

### `src/yazses/morsevox/` (Vocal Morse, ADR-v2-105 — experimental, off by default)

Text entry from timed hums for a user who cannot produce intelligible speech. It is the
second microphone reader beside dictation (the Vocal Joystick is the first), and it never
reaches speech-to-text: only one level per audio chunk (`mean(|samples|)`, the VAD gate's
metric) leaves the stream callback.

| File | Role |
|---|---|
| `decode.py` | Pure. `classify_pulse` / `classify_gap`, `MorseDecoder` (international table, plus the prosign SK `...-.-` matched only as one whole character between letter gaps and never typed), `adapt_dot_threshold` |
| `segment.py` | Pure. `PulseSegmenter` (hysteresis + debounce over a `(t_ms, level)` stream) and `MorseStream` (segmenter → decoder, letter at the letter gap, optional adaptive dot/dash threshold) |
| `mode.py` | Pure, clock-injected. `MorseMode`: idle → armed → morse → idle. `HumDetector` is the entry trigger: an unbroken run above the threshold for `entry_hum_s` whose level coefficient of variation is ≤ 0.25 (ADR-021: speech has dips and syllabic modulation, so it fails one rule or the other); it fires at most once per continuous sound. Exit on `exit_silence_s` with no accepted pulse, forced above the word gap, or on the prosign SK (reason `prosign`, at the letter gap after it). `is_enter_phrase` is the whole-utterance "morse mode" match (the stop word's rule). Thresholds synthetic-only. |
| `runtime.py` | The impure shell: owns the level stream (`recorder_factory`), a worker thread, the clock, and the daemon callbacks (`inject`, `on_change`, `on_level`). `status()` carries flags and a count, never a decoded character. |

Daemon glue (`core/daemon.py`): `_build_morsevox` (lazy import behind `[morsevox] enabled`),
`_start_morsevox` (opens the stream at start only when the hum entry is on),
`_try_morse_mode` (right after the voice stop word in `_on_hold_end`; consumes the phrase),
`_morse_inject` (the normal injector), `_on_morse_mode` (earcon + notification). The mode
yields to every daemon state outside `_MORSE_QUIET_STATES` (IDLE / TRANSCRIBING /
INJECTING), reads the hands-free gate's `user_paused` only, and is paused and resumed by the
`handsfree` IPC. `status` carries a `morse` block; the overlay draws its rings while
`morse.active` is true. The device monitor never re-inits PortAudio under the open stream:
between re-scans it reads the default without a re-init, and every 30 s (or as soon as that
read sees a change) it closes the stream through `release_mic_for_rescan`, re-inits, and
reopens it through `reacquire_mic_after_rescan` — not while Morse mode is on and audio is
still arriving, and never while dictation records. The Mouth-Sound Switch and the Vocal
Joystick answer the same `LevelStreamOwner` surface (`audio/device_monitor.py`).

### `src/yazses/mouthswitch/` (Mouth-Sound Switch Access, ADR-v2-097 — experimental, off by default)

Single-switch scanning from two mouth sounds: a lip pop starts or stops a highlight that
steps through `[mouthswitch] scan_items`, and a tongue click runs the item lit when the
click *began*. A third microphone reader beside dictation; nothing reaches speech-to-text.

| File | Role |
|---|---|
| `detect.py` | Pure numpy. `MouthSoundDetector`: isolated, short, unvoiced onsets → classified sound → switch action. Thresholds synthetic-only. |
| `scanner.py` | Pure, clock-injected. `SwitchScanner`: the highlight as a function of time, select-at-onset, the inactivity stop. A heard scan injects `announce_s` and `post_voice_s`, and each step is lit for announcement + post-voice deafness + a full interval. |
| `announce.py` | `ScanAnnouncer`: an earcon cue per step and the item's name in the read-back voice, both injected callables. Used only where the overlay will not run. `switch_voice`: the `speak_names` voice, built through an injected factory, never downloaded. |
| `runtime.py` | The impure shell: microphone stream, worker thread, pointer sink, command runner, and the build rules. |

**Invariant: a select lands only on an item the user can see or hear.** The overlay draws
the scan strip from the `status` reply's `mouthswitch` block. Where it will not run, the
daemon (`_mouthswitch_announcer`) builds an announcer from the earcon player and the
read-back voice the user already turned on (a voice degraded to the null backend does not
count). With read-back off and `[mouthswitch] speak_names` on, `_mouthswitch_voice` builds
a voice for the switch alone through `build_tts`, from a copy of `[tts]` with `enabled`
forced on; `self._tts` stays None, so dictation is never read back. It never downloads
the model (`announce.switch_voice` requires the files on disk), keeping ADR-019's trigger
for that download "user enables read-back". With neither, `build_mouthswitch` refuses and `handsfree resume` says why.
Announcements read the same scanner timeline a click selects from. A heard step is lit for
`announcement + post_voice_deaf_s() + dwell_s`: the announcement is the longer of the cue
(`announce.cue_duration_s`, from the earcon table) and the name estimate, and
`post_voice_deaf_s()` is derived from `detect.CONTEXT_MS` (the detector rejects a click with
voiced audio in that run-up, and the cue and name are voiced and reach the microphone
through the speakers). **Invariant: a full `dwell_s` in which a click is heard follows
every announcement**; a long name slows the scan, never shortens that window. A drawn scan makes
no sound and keeps its plain `dwell_s` steps.

**A selection does not end the scan.** It re-anchors the timeline at the moment of the
selection, on the selected item, so that item stays lit for a full dwell and a second click
repeats it. The scanner keeps the recent segments, so select-at-onset stays exact for any
non-stale click. One click selects at most once. The scan stops on a pop, on pause or
dictation, and after three passes with no selection, counted from the last one.

### `src/yazses/biosignal/` (artifact-grade EMG/EOG/EEG switches, [ADR-v2-152](adr/adr-v2-152-biosignal-artifact-switches.md) — experimental, off by default)

Raw electrode samples in, a closed set of events out (graded squeeze, blink, double blink, jaw
clench), held to a measured false-positive budget. A fourth activation source beside the keyboard, the
EMG/BrainFlow sources and the face-gesture switch: events feed the same `on_mode_start` /
`on_mode_end` callbacks and, as labels only, `activation/intent.py`. Full design in
[`specs/biosignal-pipeline.md`](specs/biosignal-pipeline.md); the governor's mechanism is
[ADR-v2-153](adr/adr-v2-153-biosignal-false-positive-governor.md); how the numbers get measured on real
hardware is [`specs/biosignal-validation-protocol.md`](specs/biosignal-validation-protocol.md). Thought,
motor-imagery, SSVEP and P300 decoding stays rejected (ADR-v2-129); blink and jaw clench are artifacts,
and the thresholds are unmeasured. Validation is synthetic or fake-transport only: **no part of the
pipeline, and none of the device parsers (ThinkGear, BITalino, Myo), has been run against real
hardware**, and no field-test result exists yet (ADR-v2-155, *Context*). ADR-v2-152 and ADR-v2-153 are
still **Proposed**; the code shipped on `main` under the owner's 2026-11-01 exception to the ADR-030
breadth freeze (ADR-030, *Amendment 2026-11-01*), which lifts nothing else.
[ADR-v2-154](adr/adr-v2-154-eeg-eog-evidence-gates.md) (Proposed, research-only: the evidence gates for
EEG/EOG) bounds what may be built next and **authorises no code**.
[ADR-v2-155](adr/adr-v2-155-thinkgear-transport-safety.md) (Accepted 2026-11-13) is implemented: a
`thinkgear:` source carries a fail-closed source-health veto, composed with the stream-integrity and
waveform gates through one constructor that the daemon, `monitor` and `field-test` share
(`source_gates.py`; `calibrate` reads through the same guard). Its contact freshness and rearm thresholds
are untested engineering values, and acceptance of that record is not a claim that any headset works.

**The vendor-health seam.** A device's own health metadata adds a *veto*, never a detector, and nothing to
the `BlockSource` Protocol. A source may offer three optional members, all looked up by capability:
`health_for(block)` (the verdict for the read that produced that block, carried by `IntegrityGuard` and
gated by `SourceHealthGate`), `protocol_health()` (counts, reason codes and one duration, printed by
`check-source` through `as_dict()` / `lines()`; informational, never the exit code), and the `last_health`
attribute (the verdict now standing, `None` before anything has been judged, which `monitor` prints for
reads that produce no block; the gate never reads it). Diagnostics keep five
claims apart: parser valid, local transport accessible, waveform usable, gesture validated, general
support. `doctor` opens no source at all.

**Invariant: a calibration is judged against the source being read.** `monitor` and `field-test` pass the
effective source (including `--source`) to the calibration check and the count-unit thresholds. A `file:`
recording names no board, so it, `replay` and `evaluate` use `[biosignal] source`.

| File | Role |
|---|---|
| `types.py` | The shared contract: `SignalKind`, `EventKind`, `ChannelInfo`, `SampleBlock`, `BioEvent`, and the `BlockSource` / `StreamDetector` Protocols. No behaviour. |
| `filters.py` | Pure numpy streaming DSP (notch, band-pass); output independent of block size. |
| `quality.py` | Per-window signal-quality gate (flatline, saturation, mains, drift, dropout); an untrusted channel emits no events. |
| `emg_onset.py` | TKEO double-threshold onset/offset with a frozen baseline, a max-hold watchdog and graded light/hard squeeze. |
| `artifacts.py` | `BlinkDetector` (with the double-blink gesture) and `JawClenchDetector` (with a speech guard). |
| `calibration.py` | RELAX / SQUEEZE_LIGHT / SQUEEZE_HARD (+ optional BLINK_X3 / CLENCH_X3) session to a local `0600` JSON profile with no raw samples; the profile's `thresholds` map is the hook detectors are built from. |
| `speechguard.py` | `SpeechGuard`: combines dictation-recording, VAD and TTS flags into the `speech_guard` callable the jaw-clench detector takes (hangover, stuck-source watchdog, fails closed). Audio-side state only. |
| `fprate.py` | Activation ledger (per active exposure time), cancelled-fraction proxy with Wilson interval, budget governor: desensitize, then suspend, auto-recover with backoff, one-action `release()`; persists aggregate counters only ([ADR-v2-153](adr/adr-v2-153-biosignal-false-positive-governor.md)). |
| `evaluate.py` | Evaluation harness: recall, precision and latency against scripted events, and phantom activations per hour on an idle stream, with intervals and a synthetic-data caveat. |
| `fieldtest.py` | In-situ field test: a guided session of ordinary activity (rest, speech, chew, typing, movement, then a cued gesture per switch) that counts phantom activations per usable hour by activity and the hit rate, with Poisson upper bounds (the verdict's approximation, and the exact limit beside it) and Wilson intervals; `FieldTestAggregate` merges reports (`yazses biosignal field-test-pool`). Counts and whole-second durations only; clock-injected, no I/O. |
| `boards.py` | A small table of known boards and their BrainFlow ids (advice for choosing `[biosignal] source`; stdlib only, opens nothing). |
| `sources.py` | `SyntheticSource`, `FileReplaySource` (CSV, `.npz`, EDF/BDF, XDF), `BrainFlowBlockSource`, `RecordingTap`, and `open_source` for `synthetic`, `file:`, `brainflow:`, `lsl:`, `thinkgear:`, `bitalino:` and `myo:`; every device module is imported only for its own scheme. |
| `lsl_source.py` | Lab Streaming Layer inlet; liblsl pinned to machine-only discovery before its first call, foreign hosts refused (ADR-019). `pylsl` lazy (`lsl` extra). |
| `thinkgear.py`, `bitalino.py` | Pure packet/frame parsers (checksum, CRC-4, sequence gaps) for NeuroSky ThinkGear and PLUX BITalino, plus pyserial transports (`emg` extra). Vendor attention/blink scores are never used. |
| `thinkgear_health.py` | The ThinkGear source-health state machine of [ADR-v2-155](adr/adr-v2-155-thinkgear-transport-safety.md) (stdlib only, clock injected): each serial read is judged as a whole, in wire order. Any nonzero `POOR_SIGNAL`, parser reject, skipped framing byte, stale (> 3 s) report or backward clock makes it untrusted, and a later zero in the same read cannot clear it. Recovery needs two separate zero reports plus 1 s of contiguous clean samples, and the read that completes it is still untrusted. `ThinkGearSource.health_for(block)` returns the verdict of the read that produced that exact block, and `None` for any other block. Lost packets are never filled in and `t0` never moves for them. Each session's reads are also added up (`HealthTally`, `ProtocolHealth`) for `check-source`; the tally is never read when a verdict is decided. |
| `myo.py` | Myo armband raw EMG over Bluetooth LE (`myohw.h` protocol); bleak on a background thread behind a bounded drop-oldest queue (`ble` extra). |
| `edf.py`, `xdf.py` | Pure EDF/EDF+/BDF reader and writer (annotations become ground-truth events); XDF via `pyxdf` (`xdf` extra). |
| `integrity.py`, `conformance.py` | Stream-integrity guard wrapped round every daemon source (gaps, overlaps, rate drift, stalls, layout changes, non-finite samples close the gate until 1 s of clean stream), and the source conformance kit behind `yazses biosignal check-source`. |
| `source_gates.py` | The one constructor that the daemon runner, `biosignal monitor` and `biosignal field-test` all use, so the same stream gets the same verdicts in each: `guard_source` wraps a source in `IntegrityGuard` (arrival-rate check for live sources only), and `compose_quality_gate` builds `IntegrityGate`, adding the `SourceHealthGate` veto for a source that reports its own health (ThinkGear). A block is admitted only when source health, stream integrity and waveform quality all allow it. A block with unknown provenance, or a gate error, is held back. Detector and filter state are reset at the start of a fault epoch and again at the first trusted block after it, so no sample from an untrusted, unknown or rearming read can feed an admitted event. |
| `pipeline.py`, `runner.py` | `BiosignalPipeline` (pure: blocks in, events out) and `BiosignalRunner` (the thread, `mode_map` / `intent_map`, stuck-hold watchdog, status). |
| `cli_impl.py` | The `yazses biosignal` command bodies, the `BiosignalActivationSource` adapter the daemon starts, and the ledger counters file. |

**Invariant: an untrusted signal never produces an event, and a hold can never stay open.** The quality
gate (judging every hop, with lead-off and common-mode checks) suppresses events from a flat, clipped,
mains-dominated, drifting, gappy or lifted channel; the squeeze detector blanks itself on a DC step, pop
or saturation; the max-hold watchdog, the runner's no-blocks watchdog (`watchdog_seconds`) and the
stop/suspend/error path close any open hold. **A calibration profile for another board, channel set,
rate or age is not used** (fail closed; the squeeze stays off until recalibrated). **The governor
escalates in one order, desensitize then suspend, and a suspension heals itself or ends on one user
action**; a stream gap does not erase its verdict. The ledger counters are autosaved periodically so a
killed daemon keeps its measurement, and the daemon adapter enforces the global hands-free pause
(ADR-v2-148) by releasing and latching a held squeeze and by pausing exposure accounting. The daemon
status payload carries an aggregate `biosignal` block, and shutdown is ordered (release, save, then
join). Every number is a design choice validated on synthetic signal; the spec's "Round-3 status" table
is the authority for what is present.
**No new egress path:** the package opens no socket and adds nothing to ADR-019's inventory;
recordings, profiles and field-test reports are local-only, and the biometric-adjacent ones are never
transmitted (threat model section 9).

### `src/yazses/overlay/` (voice-activity overlay, `yazses-overlay`)

Standalone process (separate from the daemon, which is blocked by the hotkey
loop). A thin IPC client that polls `status` and renders "sonar" rings near the
cursor that pulse with `audio_level`. Pure-logic modules are unit-tested; the Qt
layer (PySide6, optional `overlay` extra) is thin and smoke-tested offscreen.

| File | Role |
|---|---|
| `envelope.py` | `EnvelopeFollower` — attack/release smoothing of mic level → 0..1 intensity (no Qt) |
| `animation.py` | `SonarModel` — emits/ages expanding rings given `(now, intensity)` (no Qt) |
| `position.py` | `place_near_cursor` / `place_fixed` — clamped on-screen placement (no Qt) |
| `poller.py` | `StatusPoller` — adaptive-cadence background poll of `status` (fast while recording, a dwell builds, or Vocal Morse mode is on) |
| `app.py` | `compute_frame` (pure per-tick decision) + `run` (the Qt shell / `yazses-overlay` entry) |
| `widget.py` | `SonarWidget` — frameless, translucent, click-through `QWidget`; `QPainter` ring render |

### `src/yazses/system/`

Host-side helpers and the CLI-facing config/diagnostics surface (no daemon needed).

| File | Role |
|---|---|
| `doctor.py` | `yazses doctor` diagnostics: version, daemon status (over IPC), permissions, session/injection tools, STT-model availability, config + hotkey summary, optional `--mic` ambient-vs-VAD sample, enabled extras. Exit code 0 whatever the rows say unless `--strict` (1 on any `FAIL`). `--json` (`json_report`, `schema_version` 1) carries row names and statuses only: details hold paths, device names, addresses and config values, so a row name must never interpolate a user's value |
| `miclevel.py` | `yazses mic-level` — record + `analyze()` mean/peak vs `vad_threshold`, recommend a threshold, `update_threshold_in_config` |
| `configedit.py` | `set_config_key(path, section, key, value)` — comment-preserving TOML writer used by `hotkey set` / `features enable/disable` |
| `features.py` | Capability registry (single source of truth for `yazses features`). `Feature`/`_Def`, recommendation tiers (core/on/rec/opt/exp), `feature_status(cfg)`, `find_feature`, `toggleable_slugs`; drives the advice column + the experimental-guard on enable |
| `command_routes.py` | Pure. `other_command_routes(cfg)`: the configured inputs besides the command key that enter command mode (`[emg]`, `[facegesture]`, `[biosignal]`, `[whispermode]`), mirroring the daemon's wiring; `features.enable_caveat` stays quiet when any is set |
| `vocabulary.py` | Personal dictionary at `~/.config/yazses/vocabulary.txt`. `load_vocab`/`add_vocab`/`remove_vocab`/`vocab_path` back `yazses vocab`; the daemon merges these words into Whisper's `initial_prompt` every dictation |
| `single_instance.py` | `SingleInstanceLock` — one-daemon guard (`daemon.lock`) preventing duplicate daemons (double-typing) |
| `updater.py` | `check_update`/`run_upgrade` backing `yazses update` (snap channel / PyPI by install method). `resolve_upgrade_command` is the one upgrade command `yazses update`, the Settings window, the Linux tray and `run_upgrade_checked` all show and run: first `repair_pipx_source` (a pipx install whose recorded source folder is gone becomes `pipx install --force yazses[<extras>]`), then `preserve_enabled_features` (which matches only the plain `uv tool upgrade yazses`), then `keep_cv2_whole` (adds `--reinstall-package opencv-contrib-python` when two `cv2` owners are installed). `run_upgrade_checked` verifies the version moved and, where OpenCV was in use, that `cv2` still loads; otherwise it returns the repair command. `cv2_repair_here` builds the same pinned repair for the running environment (the `uv pip` form in a pip-less venv) for `dormant.py` and doctor. The Windows/macOS tray balloon (`tray.updates.describe_update`) shows the resolved command too, or a pointer to `yazses update` when it would overrun the 255-character balloon |
| `installer_update.py` | One-click Windows update ([ADR-027](adr/adr-027-one-click-windows-update.md)). Pure: pick the installer asset for the machine's arch from the release JSON, allowlist `github.com/MSKazemi/yazses/releases/download/` URLs and redirects, parse `SHA256SUMS.txt`, gate on strictly newer. I/O: capped, deadline-bound download verified by SHA-256 before anything runs. Then builds an `UpdateHandoff` for the platform's `UpdateLauncher` and reports the result on the next start by the version actually running. ADR-019 FETCH |
| `residency.py` | Runtime residency policy ([ADR-029](adr/adr-029-runtime-residency.md), Accepted): which models stay in memory, for how long, and in which process — as pure arithmetic over **residency units** (`UNIT_OF_SLUG` folds `gaze`/`facegesture`/`headpointer`/`gesture` into one MediaPipe unit, the three voiceprint slugs into one torch unit, and so on). `IdleTracker.due_for_unload(now)` is *unload after idle* with a per-unit keep-alive (`DEFAULT_POLICY`: the dictation engine `None` = resident while enabled; the heavy units 120–600 s), firing at the boundary and never for a `None` row; `ResidencyBudget.admit(unit, now)` is the LRU cap on resident heavy models with pinned units never evicted; `placement(unit)` is the out-of-process table (`WORKER_UNITS`: gaze, llm, voiceprint, diarize) and raises for an unknown unit; `check_rss`/`unmeasured` are the nightly RSS budget's verdict, refusing an empty run. Stdlib only; the clock is injected or `now` is passed; NaN, infinite, negative or backwards time raises. `with_stt_idle_unload(s)` turns `[stt] idle_unload_s` into the `stt` row's keep-alive and `unload_tick_s` sets the daemon's tick. **Wired for the dictation engine** (`stt/resident.py`) **and, since ADR-029 step 2, for the latency governor's extra model** (`EnginePool` in `latency/pool.py`, `[residency] latency_keep_alive_s`, `0` = never released); the heavy units' unload hooks, the LRU cap and the workers are still the ADR's *Integration hand-offs* |
| `pid.py` | PID-file management at `~/.local/share/yazses/daemon.pid` |
| `backends.py` | `probe_backend`/`BackendStatus` — honest availability reporting for lazily-imported, pluggable backends. Distinguishes "the optional dependency is missing" (installing the named extra fixes it) from "the adapter was never shipped in this build" (nothing can fix it), so a factory never sends users after an extra that cannot supply the backend. Used by `denoise/frontend.py`, `voiceprint/factory.py`, `recimport/factory.py` |

CLI commands added in the v1.1.x line (all write comment-preserving config, then prompt `yazses restart`): `yazses restart` (stop **all** daemons incl. detached, start one — `start` now restarts instead of duplicating), `yazses features [enable/disable]`, `yazses vocab [add/list/remove]`, `yazses hotkey [show/set/command]` (the `command` subcommand binds the dedicated command key; see `src/yazses/hotkeys/` above).

---

## IPC methods

Registered in `core/daemon.py::_start_ipc_server`. "Reached from" is the set of callers
in `src/` that actually send the method, not the set that could -- this table listed nine
of the twenty-one, and three of those nine were described as `CLI -> daemon` when no CLI
path had ever sent them. `tests/test_ipc_methods_are_documented.py` derives both columns
from the tree, so a method added to the daemon, or a caller added or removed, fails here.

| Method | Reached from | Description |
|---|---|---|
| `status` | CLI, tray, overlay, settings window, `doctor` | Current state, model, hotkey, backend, uptime; plus `audio_level` (live `mean(\|samples\|)` while recording, else 0) and `vad_threshold` for the overlay, and `mouthswitch` (the Mouth-Sound Switch's item labels and lit index, which the overlay draws as its scan strip; `null` while the feature is off) |
| `shutdown` | tray, Windows lifecycle backend, CLI update hand-off, a newer daemon replacing an older one | Graceful shutdown. `yazses stop` goes to `LifecycleBackend.stop_daemon`: on Linux and macOS that is a plain `SIGTERM` and never reaches this method; on Windows it sends `shutdown` here first, waits for the process to exit and terminates it only if it did not. There is no Windows service: autostart is an `HKCU\Run` entry |
| `inject` | CLI | Inject text directly (debug / remote agent) |
| `staged` | CLI | `yazses staged status\|commit\|discard\|undo` -- the verb is a parameter, so this is one method rather than four |
| `scratch` | CLI | Drop the most recent staged burst ("scratch that") |
| `send_to` | CLI | Send to ([ADR-031](adr/adr-031-send-to-prefill-handoff.md)): hand the staged buffer, or the last burst, to `target` (`claude`, `claude-code`, `codex`) pre-filled and never sent. Takes no text; replies with the target, character count and a message, never the text. Refuses with `reason: disabled` while `[sendto]` is off (`yazses send-to <client>` without TEXT) |
| `recall` | CLI | Query the recall index |
| `punch_in` | CLI | Re-record over a selected span |
| `readback_speak` | CLI | Speak a phrase through the read-back TTS |
| `mark_last_wrong` | CLI | Flag the last dictation as a misrecognition (learning signal) |
| `enroll_start` | nothing | Start the accessibility enrollment wizard. `yazses enroll` runs the wizard in its own terminal, because the daemon has none |
| `remote_start` | CLI | Start an SSH remote session |
| `remote_stop` | CLI | Disconnect the remote session |
| `meeting_start` | CLI, tray | Begin a meeting capture |
| `meeting_stop` | CLI, tray | Stop it and run the post-pass |
| `meeting_status` | CLI | Is a meeting recording, or still finalizing? |
| `pin_mic` | tray | Pin the input device by name |
| `recalibrate_mic` | tray, settings window | Re-run mic-level calibration |
| `ask_human` | MCP server | Ask the person out loud and return what they say (`[mcp] ask_human`) |
| `headpointer` | CLI | Head-Pointer controls, chosen by an `action` param: `status`, `recenter`, `pause`, `resume`, `clutch`, `dwell` (`yazses headpointer ...`) |
| `handsfree` | settings window, CLI | Global hands-free stop, chosen by an `action` param: `pause` (every source at once; when `[handsfree_safety]` is off, each running input on its own: the Head-Pointer, the microphone inputs, and the face switch and gaze through `CameraSwitch.withhold`, independent of `camera off`/`on`, #1017) or `resume` (explicit re-arm; refuses while a source is stale or faulted). Takes no pointer position (`yazses handsfree ...`) |
| `camera` | CLI | Runtime camera switch (`perception/switch.py`, #922/#924), `action` param: `status` (default), `on`, `off`, `list` (cameras via `perception/devices.py`), `use` (`target`: name, index or by-id path; off, re-point every owner's index, on; runtime only). `off` releases the webcam for every camera feature (face switch, gaze, shared-source leases) without a restart and leaves dictation untouched; `on` reopens them. Reply: `state`, `holders`, `consumers`, per-feature reopen `failures`. A runtime state, not a config key (`yazses camera status\|on\|off`). `covered` lists camera indexes released as covered (#923); `on` takes them back for another look. Optional `indexes` (what the owners are set to open), `notes` (sentences to show) and `unreadable` (covered cameras that can no longer be read) appear only when non-empty |
| `facegesture` | CLI | Face-switch action outcomes, `action` param: `status` only. Lists each bound `select` / `confirm` / `cancel` with its last outcome (done, refused with a reason, no-op) and counts. Read-only; names, words and ages, never a score (`yazses facegesture status`) |
| `gesture` | CLI | Gesture Chords controls, chosen by an `action` param: `status`, `pause`, `resume` (`yazses gesture ...`) |
| `mousegrid` | overlay | Voice Mouse Grid (`[mousegrid]`), chosen by an `action` param: `status` (active flag, grid size, the current cell rectangle, depth — no transcript), `open`, `say` (runs `text` through the spoken grid grammar), `cancel`, and `screen` (the overlay reports its screen rectangle for sessions where the daemon cannot read the display layout). Replies `ok: false` while the feature is off |
| `remote_status` | nothing | Is the tunnel connected? Redundant: `status` already carries `remote_connected`, and `yazses status` prints it |
| `streaming_enable` | nothing | Turn streaming transcription on at runtime, building the `StreamingEngine` if it is absent |
| `streaming_disable` | nothing | Turn it off again |

`enroll_start` and the last three rows are registered, implemented, and unreachable: no CLI command, tray entry or
MCP tool sends them, so they answer a hand-written JSON-RPC client and nothing else. They
are recorded as unreachable rather than deleted, because two of them are the only runtime
streaming toggle that exists. Before wiring one up, note that neither writes `config.toml`,
so the change lasts until the next restart and no surface reports it.

---

## Configuration reference

All fields have defaults. `config.toml` only needs the sections you want to override.
The values below are the built-in defaults (`tests/test_docs_architecture_drift.py` holds
them to `config.py`); the full surface is the generated
[configuration reference](../docs/configuration.md).

```toml
[stt]
model = "base.en"          # tiny.en | base.en | small.en | medium.en | large-v3
device = "cpu"
compute_type = "int8"

[hotkey]
key = "auto"               # auto | space | right_ctrl | right_option | …
hold_threshold_ms = 500
source = "default"         # default | evdev (Linux footpedal)
evdev_device = ""          # e.g. /dev/input/event5

[audio]
sample_rate = 16000
channels = 1
max_record_seconds = 300

[general]
log_level = "INFO"

[streaming]
enabled = false
partial_interval_ms = 300
partial_marker = ""

[filters.disfluency]
enabled = true
filler_words = ["um", "uh", "er", "ah", "hmm", "you know", "i mean", "okay so", "so um", "so uh"]
self_correction_triggers = ["no wait", "delete that", "scratch that", "never mind", "forget that", "strike that"]
collapse_repetitions = false   # ADR-015 opt-in: b-b-because → because, the the the → the
collapse_prolongations = false # ADR-015 opt-in: sooo → so
llm_enabled = false
llm_endpoint = "http://localhost:11434"
llm_allow_remote_endpoint = false  # cleanup refuses a non-loopback endpoint without this

[accessibility]
vad_threshold = 0.01       # calibrate with `yazses enroll`
min_silence_ms = 500
pre_speech_padding_ms = 300
vad_source = "default"
dysfluency_friendly = false # ADR-015 preset: enables both collapse_* + widens onset padding

[commands]
enabled = true
profile = "auto"           # auto | default | vscode | jetbrains | sublime (read only with editor_profiles)
editor_profiles = false    # opt-in: command keys follow the focused editor (commands/profiles.py)

[injection]
backend = "auto"               # auto | ydotool | type | portal | wtype | xdotool | unicode | clipboard
fallback_to_clipboard = true
continuation_window_ms = 30000 # 0 disables; bursts within this window get a
                               # separating leading space so words don't glue
                               # together at the boundary (postprocess/spacing.py)

[remote]
default_host = ""
ssh_port = 22
agent_port = 9875
key_file = ""
```

---

## Release and distribution

A tag matching `v*` starts independent workflows rather than one pipeline, and nothing orders
them; each of the following is read from `.github/workflows/`.

| Workflow | What it does on a tag |
|---|---|
| `release.yml` | Runs the test job, then builds and attaches the Linux artifacts and creates the GitHub Release (`release-linux`); publishes to PyPI by OIDC trusted publishing (`publish-pypi`); publishes the MCP-registry entry (`publish-mcp-registry`, owner-gated, after PyPI) |
| `build-windows.yml`, `build-macos.yml`, `snap.yml` | Build and attach the Windows installer and the macOS `.dmg`; build the snap once per architecture and, on the canonical repository, a tagged release without the store credentials **fails** rather than skipping (`snap.yml`). They run separately from `release.yml` |
| `checksums.yml` | Waits for the assets that actually arrived and derives `SHA256SUMS.txt` from them (the installer updater of ADR-027 verifies against it) |
| `publish-channels.yml` | Hands the artifacts to the package managers. A channel whose credential secret is unset **skips with a warning** instead of failing, so a missing secret never turns every release red |
| `release-complete.yml` | Verifies that every expected artifact exists and demotes an incomplete release from "Latest"; it runs at the one moment the slow channels must answer no, so it is not a verdict on them |
| `channel-drift.yml` | Daily, and after a grace period, asks whether each channel has caught up with the newest tag, which is the question `release-complete.yml` cannot answer |

In-repo packaging inputs live under `packaging/` (APT, Chocolatey, Homebrew, Scoop, winget,
Arch, Flatpak, Nix, Docker, the Windows and macOS builds, the Microsoft Store, the `.mcpb`
bundle, the MCP registry and the feature packs of ADR-028); procedures for the signing and
store channels are in `packaging/README.md` and `design/packaging/`.
**This document does not record which channels are live or at what version**, because that
changes on each channel's own clock and several (winget, Chocolatey, the Store) wait on
a human. The authority is `scripts/check-release-channels.py --version <v>`, which queries
the API of each channel the project publishes to (not AUR, Flathub or nixpkgs, which have
no accepted submission); the dated table in `packaging/README.md` is hand-written and carries
the date it was checked. Workflow lanes, cancellation, permissions and retry policy are in
`.github/CI_POLICY.md`.

## Adding a new platform

1. Create `src/yazses/platform/<os>/` with implementations of all Protocol interfaces.
2. Register the new `sys.platform` string in `platform/factory.py`.
3. No changes needed in the daemon, CLI, or any other module.

---

## Key architectural decisions (ADRs)

### v0.3.0 ADRs

| ADR | Decision |
|---|---|
| ADR-001 | Text-only SSH forwarding — audio captured locally, transcript sent over tunnel |
| ADR-002 | LocalAgreement streaming policy — emit only stable prefix (longest common prefix of consecutive decodes) |
| ADR-003 | Regex grammar classifier — ~28 rules, no dedicated ASR model, ≤5 ms |
| ADR-004 | Correction-on-commit — BackSpace over the partials (ADR-004 proposed `Shift+Left`), then inject final text |
| ADR-005 | Accessibility as config params first — enrollment wizard + calibrated VAD; LoRA fine-tune deferred |

The full v0.3.0 records are not in this repository. The files `design/adr/adr-001.md` to
`adr-005.md` are a different, later series (the archived Rust design) that reuses the numbers.

### v0.4.0 ADRs

| ADR | Decision |
|---|---|
| ADR-v04-001 | llama-cpp-python (in-process GGUF) for Tier 2 SLM inference — no external service, zero IPC overhead |
| ADR-v04-002 | pygls (JSON-RPC) + pynvim (msgpack-RPC) behind `EditorBridge` protocol for LSP context extraction |
| ADR-v04-003 | USB CDC serial (YESP protocol) for EMG devices — hardware-agnostic, 5 ASCII message types |

Full v0.4.0 ADR files: `design/adr/adr-v04-001-slm-inference.md`,
`adr-v04-002-lsp-context.md` and `adr-v04-003-emg-serial.md`.

### 2026-08 — packaging, egress and direction

Each of these is a numbered ADR in [`design/adr/`](adr/index.md), and each records what
would reverse it.

| ADR | Decision |
|---|---|
| ADR-017 | Intel macOS support is built on `macos-15-intel`, advisory — and its **end date is GitHub's**: the last x86_64 image, until Aug 2027. `macos-13` was retired 2025-12-04 |
| ADR-018 | Show a capability's **marginal** download cost before installing it; **no third-party plug-ins** — supersedes ADR-009's trust position, whose safety rested on a Rust build-time gate that was never built |
| ADR-019 | The **egress inventory**: every outbound path enumerated and enforced by `tests/test_egress_inventory.py`; exactly two can *send* user content (`postprocess/llm_cleanup.py`, confined to loopback, and `remote/local_proxy.py`, to the SSH host the user named). The fetch and dependency-fetch rows are counted in that test, not here, because a count written by hand in prose drifts. Escalation rules generalised from ADR-v2-126 to any feature; three categories may never escalate |
| ADR-020 | **MCP server yes** (stdio, two tools) · **FastAPI no** — it would trade an `AF_UNIX` structural guarantee for a configuration one on a process holding a live microphone · **A2A no** — YazSes has no goals |
| ADR-021 | Invest in **carrying error cost through the pipeline** (scored 24/25 against three alternatives). First step shipped: `checkdigit` |

### 2026-08 to 2026-11 — accessibility, contribution, update, residency, agent-era direction

Status is each ADR's own **Status** line (the generated index in
[`adr/README.md`](adr/README.md) is the authority); "Proposed" here means *awaiting the
maintainer*, not *unbuilt* — several Proposed ADRs below have shipped code.

| ADR | Status | Decision |
|---|---|---|
| ADR-022 | Proposed | A confirmation a voice user cannot give: two daemon-initiated states have no voice-only exit (the mic-change guard and destructive gaze deixis). The ADR recommends option A (a callback on the shared `ConfirmGate`) over B (a second pending slot); it is Proposed because the path could not be exercised where it was written |
| ADR-023 | Accepted | Agent-first contribution pipeline: bounded, verifiable task contracts (`campaign/`) before any agent or human implements; its sample wording on AI-assistance disclosure is superseded by ADR-026 |
| ADR-024 | Proposed | A distributed coding-agent worker model that extends ADR-023 |
| ADR-025 | Proposed | A grounded interaction kernel before any new agent, spatial or robot stack; maintainer review required before implementation |
| ADR-026 | Accepted | Remote coding agents use the existing task contract; tool identity is not authorship |
| ADR-027 | Accepted | One-click Windows update: verify, hand off, relaunch (`system/installer_update.py`; an ADR-019 FETCH row whose download then runs) |
| ADR-028 | Proposed | Feature add-on packs: a frozen install fetches a feature's libraries when it is turned on (`packs/`, Windows installer build first) |
| ADR-029 | Accepted | Runtime residency: RAM and CPU proportional to what is enabled (`system/residency.py`). Partly implemented: the dictation engine's idle unload and the latency governor's pool eviction; the rest is open, and what a release returns is **unmeasured** (see the residency paragraphs under the state machine) |
| ADR-030 | Accepted | Direction: the offline microphone for the agent era, and a **breadth freeze** (no new ADR waves or registry capabilities outside its four pillars); one named exception, the biosignal pipeline (amendment 2026-11-01) |
| ADR-031 | Accepted | "Send to": hand dictated text to a desktop AI client, pre-filled and never sent (`sendto/`, off by default). Its §5 validation record has **no verified row**: no hand-off has been tried against a real client |
| ADR-032 | Accepted | Make the MCP server discoverable (`.mcpb` bundle, MCP-registry entry) and let `ask_human` stop when the user stops speaking |
| ADR-033 | Proposed | A reproducibility gate for offline ASR comparisons; no runtime, default or publication authorisation. Not ADR-v2-033 (wake word) |
| ADR-034 | Proposed | Whether to recommend Parakeet where it loads; awaiting the maintainer, and changing `[stt] engine`'s default is L3 work |
| ADR-037 | Proposed | Pausing dictation: a flag beside the daemon state that every dictation capture path must ask, discarding an open recording. Only the pure rules exist (`core/dictation_pause.py`) |

### v0.4.0 Configuration reference additions

```toml
[commands]
# Tier 2 SLM routing (optional; needs yazses[slm] + GGUF model file)
slm_model_path = ""                  # e.g. ~/.cache/yazses/models/tinyllama.gguf
slm_confidence_threshold = 0.75

# LSP code context: reserved, nothing in the daemon reads these two keys
lsp_enabled = false
lsp_editor = "auto"                  # auto | neovim | vscode

[emg]
# EMG silent speech backend (optional; needs yazses[emg] + device)
device_port = ""                     # e.g. /dev/ttyUSB0, COM3
baud_rate = 115200
mode = "command"                     # command | full_text
# command_map: device label → grammar phrase
# [emg.command_map]
# save = "save file"
# undo = "undo"
```

## v2.0.0 — Voice-First Interaction Layer (`v2.0.0-dev`)

v2 extends the daemon from dictation into a broader on-device interaction layer.
**Every feature is off by default and guarded**, so the v1 pipeline is unchanged when
all are off. Full rationale in `design/adr/adr-v2-000..013` and the integration map in
an internal design note.

### New packages (`src/yazses/`)

| Package | Feature | ADR |
|---|---|---|
| `postprocess/confidence.py` | Confidence Ink — low-confidence words from token probs | v2-001 |
| `commands/edit_ops.py` | Spoken Edit Mode — voice edits of the last dictation | v2-003 |
| `commands/context.py`, `commands/git_hint.py`, `system/context_read.py` | Context-Primed Dictation (`git_hint.py`: repo name and branch from `.git` files, pure) | v2-004 |
| `personalize/prompt_builder.py` (mine_ngrams/mine_personal) | Personal Adapter P1 | v2-009 |
| `recall/` (query, scratch) | Spoken Recall & Ambient Scratch | v2-005 |
| `polyglot/router.py` | True Code-Switch routing decision (not wired — nothing calls `should_route`) | v2-008 |
| `agent/plan.py` | Voice-to-Tool / Spoken MCP planner + guard | v2-006 |
| `pilot/plan.py`, `pilot/service.py` | AT-SPI Voice Pilot: `plan.decide` acts only on one exact actionable match (ordinal over exact matches allowed) and holds a partial match, a tie or a destructive label for the Command Safety Gate's confirm words; `service.PilotService` reads, decides, acts or holds (expires after 30 s, dropped by any other utterance). Every held click -- destructive, partial, tied, or a "check"/"uncheck" -- is decided again at confirm: the confirm re-reads the window, finds the held control again by its exact label (case/whitespace folded), role, an action able to carry out the verb and its position among identical controls (`plan.redecide_held`, one pure function for every verb), and acts once on its new snapshot id; gone, relabelled, a different role, no longer actionable or a changed count of identical controls is refused with the reason told, and a "check"/"uncheck" also needs the state still to differ. The hold-time id is never acted on. Command mode, via `spokencmd/registry.py` | v2-007 |
| `screengrounded/harvest.py`, `screengrounded/sampler.py` | Screen-Grounded Dictation: the focused window's labels are read at hold start on a background thread (window chrome skipped), mined by `harvest_terms`, taken once at decode and forgotten; never logged or stored | v2-051 |
| `modality/router.py` | Modality Role Router | v2-011 |
| `continuum/whisper_mode.py` | Accessibility Continuum (Whisper Mode) | v2-012 |
| `gaze/route.py` | Gaze-Routed Dictation | v2-010 |
| `gaze/target_capabilities.py`, `gaze/target_semantics.py` | Gaze-target semantics per session (#418): the pure platform matrix (screen position, other windows' geometry, focus; pointer injection kept separate and never read), the derivation "a target needs all three as plain `yes`", and the plan's `dictation_route` / `destructive_deixis`. Where no target can exist (every Wayland session), `Daemon._deixis_without_gaze_target` refuses gaze commands with feedback. Spec: `design/specs/eye-wayland-gaze-target.md` | v2-010, v2-146, v2-148 |
| `bridge/` (session, frame) | Glasses↔Desktop Bridge | v2-013 |

### Daemon integration points (`core/daemon.py`)

- `_effective_initial_prompt` — Context-Primed terms + Personal Adapter corpus-mined bias + Screen-Grounded terms (`[screengrounded]`, taken from the sampler `_on_hold_start` began).
- decode path — Confidence Ink count (metadata only); Whisper-Mode effective VAD threshold.
- `_on_hold_end` command mode — Ambient Scratch capture, Spoken Edit (`_try_spoken_edit`).
- IPC — `recall`, `scratch` methods; `_handle_status` exposes `confidence_enabled` +
  `low_confidence_last`.
- startup — `[polyglot] enabled` only logs that code-switch routing is not wired; the daemon
  builds no router, because no decode path produces the span languages one would need.

### Waves D–O (`v2.1`–`v2.11` developer preview)

The table above lists the founding Wave A–C packages (ADRs v2-000..013). Waves D–O add ~100 more
off-by-default capabilities following the **same pattern** — a pure, 100%-covered core module under
`src/yazses/<feature>/`, an `enabled = False` dataclass in `config.py`, a `system/features.py`
registry entry, and heavy backends (if any) lazy-imported behind an optional extra. A feature
that is off also costs a default start no import of its own package: `tests/test_base_weight_budget.py`
holds `import yazses.main` and `yazses --help` to that, and `tests/test_dormant_features_stay_unimported.py`
holds a default daemon's `__init__` and `_build_pipeline` to it, each with a shrink-only list of the
remaining exceptions (`docs/contribute/startup-budget.md`). As of
`v2.11.0-dev.1`: **135 capabilities, 1489 tests green**, ADRs `adr-v2-001..126`.

**Wave O (`v2.11`)** opens the first **file-ingestion entry point**: `yazses transcribe <file>`
(`src/yazses/recimport/`) — decode any audio format offline (PyAV via `faster_whisper.decode_audio`,
no new dep) → `transcribe_words()` → optional speaker diarization (`SherpaDiarizer`, sherpa-onnx int8
ONNX behind the `diarization` extra) → pure max-overlap word↔turn alignment (`align.py`) → speaker
naming (`naming.py`, reuses `voiceprint/`) → `render.py` sidecar (txt/md/srt/vtt/json). Unlike the rest
of v2 this is a **CLI-only path** (no daemon/IPC/hotkey change). ADR-v2-125; cloud escalation designed
but deferred (ADR-v2-126).

Rather than duplicate the full catalog here, the authoritative, always-current sources are:
`docs/v2-features.md` (user-facing catalog), `design/adr/adr-v2-*` (per-feature rationale), and
the per-wave SoA research notes (internal). Each is updated in
lockstep with the code every dev tag.

### Design invariants

On-device only, no telemetry, no transcript persistence beyond the opt-in encrypted
corpus (ADR-011/012). Heavy backends (SLM+MCP for `agent`, `pyatspi` for `pilot`, gaze
webcam, EMG serial) are lazy-imported behind opt-in extras/config; the pure planner/
router/parse layers carry no heavy deps and are fully unit-tested.
