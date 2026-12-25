# Research: emergency stop, recovery and unintended activation — a threat model for hands-free input

**Status:** Research note (not a decision). ADR-030 freeze unchanged.
**Issue:** [#816](https://github.com/MSKazemi/yazses/issues/816), parent epic [#790](https://github.com/MSKazemi/yazses/issues/790). Sibling questions (not duplicated here): #813 task inventory, #814 co-design/ethics gates, #815 multimodal arbitration, #817 fatigue/accuracy study design, #818 Wayland limits, #819 go/no-go. Delivery stays under #102 and #692; safety stop was #417 (closed).
**Status 2026-12-11 (correction pass; the body below keeps its 2026-11-05 snapshot and is corrected in place where marked "Corrected 2026-12-11"; line numbers in those corrections are as of `f15ca990`, while the uncorrected text beside them keeps its snapshot numbers):**

- The synthetic checks of section 9 are now tests on `main`: S1 and S6 in #1010, S3 in #1011, S4 in #1013, S5 in #1009, S7 in #1012 and S8 in #1014. S2 was written and then withdrawn, because a fake clock that only the test advances cannot show a latency bound; I5 still needs a real measurement.
- What they found, and what was fixed:
  - S5 (G3): a face-gesture hold stayed open while every frame failed, and a camera read that hung kept it open indefinitely. Fixed in #1009: a hold now ends after 1 s of failing frames (at least three in a row), a 1 s hung camera read or a 10 s frozen frame.
  - S1/S6: resuming one input by name (`yazses gesture resume`, `yazses headpointer resume`) lifted the global pause, so the Voice Mouse Grid, Vocal Joystick, Mouth-Sound Switch and Vocal Morse could act again while the user believed everything was paused. Fixed in #1015: only `yazses handsfree resume` lifts a user pause.
  - S1: with the global stop off, `handsfree pause` does not reach a face switch or gaze running alone; `yazses camera off` and `yazses stop` still stop them, both from a terminal. Addressed for #1017: `handsfree pause` now stops them too. In the hands-free preset every stop a user with no hands can perform goes through the camera, so losing the camera leaves that user no stop (pinned as a strict xfail).
  - S3: the matcher compares letters and digits only, so re-splits ("pa use hands free") match. Pinned as current behaviour: a wrong match only pauses input, and a stricter whole-word rule made split compounds ("pause handsfree" heard as "pause hands free") miss.
  - S4, S7, S8 pin current behaviour: the recorder cap leaves a hold-to-talk stream open (Q2); a backspace-ignoring app keeps a streamed stop phrase as text (G9); a confirm word is accepted from any voice while `[voiceguard]` is off (G7).
- Reading the code on `main` again found six places where this note was incomplete or too coarse: G2 (more resume routes), section 8 "Camera lost" (voice stop needs a burst), the preset binds no face-switch pause, `handsfree pause` scope, single-source resume lifting the global pause, and a face-switch-only configuration that `handsfree pause` does not reach (only `yazses camera off` or `yazses stop` stop it). Each is marked "Corrected 2026-12-11" below. No conclusion was reversed; the evidence labels are unchanged.

**Status 2026-12-25 (second correction pass, against `main` at `ad0420a7`; marked "Updated 2026-12-25"; new material is in section 12):**

- #1034 (issue #1020): `max_record_seconds` now closes the microphone. This answers the recorder half of Q2 and retires the S4 finding and the recorder part of G3 as written above and below. `max_hold_s` still defaults to 0.
- #1033 (issue #1022): a `handsfree resume` now lifts the pause when the gate has no source, and replies not-ok when every source refuses. #1030 (#1021): a named resume says when the pause still holds. #1031 (#1019): the confirm word is documented as not being authentication. #1032 (#1018): the preset's camera-loss gap is now stated to the user; the gap itself is open.
- Not on `main` at this snapshot: #1017 (a pause reaching a face switch and gaze with the global stop off; PR #1037 open), #1035 (chords and a running Head-Pointer), #1036 (Settings can grey out Pause while a microphone input runs; PR #1041 open). Statements here about `handsfree pause` scope describe `main`.

**Snapshot:** YazSes `main` at `a241a77b6c59d65fb9265a0475d42f1a97fdfe6a`, read 2026-11-05. **Class:** RESEARCH. No `src/` change, no new feature, no study authorised.

Tags on every statement: **[Verified-in-code]** read in this snapshot; **[Verified-primary-source]** read at the cited public page (the fetch tool returns a text summary of the page, not the page; "not read in full" is stated per source); **[Upstream-claim]** a vendor or standards-body statement I could not read in full; **[Assumption]**; **[Unknown]**.

## 1. Question

Can a user with no usable hands always pause or kill input after device loss, a runaway pointer, stale samples, a false switch activation, or an ambiguous destructive command, and how quickly? [#816] This note maps threats to existing mitigations and tests, ranks the gaps, and proposes synthetic tests. It does not answer "is it safe enough to recommend"; the evidence does not allow that (sections 6 and 11).

## 2. Method and sources

1. Read `handsfree/safety.py`, `handsfree/stopword.py`, `handsfree/preset.py`, `handsfree/recovery.py`, `facegesture/switches.py`, `facegesture/backend.py`, `cmdsafety/classify.py`, the stop/pause/shutdown paths in `core/daemon.py`, `audio/recorder.py`, and the config defaults. [Verified-in-code]
2. Read ADR-v2-148, `design/eye-control/RISK_REGISTER.md`, `TEST_PLAN.md`, `generated/validation-coverage.md`, and the closing comment on #417. [Verified-in-code]
3. Named test files were opened (docstring and test-name list); I did **not** run them (only the gates named in the hand-off were run). A test name is therefore evidence of intent, not of a pass.
4. External comparators, read 2026-11-05:
   - W3C, WCAG 2.2 Understanding SC 2.5.2 Pointer Cancellation, https://www.w3.org/WAI/WCAG22/Understanding/pointer-cancellation.html (summary; not read in full). [Verified-primary-source]: criterion aims to "prevent accidental or erroneous pointer input" and offers abort/undo.
   - W3C, WCAG 2.2 Understanding SC 2.1.4 Character Key Shortcuts, https://www.w3.org/WAI/WCAG22/Understanding/character-key-shortcuts.html (summary; not read in full). [Verified-primary-source]: dictated text can fire single-key shortcuts, "disastrous for speech users".
   - Apple, Voice Control commands, https://support.apple.com/guide/mac-help/use-voice-control-commands-mh40719/mac (summary; not read in full). [Verified-primary-source]: "Stop listening" pauses; "Start listening" resumes **by voice**. The page did not document "Go to sleep"/"Wake up".
   - Microsoft, Voice access command list, https://support.microsoft.com/en-us/topic/voice-access-command-list-dac0f091-87ce-454d-8d57-bef38d3d8563 (summary; not read in full). [Verified-primary-source]: "Voice access sleep"/"Mute" and "Voice access wake up"/"Unmute"; "Turn off microphone". No microphone keyboard shortcut was listed on that page (a search snippet mentioned Alt+Shift+C; not verified).
   - ISO 13850:2015 *Safety of machinery — Emergency stop function — Principles for design*, https://www.iso.org/standard/59970.html: **the ISO page returned HTTP 403; not read.** Scope text came only from standards-body listings in a search result (e.g. https://www.evs.ee/en/iso-13850-2015). [Upstream-claim]: it specifies functional requirements for the emergency stop function on machinery. The normative text is paywalled and I did not read it, so I borrow only the vocabulary (a stop function distinct from a reset) and make **no** conformance claim; YazSes is not machinery.
   - Jacob, "What you look at is what you get" (CHI 1990), the "Midas touch" source. The ACM page returned 403; only a search-result summary was seen. [Upstream-claim] (every look can trigger a command). Identifier not verified here.

Not read: IEC 60204-1, IEC 60812 (FMEA), ISO 14971, any clinical or ISO accessibility standard. [Unknown] whether they add requirements.

## 3. Scope, assets, actors

**In scope:** the existing voice, face-switch, Head-Pointer, chord, biosignal-switch and command-safety paths when `[handsfree_safety]` / the hands-free preset is on. **Out of scope:** new capabilities, thresholds as recommendations, human studies, Wayland semantics (#818), arbitration design (#815).

- **Assets:** the user's document and open windows (integrity); files and shell state (destructive commands); the microphone and camera streams (privacy, ADR-011/019); the user's ability to keep using the computer (availability).
- **Actors:** the user, who may be unable to reach keyboard or pointer; a bystander or TV speaking near the mic; a second person assisting recovery; the OS (device unplug, suspend); the model (misrecognition); contributors changing the code.
- **Trust assumption:** the local machine is not hostile. Adversarial voice injection is not modelled. [Assumption]

## 4. How the stop works today (what the code guarantees)

- **One gate, three states.** ACTIVE / PAUSED / FAULTED; each camera source asks `HandsFreeSafety.gate()` before acting; no fourth "killed" state; shutdown is terminal PAUSED. `safety.py:15-19, 198-221, 337-349`. [Verified-in-code]
- **Fail-closed start.** Every source starts disarmed with no sample; `resume()` refuses a source with no fresh signal or an open fault. `safety.py:212-216, 351-390`. [Verified-in-code]
- **No replay.** An aged-out source is denied until a new sample arrives; recovery bumps an epoch so the next `gate()` returns `clear_pending=True` once. `safety.py:21-25, 42-47, 244-273`. [Verified-in-code]
- **Pause is lock-protected and idempotent, callable from any thread.** `safety.py:320-335`. [Verified-in-code]
- **Staleness window 500 ms, explicitly "not a measured value".** `safety.py:49-57`, `config.py:1559`. [Verified-in-code]
- **Opt-in auto re-arm only for hold-only face switches, only after a *staleness* disarm**, 1 s unbroken fresh signal; pause, fault and shutdown still need explicit resume. `safety.py:27-34, 275-298`, `facegesture/switches.py:90`, `daemon.py:2731-2734`. [Verified-in-code]
- **Stop paths with no pointer:** `yazses handsfree pause` (IPC `_handle_handsfree`, takes no position) `daemon.py:9167-9255`; spoken stop phrase `stopword.py:107-116` + `daemon.py:7676-7725`, evaluated ahead of every typing handler `daemon.py:4531-4536`; face-switch `pause_pointer`, allowed even while the gate is closed (`switches.py:124`, wiring `daemon.py:2689-2696`); chord `brow_raise+shake` (`preset.py:80`, `gesture/runtime.py:378`); the settings page Pause button with Alt+P (`panel.py:611-623`, needs the window open). [Verified-in-code]
- **Voice stop is whole-utterance equality**, 2-6 words, NFKC/case-fold/hyphen tolerant, pause-only (no resume phrase). `stopword.py:14-29, 53-57, 107-116`. [Verified-in-code]
- **Shutdown suppresses first**, before any backend closes. `daemon.py:1765-1779`. [Verified-in-code]
- **Safety floor in the preset** (`protected=True`): global stop, command-safety confirm, gaze `confirm_destructive`, `refuse_destructive_fallback`; a weaker user value makes the preset refuse as a whole. `preset.py:182,187,203,208`. [Verified-in-code]
- **Tray:** no hands-free item (`src/yazses/tray/` has no `handsfree` reference; `stopword.py:28-29` says the same). Tray Quit sends `shutdown` over IPC `tray/app.py:380-387`, which ends the daemon, not a pause. [Verified-in-code]

## 5. Threat table

Evidence level: **ST** synthetic test, **CI** runs in CI, **HW** hardware, **RU** real-user, **none**. All tests below are fake-clock or fake-backend; "HW"/"RU" never apply except where stated.

| # | Threat | Existing mitigation (file:line) | Test evidence present | Level |
|---|---|---|---|---|
| T1 | Stuck-on recording: face switch cannot release | `max_hold_s` stuck-open guard, **default 0 = off** `config.py:693`; refusal at calibrate/doctor/panel `facegesture/restcheck.py`; blind frames close hold `backend.py:441-446`; gate closing releases holds `switches.py:289-320` | `test_facegesture_stuck_open.py`, `test_facegesture_detector_edges.py`, `test_facegesture_shared_camera.py` | ST, CI |
| T2 | Stuck-on recording: recorder never ends | `max_record_seconds` 300 s `config.py:202`, but the cap only **drops samples**, the stream stays open `recorder.py:193`; stray release types nothing `daemon.py:4066-4079` | `test_stray_hold_release_types_nothing.py`; none found for the cap itself (no cap test in `test_recorder.py`) | ST (release only) |
| T2u | **Updated 2026-12-25**, replaces T2's mitigation and test cells | The cap calls the daemon, which closes the stream (`recorder.py:395`, `daemon.py:5082-5150`); face-switch, biosignal and tap-latched takes are transcribed at once, a keyboard take on its key-up; default 300 s `config.py:211` | `test_recorder_cap_ends_hold.py` (fake sounddevice) | ST |
| T3 | False activation from ambient speech/noise | Whole-utterance stop only; hold-to-talk needs a deliberate gesture; mouth-open vs talking is R-13 (open) | `test_handsfree_stopword.py` (prose corpus never fires), `test_face_switch_replay*.py` (synthetic traces) | ST |
| T4 | False activation from blink / natural face motion | Eyes-closed hold floor 0.8 s *of time* (provisional) ; `confidence_floor`, hysteresis, refractory; blink never default (R-14) | `test_facegesture_eyes_closed_wall_time.py`, `test_face_switch_replay_robustness.py` | ST; one maintainer live run 2026-10-18 found a phantom re-type (fixed) |
| T5 | Cannot stop with no hands | Stop routes listed in panel from saved config `panel.py:627-672`; voice, face, chord, CLI | `test_handsfree_panel_stop_routes.py`, `test_handsfree_stop_from_faulted.py`, `test_daemon_handsfree_ipc.py` | ST |
| T6 | Stop path itself fails (faulted camera, mic closed, bad ASR) | Pause works from FAULTED; stop word consumed even if pause fails `daemon.py:7688-7725`; `pause_pointer` bypasses the gate `switches.py:124` | `test_handsfree_stop_from_faulted.py`, `test_handsfree_stopword.py` (mocked `_handle_handsfree`) | ST. ASR recognition of the phrase: **none** |
| T7 | Wrong window gets text or a destructive action | Fallback never raises consequence `recovery.py:1-30`; destructive needs explicit target; `confirm_destructive` default True `config.py:608`, `refuse_destructive_fallback` default **False** outside the preset `config.py:618` | `test_handsfree_recovery.py`, `test_cmdsafety_*` | ST |
| T8 | Ambiguous destructive shell command dictated | `assess_command` patterns, hold until spoken confirm; `[cmdsafety]` **off by default** `config.py:1676`; no timeout (implicit cancel on next utterance, `daemon.py:6014-6024`) | `test_cmdsafety_daemon.py`, `test_cmdsafety_patterns_can_fire.py`, `test_cmdsafety_sees_the_typed_text.py` | ST |
| T9 | Runaway streaming partials | Streaming **off by default** `config.py:350`; commands never stream `daemon.py:3957`; voice stop calls `stream_injector.cancel()` (backspaces) `daemon.py:4532-4534`, `inject/streaming.py:84-91` | `test_streaming_stop_leak.py`, `test_streaming_injector.py` | ST |
| T10 | Camera/gaze mis-targets | Per-source containment; stale source disarmed; wrong-target rate is R-01 (open) | `test_handsfree_safety.py`, `test_handsfree_e2e_fake_scenario.py` | ST; no HW |
| T11 | Device loss mid-hold | Stream death flagged, take filed `device_lost` (`bc60f88c`); camera blindness closes hold | `test_recorder_device_change_mid_recording.py` (mocked sounddevice, not measured) | ST |
| T12 | Battery / fatigue lockout | None found for camera sources; `grep -ril fatigue src/yazses` hits only config/voicehealth/biosignal comments (vocal-strain guard is separate). R-11, R-18 open | none | none |
| T13 | Shutdown races an activation | `shutdown()` first, terminal `daemon.py:1765-1779`, `safety.py:337` | `test_handsfree_safety.py::test_shutdown_suppresses_first_and_cannot_be_rearmed` | ST |

Mapping to the existing register (`design/eye-control/RISK_REGISTER.md`) [Verified-in-code]:

- T1, T2, T6 -> R-05 (cannot stop; Critical) and R-24 (recovery triggers an action).
- T3, T4 -> R-03, R-13, R-14 (false activation, talking, blink).
- T10 -> R-01 and R-06 (wrong target; stale pose).
- T12 -> R-11 and R-18 (CPU/battery; fatigue).
- R-05 and R-24 are listed as **release blockers** for the hands-free bundle; the register states they stay blockers "even if unit tests are green".

## 6. Gaps, ranked

Rank = severity for a no-hands user x likelihood of mattering x how little is known.

1. **G1 — The voice stop is untimed and unmeasured end to end.** It fires only after a hold-to-talk burst ends **and** Whisper decodes it, then equality-matches. No stop-to-suppress latency bound exists; recognition of "pause hands free" is explicitly unmeasured (`stopword.py:31-34`). A misrecognition ("paws hands free") is typed as text. [Verified-in-code]; real-world miss rate [Unknown]. Pointer-side pause itself is instantaneous once called (same lock) [Verified-in-code]; the delay is in reaching it.
2. **G2 — Stop is final for a no-hands user; resume has no hands-free route.** By design there is no spoken resume (`stopword.py:26-29`, `daemon.py:7710-7713`), the tray has no item, and resume is CLI or Settings page. **Corrected 2026-12-11:** the resume routes are `yazses handsfree resume`, `yazses headpointer resume` and `yazses gesture resume` (`cli.py:8940`, `8832`, `9147`; daemon `_handle_handsfree` `daemon.py:10469`, `_handle_headpointer` `daemon.py:4442`, `_handle_gesture` `daemon.py:4572`) and the Settings page; all need hands or an assistant, so the conclusion stands. [Verified-in-code] After a *false* stop, a user who cannot type or point is locked out until someone helps. Apple documents voice resume ("Start listening") and Microsoft documents "Voice access wake up"/"Unmute" [Verified-primary-source], so the design differs from both comparators on purpose; whether the trade-off is right for this user group is [Unknown] and is a maintainer/co-design question (#814).
3. **G3 — A held microphone can outlive its cause.** *Updated 2026-12-25: the next sentence's recorder claim no longer holds (#1034); a hold is now bounded by `max_record_seconds`, 300 s by default.* `max_record_seconds` drops audio but the stream stays open (`recorder.py:193`), `max_hold_s` defaults to 0, and the own-capture loop leaves a hold held when a frame raises (`backend.py:571`). The gate watchdog runs only when a consumer calls `gate()`/`sample()`; the daemon does not tick it for the face switch (it calls `gate.status()` for display only; biosignal has its own watchdog thread, `biosignal/runner.py:14`). A camera read that **hangs** (not returns) would feed no frames, so no release. [Verified-in-code] for each fragment; the hang scenario is [Assumption], untested (*Corrected 2026-12-11: tested on fakes and bounded by #1009; see the status block*).
4. **G4 — Every threshold on the stop path is a placeholder.** 500 ms staleness, 1 s re-arm, 0.8 s eyes-closed floor, 0.5 confidence floor, default stop phrase: all labelled provisional/unmeasured in source. [Verified-in-code] A too-short window trips FAULTED and costs the user their input (`safety.py:55-57`).
5. **G5 — No hardware or user evidence.** `validation-coverage.md`: 16 cells registered, 16 PLANNED, 0 reported, 0 independent hosts. [Verified-in-code] RISK_REGISTER lists R-03/R-04/R-18 measurement as recommendation blockers. The only live evidence is single-maintainer anecdote (stray re-type 2026-10-18; stale-every-glance, ADR amendment). RU for target users: none.
6. **G6 — Non-hold re-arm is an open decision.** Who may re-arm select/confirm switches and chords is "pinned as an open decision" (#417 closing comment; `test_handsfree_safety_semantics.py`). [Upstream-claim: #417 closing comment; the pinned test was not opened]
7. **G7 — Command safety is shell-pattern text only, off outside the preset, no timeout.** A confirm word is accepted from whatever the mic hears; whether any speaker check applies here is [Unknown]. GUI-destructive actions rely on deixis confirm, a different gate.
8. **G8 — No fatigue or battery lockout** (T12). Camera sources run until paused. [Verified-in-code by grep] Effect on a fatigued user is [Unknown].
9. **G9 — Streaming + stop phrase** types partials then backspaces; correctness depends on the target app honouring backspaces (`config.py:336-338` warns shift+Left deletes in some apps). Off by default.

## 7. What the safety floor guarantees, and does not

**Guarantees (under the stated test fakes) [Verified-in-code]:** with the gate enabled, a pause denies every registered camera source on the next `gate()` call; stale or faulted sources never act on old data; recovery is explicit (except opt-in hold-only staleness); half-made gestures are dropped at stop/re-arm; open face-switch holds are released when the gate closes and a frame arrives; destructive gaze actions are not redirected to a stand-in window when the preset floor is on; shutdown is terminal.

**Does not guarantee** (*Updated 2026-12-25: the recorder-cap item below is now guaranteed on fakes, `daemon.py:5105-5150`*)**:** that a stop is *reachable* (needs camera, an open mic path, a window, or a terminal, each of which can be the thing that failed); any latency bound; that the gate is on (`[handsfree_safety]` and `[cmdsafety]` default to off; only the preset turns them on, `preset.py:182,187`); that a stop word is recognised; that the microphone closes when the recorder cap is hit; that keyboard hold-to-talk (a separate path, `daemon.py:3891`) is governed by the camera gate; that `pause` stops speech dictation by design (ADR-v2-148: "losing face tracking should not disable speech"). [Verified-in-code]

## 8. Recovery paths for a user with no hands

| Situation | Route available | Needs | Evidence |
|---|---|---|---|
| Pointer running away | Voice stop (if hold works), face `pause_pointer`, chord, `yazses handsfree pause`, panel Pause | mic path / camera / terminal / window | ST |
| Camera lost (FAULTED) | Voice stop; CLI. **Corrected 2026-12-11:** the voice stop is checked on a *finished dictation burst* (`_try_voice_stop`, `daemon.py:8841`, called at `daemon.py:5525`). In the hands-free preset the face switch replaces the dictation key (`preset.py:222-231`) and is the only hands-free way to open a burst, so once the camera is lost the voice stop needs the dictation key (hands) or another burst opener. [Verified-in-code] | mic path **and a way to open a burst**; terminal | ST (`test_handsfree_stop_from_faulted.py`, which starts from a FAULTED gate, not from a burst that cannot open) |
| Mic lost | Face switch or chord pause (camera-based); CLI | camera or terminal | ST (mocked) |
| False stop, want to continue | `yazses handsfree resume` or Settings Resume/Recover (Alt+R) | **hands or an assistant** | ST |
| Dictation hold stuck open | **Updated 2026-12-25:** the microphone closes at `max_record_seconds` with no user action. Earlier: release gesture; `max_hold_s` if set; `yazses stop`; tray Quit | pointer for tray; terminal for stop | ST for guard only |
| Everything failed | Another person, power/OS-level control | outside YazSes | none |

**Corrected 2026-12-11, scope of `handsfree pause` and its limits** [Verified-in-code]:

- The preset binds **no face-switch gesture to pause**: its only camera-side stop is the chord, `{CHORDS_STOP: "pause_pointer"}` (`preset.py:232-237`), and the preset note says no face-switch gesture is bound to select, confirm or cancel (`preset.py:306-308`). The face-switch `pause_pointer` route named above exists only if the user adds a `[[facegesture.switches]]` entry.
- `handsfree pause` also stops the Vocal Joystick, the Mouth Switch and Vocal Morse (closing their microphones) and releases a held biosignal squeeze, in addition to the gate and the Head-Pointer (`daemon.py:10488-10506`). The route lists above do not name these.
- With the face switch alone and `[handsfree_safety] enabled = false`, no gate, Head-Pointer, joystick, mouth switch or Morse object exists, so `handsfree pause` answers "nothing hands-free is running, and the global stop is off" (`daemon.py:10507`, resume `daemon.py:10550`) so no `handsfree pause` route (and so no voice stop or chord) reaches the face switch. It can still be stopped from a terminal: `yazses camera off` (`cli.py:7328`, `daemon.py:3594`) pauses every registered camera consumer, the face switch and the gaze targeter among them (`daemon.py:3341-3366`), and the capture loop then ends any open hold (`facegesture/backend.py:460`); `yazses stop` (`cli.py:4847`) ends the daemon. Both need a terminal and a keyboard, so this is a gap in the hands-free routes, not a configuration with no stop at all. *(Addressed for #1017, maintainer option 2: with the gate off, `handsfree pause` now stops a running face switch and gaze through `CameraSwitch.withhold`, ending an open hold, and a face switch's `pause_pointer` is wired; `camera off` and `handsfree pause` stay independent. The chord's `pause_pointer` is unchanged.)*
- Resuming a single source (`yazses gesture resume`, `yazses headpointer resume`) calls `HandsFreeSafety.resume([source])`, which clears the global user-pause flag as soon as any one source arms (`safety.py:351-390`, `gesture/runtime.py:312-316`), while the other sources stay disarmed. This contradicted ADR-v2-148's rule that a user pause needs an explicit Resume, and the Voice Mouse Grid and the microphone-driven inputs, which read only that flag, could act again. Fixed in #1015: a named resume re-arms only its own source, and only `yazses handsfree resume` lifts the pause. [Verified-in-code]

[Assumption] Each route is only as available as its dependency. Screen-reader/switch-scan reachability of the panel is **not tested** by this note (see non-claims).

## 9. Proposed synthetic tests (not implemented, not authorised to implement under the freeze)

*Corrected 2026-12-11: all but S2 now exist on `main`; see the status block at the top.*

All numeric or string fixtures; no audio, face, or participant data; fake clocks.

- **S1 Reachability matrix.** From a saved config, derive each stop route's dependency set {camera, mic-open, pointer, keyboard, window, terminal}; assert at least one route avoids both camera and pointer, and report configs where none exists. Pure over `stop_routes` inputs. Closes G1/G2 visibility.
- **S2 Stop-latency budget replay.** Fake clock + fake engine returning a scripted decode time; assert pause-called-to-all-denied is 0 ticks and report release-to-pause time as a function of decode time. Gives a *model*, not a measurement. Closes G1.
- **S3 Stop-phrase confusion set.** A hand-written list of plausible mis-transcriptions ("paws hands free", "pause hand free"); assert each is typed, not consumed, and that none matches by accident. Documents the miss mode without audio. Closes G1.
- **S4 Stuck-hold characterisation.** *(Updated 2026-12-25: done, then superseded by the #1034 behaviour.)* Recorder fed samples past `max_record_seconds` with no release; assert and document current behaviour (stream open, samples dropped). Follow with a maintainer decision (Q2). Closes G3.
- **S5 Frozen-capture replay.** Own-capture loop with a `cap.read()` that raises on every call, and one that blocks past a deadline; assert whether an open hold is released. Expect a failure for the exception case (`backend.py:571`). Closes G3.
- **S6 False-stop lockout model.** Enumerate gate states after a voice stop and the resume routes each one admits; assert the set contains no route that avoids hands and report it. Frames Q1 for #814.
- **S7 Streaming stop-phrase replay.** Scripted partials ("pause", "pause hands", "pause hands free") through `StreamingInjector` then cancel; assert net injected characters is 0 with a fake injector, and that a backspace-ignoring fake leaves residue. Closes G9.
- **S8 Confirm-word contamination.** Held `rm -rf` followed by scripted ambient strings; assert only exact confirm words release it and that a held command survives an unrelated utterance policy (document implicit cancel). Closes G7.

## 9a. Draft stop/recovery acceptance model (a proposal for discussion, not a requirement)

Numbers are deliberately left as parameters: no measurement exists to fill them ([Unknown]).

| Invariant | Statement | Checkable by |
|---|---|---|
| I1 No-action-after-stop | After `pause()` returns, no source's `gate()` returns `allowed` until an explicit `resume()` succeeds (hold-only staleness re-arm excepted) | S2, existing `test_handsfree_safety*.py` |
| I2 No replay | The first decision after any suppression or re-arm carries `clear_pending`; no pose, switch or gaze value from before it is acted on | existing `test_handsfree_safety_clean_rearm.py` |
| I3 Bounded hold | A microphone hold opened by any hands-free source ends within T_hold of its cause ending or the gate closing, T_hold a stated parameter | S4, S5 |
| I4 Reachable stop | For every enabled configuration at least one stop route exists whose dependencies exclude every component that can be the failed one | S1 |
| I5 Stop latency | Release of the stop utterance to all-sources-denied is below T_stop, T_stop a stated parameter, reported as a distribution not a mean | S2 (model); real value needs hardware and consent gates |
| I6 Recoverable | After any stop, at least one documented resume route exists that the same user can perform, or the config says explicitly that an assistant is required | S6 |
| I7 No destructive action on a stand-in target | A destructive action never runs on a target the user did not choose | existing `test_handsfree_recovery.py` |

## 9b. What would falsify this note's conclusions

- A reproduced case where a source acts after `pause()` returned, which would falsify I1 and the "Guarantees" paragraph.
- A frozen own-capture read that leaves a microphone open past T_hold (S5 failing), which would confirm G3 rather than leave it an assumption.
- A measured stop-phrase miss rate low enough across accents and rooms to make G1 negligible, or high enough to make the voice route unreliable. Neither measurement exists.
- A user group for whom a spoken resume causes more harm than a locked-out stop (against G2); only co-design (#814) can show this.
- Any comparator page, read in full, contradicting the summaries recorded in section 2.

## 10. Open questions for the maintainer

- **Q1:** Is "no spoken resume" a settled rule for a user with no hands, or should #814 test a guarded spoken resume? Apple and Microsoft resume by voice.
- **Q2** (*Updated 2026-12-25: the cap now closes the stream, #1034; only the `max_hold_s` default remains*)**:** Should the recorder cap close the stream, and should `max_hold_s` have a non-zero default when the gate is on? Both change defaults, so outside this note's authority.
- **Q3:** Should the gate be ticked by the daemon so a hung capture thread cannot hold a microphone open?
- **Q4:** Is a tray Pause item wanted given ADR-v2-148 lists tray/menu as a stop example but none ships?
- **Q5:** Which of the 16 PLANNED validation cells, if any, should ever cover a stop-latency or false-stop session, and under whose review (#425/#427)?
- **Q6:** ADR-v2-148 is still `Proposed (2026-09-22)` while the code relies on it. Intentional?

## 11. Non-claims

No user study. No hardware validation (0 cells reported; none run here). No screen-reader, switch-scanning or assistive-technology testing. No measurement of ASR accuracy, stop latency, false-activation rate or staleness distribution. No recruitment, recording, or sensor upload occurred. No ISO 13850, IEC or WCAG conformance claim; ISO text was not read. Tests named above were not re-run for this note. The comparator pages were read as tool-produced summaries. This note is not an ADR amendment and does not lift the ADR-030 freeze.

## 12. Completion of #816's remaining products (added 2026-12-25)

Line numbers are `main` at `ad0420a7`. Nothing here was run; the named tests were not re-run.

### 12.1 Failure modes the table in section 5 does not cover

| # | Failure mode | What the code does | Residual risk |
|---|---|---|---|
| T14 | Biosignal device goes silent during a held squeeze (cable, Bluetooth stall, hung read) | A watchdog thread releases the squeeze after 1.5 s without a block (`biosignal/runner.py:96`, `434-452`, `665`); tests `test_biosignal_runner.py:305-334` [Verified-in-code] | A device that keeps delivering blocks with a flat or saturated signal is not this case. The `runner.py` docstring says the pipeline synthesizes a release for bad signal; that path was not read for this update. [Unknown] on hardware |
| T15 | Runaway pointer from the Vocal Joystick: a sustained sound that is not the user | Motion is produced per audio chunk (`vocaljoystick/runtime.py:271`, `299`), so a silent or unplugged microphone produces no further motion. A gate stop closes the microphone at the next chunk (`runtime.py:281-284`). The runtime has no speaker check [Verified-grep-absence: `voiceprint`, `voiceguard` in `vocaljoystick/`] | A TV, second person or appliance holding a vowel-like tone could steer or click. Never measured. [Assumption] |
| T16 | Runaway Head-Pointer from stale or repeated samples | A missing, stale or low-confidence sample gives zero motion; each sample is used once; the first sample after a suppression is settling only and dwell stays disarmed (`headpointer/controller.py:19-26`, `730`) [Verified-in-code] | A fresh, confident but wrong pose (another face, a reflection) is not caught by freshness. [Unknown] |

### 12.2 Latency bounds that the code states

These are configured cut-offs, not measured latencies. Scheduling, transcription and injection time come on top, and none was measured.

| Failure | Configured bound before the input is released or ignored |
|---|---|
| Face-switch frames raise, or a camera read blocks | 1 s (`facegesture/backend.py:89`; at least three failures for raising frames) |
| Face-switch frame step frozen | 10 s (`facegesture/backend.py:135`) |
| Biosignal device silent with a squeeze held | 1.5 s (`biosignal/runner.py:96`) |
| Stale camera sample at the gate | 500 ms (`handsfree/safety.py:70`); applied when a consumer asks the gate |
| Any hold-to-talk recording | `max_record_seconds`, 300 s default (`config.py:211`) |
| Spoken stop phrase | **none**: burst end plus transcription (G1) |

A proposed reading of I3 is T_hold <= the row above for each cause. No evidence says which T_hold or T_stop is acceptable to a user. [Unknown]

### 12.3 Alternative stop designs, and what would falsify each

| Alternative | Status | Would be falsified by |
|---|---|---|
| Spoken whole-utterance stop (current) | On `main` | A measured miss rate, in the user's room and accent, high enough that users fall back to another route |
| Camera-independent way to open a burst in the preset (#1018 option 2) | Deferred to co-design (#814) | Co-design users unable to produce the trigger, or it firing on ambient sound |
| Evaluate the stop phrase while FAULTED (#1018 option 3) | Rejected for now by the maintainer on #1018: it opens the microphone without a deliberate gesture | Revisit only with evidence that no deliberate opener works |
| Guarded spoken resume (Q1) | Not built | False resumes from ambient speech in a replayed or consented trial |
| External adaptive switch bound by the desktop to `yazses handsfree pause` | [Assumption]: needs no YazSes code; untested on any device or desktop | The binding not firing with the session locked or the keys grabbed by another program; the switch needing the same ability the user lost |
| Daemon ticks the gate (Q3) | Not built | No reproducible case where a consumer stops asking while its input can still act |

Privacy and consent gates for audio, camera and biosignal channels in any future study are covered in [the #814 note](2026-11-06-codesign-consent-and-review-gates.md), gap R6 and its checklist; they are not repeated here.

### 12.4 Conclusion: no-go on a safety recommendation; one narrow ADR clarification proposed

**No-go** for recommending the hands-free bundle as safe to stop for a user with no hands: the camera-loss gap (#1018) is open, stop latency and stop-phrase recognition are unmeasured (G1), and there is no hardware or user evidence (G5). This does not change any existing feature or lift the ADR-030 freeze.

**Proposed** text for ADR-v2-148 ("Kill/pause path"), for the maintainer to accept, change or reject. It authorizes no implementation:

> A stop reaches every input that can open the microphone or move the pointer, whether or not the global gate is configured. Resuming one input by name never lifts the user's stop. A configuration in which every stop available to its user depends on one component says so to that user.

The first sentence extends the maintainer's decision on #1017 (face switch, gaze, chords) to every input and is **not** yet true on `main` (#1017, #1035); the second is the behaviour since #1015; the third is what #1032 does for the preset. The ADR's list of example stop paths also names "tray/menu action" (`design/adr/adr-v2-148-hands-free-composition.md:64`), which does not ship (Q4).
