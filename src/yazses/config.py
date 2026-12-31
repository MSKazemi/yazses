import dataclasses
import logging
import tomllib
import typing
from dataclasses import dataclass, field
from pathlib import Path

from yazses import tomlio
from yazses.configcheck import ConfigProblem, build_section, language_pairing_problems

log = logging.getLogger(__name__)


@dataclass
class SttConfig:
    # Which speech-to-text backend decodes audio: "faster-whisper" (default,
    # Whisper via CTranslate2) | "parakeet" (NVIDIA Parakeet TDT via onnx-asr —
    # 2.06% WER against whisper-large-v3's 3.23% on 200 LibriSpeech utterances,
    # measured at ~20x realtime CPU on 16 Xeon vCPUs; opt-in via
    # `yazses features enable stt-parakeet`). An
    # unknown value or a missing optional dep falls back to faster-whisper with
    # a logged warning — never a crash (stt/factory.py).
    engine: str = "faster-whisper"
    # base.en is the default because it is the best *latency* trade for
    # hold-to-talk, not because the larger checkpoints add little -- they add a
    # lot, and this comment used to say otherwise. Measured on 200 LibriSpeech
    # utterances per cell (`results/wer.json` and `wer-test-other.json`):
    # tiny.en scores 4.82% on clean audio and 11.77% on hard; base.en 4.07% and
    # 9.46%; small.en 2.59% and 5.59%; medium.en 5.51% on hard.
    #
    # So small.en removes 36% of base.en's errors on clean audio and 41% on hard
    # audio, for about twice the decode time (RTF 0.104 against 0.049) -- still
    # ~10x realtime: at those RTFs a five-second burst takes about 0.5 s instead
    # of 0.25 s, roughly 0.3 s more.
    # That is the real trade: if you notice word errors more than you notice the
    # wait, set small.en. medium.en costs 2.6x small.en for 0.08 of a point and
    # is not worth it. large-v3 is *worse* than both on hard audio (7.69%) and
    # decodes a different answer each run -- see condition_on_previous_text below.
    #
    # Read the ordering, not the digits: CTranslate2 picks different int8 kernels
    # per instruction set, so the same decode on another CPU lands a few hundredths
    # away (this laptop's 2.59% for small.en is 2.66% on a Xeon). The ranking is
    # stable; the third significant figure is not.
    model: str = "base.en"
    # Spoken language, as a Whisper code ("en", "de", "fr", "es", "fa", …).
    # Empty string = let Whisper auto-detect per utterance, which costs an extra
    # decode pass and can flip mid-session, so an explicit code is preferred when
    # you know the language. Requires a MULTILINGUAL model: the `.en` checkpoints
    # (base.en, small.en, …) and the distil-* checkpoints are English-only and
    # cannot decode anything else, so set `model = "small"` (no suffix) alongside
    # it. A contradictory pair is refused, not decoded as English: doctor fails
    # it, Settings will not save it and dictation does not start (#515; the cited
    # table is src/yazses/language/capability.py). The default Parakeet and
    # Moonshine models are English-only too. Ignored on the translate path
    # (ADR-v2-014), which auto-detects the source by design.
    language: str = "en"
    # Where the speech model runs: "cpu" (default) | "cuda" | "auto". YazSes is
    # a CPU-first project — every published benchmark, latency target and model
    # recommendation on this page assumes int8 on CPU — so "cuda" is supported but
    # unmeasured, and needs a CTranslate2 built against your CUDA runtime. Parakeet
    # runs on ONNX Runtime instead: "cpu" keeps it on the CPU, and "cuda" or "auto"
    # let it use the GPU providers of the installed onnxruntime. Ignored by Moonshine.
    device: str = "cpu"
    # Decode precision. "int8" (default) is the CPU-first choice and what everything
    # here is measured at; "int8_float32", "float32" and (on GPU) "float16" also
    # exist. The supported set is a property of your CPU, not of this project: an
    # unsupported value raises inside `WhisperModel(...)` and is re-raised as
    # ModelUnavailableError, so it is reported as a missing *model* rather than a bad
    # precision. `ctranslate2.get_supported_compute_types(device)` is the authority,
    # and the Settings window checks against it before writing this key.
    compute_type: str = "int8"
    # Whether each decode window is prompted with the text of the one before it.
    # `true` (default) is faster-whisper's own default and what every published
    # YazSes benchmark was measured at — leave it alone unless you have configured
    # a large checkpoint.
    #
    # What it buys and what it costs was measured, five decodes per arm, 200
    # LibriSpeech utterances (docs/benchmarks.md, and the artifacts
    # `decode-determinism-*.json` under `results/probes/`).
    #
    # On `base.en`, the shipped model, conditioning is
    # simply better: 4.01% against 4.24-4.28% on test-clean, 9.46% against 9.81% on
    # test-other, and bit-reproducible run to run. On `large-v3` the sign flips —
    # conditioning sends the model into a repetition loop on roughly 1.5% of
    # utterances, which is what makes that checkpoint's WER wander between 4.84%
    # and 6.21% across identical runs, and turning it off removes the runaway and
    # makes decoding reproducible.
    #
    # Note what that is *not*: the corpus-average gain from turning it off is 1.05
    # points with a 95% interval of [-2.59, +0.16], more utterances get worse (8)
    # than better (4), and 95.7% of it comes from three clips. This is a knob for
    # not losing a paragraph to a repetition loop, not a knob for lowering WER.
    #
    # It applies to dictation, not only to long recordings: faster-whisper advances
    # to the model's last emitted timestamp rather than by a whole 30s window, so
    # 8-20% of ordinary sub-30-second utterances take a second pass that carries the
    # first pass's text.
    #
    # Measured across the checkpoint ladder on test-other, the benefit shrinks and
    # then reverses: base.en 9.46% on against 9.81% off, small.en 5.59% against
    # 5.70%, medium.en identical output byte for byte, large-v3 4.84-6.21% against
    # 3.82%. So it is a size rule, not a preference -- leave it alone on base.en and
    # small.en, it changes nothing on medium.en, set it false on large-v3 and above.
    #
    # medium.en's zero is the strongest cell in the ladder and the only one that
    # needed no statistics: 20 decodes over both splits -- 5 per arm on test-other
    # at 5.51% and 5 per arm on test-clean at 3.28% -- produced a single distinct
    # hypothesis set per split, so the two arms are not merely equal on average,
    # they are the same text. That is why the rule above is stated as a threshold
    # rather than a trend: the effect does not shrink toward zero at medium.en, it
    # is exactly zero there, and only reappears with the opposite sign on large-v3.
    condition_on_previous_text: bool = True
    # Optional vocabulary/context primed into Whisper as initial_prompt. Helps it
    # spell domain terms and proper nouns it otherwise mis-transcribes. `yazses
    # tune` proposes additions here from the learning corpus.
    initial_prompt: str = ""
    # Recover personal-vocabulary words the recogniser mis-heard, after decoding
    # (#73). `initial_prompt` is Whisper-only, so with `engine = "parakeet"` the
    # personal dictionary is otherwise ignored entirely — this is engine-agnostic
    # and helps Whisper too. OFF by default: it rewrites transcribed text, and
    # that is a thing a user should switch on knowingly.
    vocab_correction: bool = False
    # How many CPU cores the decoder may use. 0 keeps ctranslate2's default, which
    # is "all of them" — a 0.8 s decode measured 4.9 CPU-seconds on a 20-core
    # laptop, because the work is spread across every core. That is the right
    # trade on mains power and the wrong one on battery, where the cost is the
    # core-seconds rather than the wall-clock. Nothing capped it before this.
    cpu_threads: int = 0
    # Decoder beam width. 0 keeps faster-whisper's own default (5). 1 is greedy
    # decoding; it is here so the Adaptive Latency Governor (`[latency]`) can ask for
    # it on a loaded machine, and so a user who wants that trade permanently can take
    # it without one. What the trade actually costs, measured on 200 LibriSpeech
    # utterances per cell (`docs/benchmarks.md`): greedy costs `base.en` 0.38 WER
    # points on clean audio and 1.07 on hard audio, and is 11-16% faster — a smaller
    # speed gain than "greedy" suggests. On `small.en` and clean audio it is *better*
    # (2.53% against 2.66%), so "worse" is a property of the model and the audio, not
    # of beam search. Beams 2, 5 and 8 score identically on `base.en`; the default is
    # 5 because it is the well-trodden setting and beam 2 would save about 20 ms on a
    # five-second burst, which nobody can perceive. Ignored by engines that do not
    # decode with a beam.
    beam_size: int = 0
    # Which Han script Chinese output is written in: "simplified" (简体, mainland)
    # | "traditional" (繁體, Taiwan/Hong Kong) | "" to leave the model's own choice
    # alone. Whisper picks a script per utterance and is not consistent about it,
    # so a mainland user gets Traditional characters back for a large share of
    # correct transcriptions (postprocess/han_script.py has the measurements).
    # Empty by default because the right answer is regional, not universal.
    # Needs the `chinese` extra; without it the setting warns once and no-ops.
    chinese_script: str = ""
    # Conservative Persian Unicode normalisation of the transcript (NFC, Arabic
    # Yeh/Kaf -> Persian Yeh/Keheh, ZWNJ tidying, bidi-control strip; see
    # postprocess/persian_text.py and design/specs/persian-text-and-rtl.md).
    # Off by default: the normaliser changes the text a Persian user already gets,
    # so an upgrade must not switch it on for them. It only acts when
    # `language` is also Persian ("fa"); set on its own it warns once and no-ops.
    persian_normalisation: bool = False
    # Release the speech model after this many seconds without a decode, and load it
    # again on the next press (ADR-029). 0 (default) = never: the model stays loaded
    # for as long as the daemon runs, which is what makes the first word fast. A
    # positive value trades that for memory on a small machine: base.en holds about
    # 190-220 MB once loaded. The reload starts when you press the key and runs while
    # you speak; your audio is recorded either way, but the first words after a long
    # pause arrive a few seconds late, and the tray shows "loading" while they do.
    # Values under a few minutes mean most presses pay the reload. How much memory an
    # unload hands back to the OS is not yet measured: CTranslate2 may keep some of it.
    idle_unload_s: int = 0


@dataclass
class ResidencyConfig:
    # The latency governor's second model (ADR-029): with `[latency]` on, the daemon
    # loads a lighter Whisper model when the CPU is busy and keeps it after. This is how
    # many seconds that extra model stays in memory after its last use before it is
    # released; the next time the governor wants it, it reloads in the background. 0
    # (default) = never release, which is what the daemon did before this key existed,
    # so an install that has not set it is unchanged. The dictation model is never
    # released by this key: `[stt] idle_unload_s` owns that one. Values under a few
    # minutes mean a busy spell pays the reload; the released memory is not yet measured.
    latency_keep_alive_s: int = 0


@dataclass
class HotkeyConfig:
    # "auto" resolves to the platform's default hold-to-talk key (Linux:
    # right_alt, macOS: right_option, Windows: right_ctrl) — a modifier key, so
    # it never collides with normal typing the way the space bar would.
    key: str = "auto"
    hold_threshold_ms: int = 500
    source: str = "default"
    evdev_device: str = ""
    # Optional dedicated *command* key. Empty = single-key mode (commands are
    # auto-detected on the dictation key). When set to a different key, holding
    # it forces command mode: whatever you say is parsed as a command and never
    # typed as literal text (an unrecognised phrase is ignored, not inserted).
    command_key: str = ""
    # "hold" (default) = hold-to-talk: hold the key while you speak, release to type.
    # "toggle" = press once to start dictating, press again to stop and type -- for anyone
    # for whom holding a key is hard or painful. [audio] max_record_seconds still ends a
    # recording left running. Applies to the dictation key only; the command key and
    # [autostop] tap-to-latch stay hold-based (autostop is not used while this is "toggle").
    mode: str = "hold"               # hold | toggle


@dataclass
class AudioConfig:
    sample_rate: int = 16000
    channels: int = 1
    # Hard cap on a single recording; 0 = no cap. Reaching it closes the microphone.
    # A key hold's take is kept and typed when the key is released (never while it is
    # held); a face-switch or biosignal hold's take is typed at once and its later
    # release does nothing. Generous so long dictations aren't cut off mid-sentence;
    # raise further for very long takes.
    max_record_seconds: int = 300
    # Pin the input microphone by name (case-insensitive substring). Empty =
    # follow the OS default input device. Resolved fresh on each recording, so a
    # hotplug that shifts device indices can't break the pin. Set it with
    # `yazses audio use <name>` so a monitor/headset can't silently steal capture.
    device: str = ""
    # Desktop-notify (with action buttons where supported) when the OS default
    # input device changes — so a silent switch that breaks dictation is visible.
    device_change_notify: bool = True
    # Desktop-notify after a run of consecutive silent-discards (the direct
    # "dictation stopped writing" symptom of a mic that switched to a dead source).
    silent_streak_notify: bool = True
    # How many silent-discards in a row trigger the notify + auto-heal.
    silent_streak_threshold: int = 3
    # On a device change / silent streak, automatically switch capture back to the
    # last device that produced usable audio ("last-good"), then notify what changed.
    auto_heal_device: bool = True
    # Cadence of the background default-input-device watcher, in seconds. 0 disables
    # the watcher (the silent-streak detector still works, being on the hot path).
    device_poll_interval_s: float = 3.0
    # While a hands-free feature holds the microphone open (Vocal Morse listening for its
    # entry hum, the Mouth-Sound Switch or the Vocal Joystick while armed), the watcher
    # cannot re-scan the audio devices without briefly closing that stream. It does so
    # every this many seconds, closing the stream for a moment and reopening it; between
    # re-scans it only reads the current default, which on PipeWire already notices a
    # switch. Lower it to notice an unplugged mic sooner on macOS and Windows, raise it if
    # the short gap in the hands-free stream bothers you. 5 to 3600.
    level_stream_rescan_s: float = field(default=30.0, metadata={"min": 5.0, "max": 3600.0})
    # A re-scan waits while you are in the middle of using one of those streams (Morse
    # mode on, a switch scan running, a held joystick vowel), so it never cuts a letter or
    # a highlight short. This is the longest it waits: a backstop for a sound that never
    # ends, such as a fan read as one endless Morse pulse. 10 to 3600.
    level_stream_in_use_max_s: float = field(default=600.0, metadata={"min": 10.0, "max": 3600.0})
    # A hands-free stream counts as "in use" only while it has delivered audio within
    # this many seconds. A microphone unplugged mid-gesture stops delivering, so after
    # this long the frozen gesture no longer holds the re-scan off and the dead device is
    # noticed. 0.5 to 60.
    level_stream_fresh_s: float = field(default=2.0, metadata={"min": 0.5, "max": 60.0})
    # Answer the mic guard's [Re-calibrate]/[Pin this mic]/[Ignore] toast by SAYING one
    # of them (ADR-022, Spec 1). Without this the daemon asks a question about your
    # microphone that can only be answered with a pointer -- and the person seeing it is
    # the one whose dictation just stopped working. OFF by default like the other
    # utterance-consuming guards (`[cmdsafety]`, `[checkdigit]`): it swallows a burst
    # that would otherwise be typed, and that is a behaviour change to opt into.
    voice_answer: bool = False
    # How long the toast stays answerable by voice. Bounded on purpose -- "ignore" is
    # an ordinary word, and an unbounded window arms it for the rest of the session.
    voice_answer_window_s: float = 45.0


@dataclass
class InjectionConfig:
    # How text reaches the focused app. "auto" (default) probes the session:
    # xdotool on X11, ydotool on Wayland (types, so it works in terminals too).
    # "type"/"ydotool" force typing, "clipboard" forces copy+Ctrl+V (instant, but a
    # no-op in terminals where Ctrl+V is literal), "wtype" is Wayland-only and is
    # ignored on X11, and "unicode" is an opt-in Linux XKB/uinput path. `yazses doctor`
    # names the one that will actually be used.
    #
    # "portal" forces the xdg-desktop-portal RemoteDesktop API (inject/portal.py).
    # `auto` already picks it on Wayland when ydotoold is not running, which is
    # the case inside a strictly confined snap; force it when a session has a
    # stale ydotoold socket that wins the probe but cannot actually inject.
    #
    # On **Windows** two values apply: "auto" (SendInput + KEYEVENTF_UNICODE, the
    # default) and "clipboard" (copy + a real Ctrl+V). Use "clipboard" when an
    # application receives the right *number* of characters and every one of them
    # is wrong -- rows of "?", "-" or "." instead of the words. Microsoft documents
    # both causes: an ANSI window has each character converted to the active ANSI
    # codepage ("?" for anything it cannot represent), and a text service that does
    # not unpack the synthesised VK_PACKET keystroke runs it through the keyboard
    # layout instead. Pasting bypasses both. `yazses inject -d 5 --diagnose "test"`
    # says which window you are actually typing into and whether it is ANSI.
    backend: str = "auto"
    # Whether `auto` may select the RemoteDesktop portal on Wayland.
    # "ask" (default) | "allow" | "deny".
    #
    # OFF by default, deliberately: the portal makes the desktop show a
    # screen-sharing indicator for as long as the session is open, and switching
    # that on for somebody -- in an application whose whole promise is that nothing
    # leaves the machine -- is not a default to take on their behalf. With "ask",
    # dictation uses the clipboard fallback and YazSes offers the choice instead.
    #
    # Three things already count as consent and are NOT affected by this key, so no
    # working install is regressed: naming `backend = "portal"`, an existing restore
    # token on disk (you answered the dialog before), and a strictly confined snap,
    # for which the portal is the only way to type on Wayland at all.
    portal_consent: str = "ask"
    # Seconds of idle before the portal session is closed; 0 keeps it open forever.
    #
    # The one place this file deliberately ships a feature "on": defaulting to 0
    # would ship the indicator sitting in the top bar for the daemon's whole life,
    # which is the complaint this key exists to answer. Re-opening replays the
    # restore token, so it costs a round trip on the first burst after idle and no
    # new dialog. Set 0 if you prefer the session pinned open.
    portal_idle_release_s: int = 60
    fallback_to_clipboard: bool = True
    # Successive hold-to-talk bursts within this window are treated as one
    # continuous dictation: a separating space is prepended to the next burst
    # so words don't glue together at the boundary (postprocess/spacing.py).
    # 0 disables continuation spacing entirely.
    continuation_window_ms: int = 30000
    # "No text target" guard: what to do when you dictate with no editable field focused
    # (so the text would be typed into the wrong place / nowhere). "clipboard" (default) —
    # copy the transcript to the clipboard + notify instead of typing; "warn" — notify but
    # still type; "off" — no guard. Detection is AT-SPI when available (precise; needs
    # python3-pyatspi), else a best-effort X11 focus check. Only acts on a *confident* "no
    # target", so it never drops normal dictation.
    target_guard: str = "clipboard"
    # Typing speed: milliseconds per typed character for the keystroke backends. -1
    # (default) keeps each backend's own pacing, which is what every install had before
    # this key: xdotool `--delay 12`, ydotool 1.x `-d 6 -H 6`, ydotool 0.1.x
    # `--key-delay 6`, wtype no `-d` (its own 0). A value 0-200 replaces it: xdotool
    # `type --delay N`; ydotool 1.x splits N into key delay + hold (`-d ceil(N/2)
    # -H floor(N/2)`, so 12 is today's 6/6); ydotool 0.1.x, which has no hold, gets
    # `--key-delay ceil(N/2)`; wtype `-d N` (wtype refuses `-d 0`, so 0 sends no `-d`,
    # its own unpaced default). Applies to typed text only -- key combos, backspaces
    # and the clipboard paste keep their pacing -- and the portal and Windows/macOS
    # backends ignore it. Pacing is nearly all of the time after the decode: at 12 ms
    # a 150-word dictation takes ~9 s to appear, and halving the delay halves that.
    # The trade-off: some applications, toolkits and remote sessions drop or reorder
    # keys when they arrive too fast, worst at 0. Try 4-6 and check that a long
    # dictation arrives intact before going lower. Outside -1..200 -> a warning and
    # the default.
    type_delay_ms: int = field(default=-1, metadata={"min": -1, "max": 200})


@dataclass
class GeneralConfig:
    log_level: str = "INFO"
    # Periodically ask whether a newer YazSes has been released and, if so, say
    # so once with the exact steps to update.
    #
    # OFF by default, and it must stay that way: this is the only thing in YazSes
    # that reaches the network on its own, and "nothing leaves the machine" is the
    # product. A background check tells github.com/PyPI your IP and that you run
    # this tool. Nothing about your voice, audio, text or config is ever sent —
    # the request is a plain "what is the latest version" GET — but it is still an
    # outbound connection the user has to choose. Turn it on with
    # `yazses features enable update-check`.
    update_check: bool = False
    update_check_interval_hours: int = 24


@dataclass
class StreamingConfig:
    # Disabled by default for two independent reasons.
    #
    # Correctness: live-partial injection corrects on commit with BackSpaces
    # (inject/streaming.py), which delete the user's own text if the caret or
    # the focus moved during the hold. Batch transcribe-on-release is the
    # reliable, higher-accuracy path proven by tools like nerd-dictation and
    # faster-whisper-dictation.
    #
    # Latency: streaming does NOT make the final text arrive sooner — commit()
    # re-decodes the whole utterance anyway, now competing with a decode loop
    # running every partial_interval_ms. Measured (benchmark/bench_streaming.py,
    # n=15 real-time-fed utterances): speech-end -> final text 0.92 s -> 1.22 s on
    # tiny.en, and 1.42 s -> 2.21 s on base.en. Worse, on base.en the rolling
    # decode cannot keep up with the audio, so LocalAgreement confirmed no prefix
    # at all before release in 9 of 15 utterances (0 % visible at release, vs 72 %
    # on tiny.en). Streaming is only a win on tiny.en.
    #
    # Those figures have no public artifact. huggingface/benchmarks/data/
    # streaming_latency.csv is a different run (2026-08-23, load average 24):
    # median 1.38 s -> 2.37 s on tiny.en and 4.02 s -> 7.61 s on base.en, no
    # partial before release in 12 of 15 base.en utterances, 59 % visible on
    # tiny.en. Same direction, different numbers.
    #
    # Opt back in with [streaming] enabled = true.
    enabled: bool = False
    partial_interval_ms: int = 300
    partial_marker: str = ""


@dataclass
class DisfluencyConfig:
    enabled: bool = True
    filler_words: list[str] = field(default_factory=lambda: [
        # "err" is deliberately absent: it is an ordinary English verb
        # ("to err is human", "err on the side of caution"), so stripping it by
        # default deleted real words mid-sentence (issue #125). Users who really
        # do hesitate with "err" can add it back to [filters.disfluency].
        #
        # like / right / sort of / kind of / actually are deliberately absent
        # too (issue #146): each is a genuine filler in some positions and
        # load-bearing content in others. Stripping them by default turns hedges
        # into facts, drops predicates ("not right" → "not"), and erases
        # correction markers. Users who want aggressive filler removal can add
        # them back under [filters.disfluency].
        #
        # `basically` and `literally` were removed for the same reason (issue
        # #236): "it seems basically correct" is a hedge and "it seems correct"
        # is a claim, and "the value is literally zero" asserts a precision that
        # "the value is zero" does not. The #146 test applies to them exactly —
        # they were simply missed when it was applied to the others.
        "um", "uh", "er", "ah", "hmm", "you know",
        "i mean", "okay so",
        "so um", "so uh",
    ])
    self_correction_triggers: list[str] = field(default_factory=lambda: [
        "no wait", "delete that", "scratch that", "never mind",
        "forget that", "strike that",
    ])  # Saying one of these discards everything before it in the same burst. They are
        # also ordinary English, so a trigger is treated as prose -- and the sentence is
        # typed whole -- when the word immediately before it is a negation ("do not
        # delete that branch"), a governing verb ("you should never mind the warning"),
        # an article or possessive ("the no wait policy", "your delete that habit"), a
        # reporting verb ("she said no wait for the batch"), or a copula ("there is no
        # wait time"). Only that one word is consulted, so "they told me scratch that
        # plan" is still rolled back. Remove a phrase from this list if you dictate it
        # in prose more often than you use it to correct yourself.
    # v0.8.0 — Dysfluency-Friendly Mode collapse pass (ADR-015); off by default.
    collapse_repetitions: bool = False      # b-b-because / b b because / the the the
    collapse_prolongations: bool = False    # sooo -> so
    prolongation_min_run: int = 3           # letter-run length that triggers collapse
    repetition_max_fragment_len: int = 2    # max length of a stutter "fragment"
    llm_enabled: bool = False
    llm_endpoint: str = "http://localhost:11434"
    # Refuse an `llm_endpoint` that is not loopback. Cleanup sends *transcribed
    # text* to the endpoint, so a remote host here would carry dictation off the
    # machine — which AGENTS.md rule 1 ("nothing leaves the machine") forbids by
    # default. Setting this true is the deliberate, documented opt-out; the
    # daemon warns on every start while it is on.
    llm_allow_remote_endpoint: bool = False
    # Local GGUF model path for offline cleanup; empty falls back to the Ollama
    # HTTP endpoint above. Mirrors the Rust v1.0 [cleanup] feature for the
    # Python path (kept in parity until v1.0 GA).
    llm_model: str = ""
    # The model name sent to the `llm_endpoint` server (e.g. "llama3.2:3b" for
    # Ollama). Empty keeps the historical "qwen2.5:1.5b", so an install that never
    # set it sends exactly what it sent before this key existed.
    llm_endpoint_model: str = ""
    # The request shape `llm_endpoint` speaks: "ollama" (POST /api/generate) or
    # "openai" (POST /v1/chat/completions -- llama-server, LM Studio, vLLM, and
    # Ollama's own compatibility route). Either way the endpoint must be loopback
    # unless `llm_allow_remote_endpoint` is set; this key does not change that.
    llm_api: str = "ollama"
    # The default asks for paragraph breaks, but line breaks the model adds under it
    # are typed as spaces, because a typed newline is Return. Only an edited prompt
    # (or an app-profile prompt) that asks for lines lets the model add them.
    llm_system_prompt: str = (
        "Reformat only. Do not add facts and do not remove information. "
        "Preserve every proper noun, number, code identifier, and URL exactly "
        "as given. Fix capitalization, punctuation, and paragraph breaks; do "
        "not change word choices. Output ONLY the reformatted text with no "
        "preamble, no explanation, and no markdown fences."
    )
    llm_max_tokens: int = 256
    llm_timeout_ms: int = 2000
    llm_min_length_ratio: float = 0.5
    llm_max_length_ratio: float = 2.0


@dataclass
class FiltersConfig:
    disfluency: DisfluencyConfig = field(default_factory=DisfluencyConfig)


@dataclass
class AccessibilityConfig:
    min_silence_ms: int = 500
    # Silence prepended before STT decode, and the size of the (deliberately unfed)
    # pre-speech ring buffer. Measured on 200 LibriSpeech utterances with the leading
    # room tone trimmed away: with the onset intact it changes nothing, every lead
    # from 0 to 1000 ms landing inside the run-to-run noise band. It matters only
    # when the key was caught late and speech is actually missing, and there it
    # changes sign -- with 40 ms of speech gone it recovers 6 opening words in 200,
    # with 120 ms gone it loses 11. Silence cannot reconstruct audio that was never
    # captured; 300 ms is kept because it is the better half of that trade in the
    # near-miss case and costs nothing when there is no miss at all.
    pre_speech_padding_ms: int = 300
    vad_source: str = "default"
    vad_threshold: float = 0.01
    # Before decoding a burst that cleared `vad_threshold`, ask a speech detector (Silero,
    # bundled with faster-whisper) whether there is any speech in it, and discard the burst
    # if there is none. Loudness cannot tell a talker from a fan, and Whisper answers a
    # burst of fan with the words it was primed with (#598: "The app is called YazSes.").
    # Fails open: a detector that cannot run decodes as before. Skipped in Whisper /
    # Low-Effort mode, Dysfluency-Friendly mode and the sotto-voce command channel. Set
    # false if quiet speech is being discarded as "no speech".
    speech_presence_check: bool = True
    # v0.8.0 — Dysfluency-Friendly Mode master preset (ADR-015): enables the
    # disfluency collapse pass and widens onset padding. Off by default.
    dysfluency_friendly: bool = False
    # v2 — Read-Back Loop (spec-read-back-loop): speak the final transcript back
    # via offline TTS so dictation can be verified by ear. "off" (default) |
    # "final" (P1: read the final transcript) | "confirm" (P2: full yes/no/redo
    # loop). Requires [tts] enabled. confirm_timeout_s is the P2 listen window.
    read_back: str = "off"
    confirm_timeout_s: float = 6.0


@dataclass
class TtsConfig:
    """v2 — offline text-to-speech for the Read-Back Loop (spec-read-back-loop).

    OFF by default (ADR-011): nothing is imported or downloaded unless ``enabled``.
    Permissive engines only — Kokoro-82M (Apache-2.0, default) / MeloTTS (MIT) /
    KittenTTS (Apache-2.0); GPL Piper fork and XTTS are excluded. The TTS deps live
    in the optional ``tts`` extra (kokoro-onnx, onnxruntime, soundfile).
    """
    enabled: bool = False
    engine: str = "kokoro"            # kokoro | melo | kitten
    voice: str = "default"
    model_path: str = ""              # override; empty => auto-resolved/downloaded
    voices_path: str = ""             # Kokoro voices file; empty => auto-resolved
    sample_rate: int = 24000          # Kokoro native rate
    speed: float = 1.0
    max_readback_chars: int = 600     # truncate very long bursts with "…"
    # v2.2 Wave F — Personal Read-Back Voice (ADR-v2-042). OFF by default.
    clone_voice: bool = False         # read back in a clone of the user's own voice
    clone_backend: str = "openvoice"  # openvoice (permissive) | f5 | xtts (non-commercial, opt-in)


@dataclass
class CommandsConfig:
    enabled: bool = True
    # Which editor's keys a spoken command sends. Read only when `editor_profiles`
    # is on: "auto" follows the focused application; default, vscode, jetbrains or
    # sublime pins that profile for every application (commands/profiles.py).
    profile: str = "auto"
    # Spoken Tier-1 grammar; explicit language can decouple commands from STT.
    # "auto" follows [stt] language; an explicit value overrides it.
    language: str = "auto"  # auto | en | zh
    custom: list[dict] = field(default_factory=list)
    # v0.4.0 — Tier 2 SLM intent routing (ADR-v04-001)
    slm_model_path: str = ""          # path to GGUF file; empty = disabled
    slm_confidence_threshold: float = 0.75
    # v0.4.0 — LSP context injection (ADR-v04-002)
    lsp_enabled: bool = False
    lsp_editor: str = "auto"          # auto | neovim | vscode
    # v1.4.0 — spoken punctuation/formatting in dictation ("comma", "new line").
    # Off by default: these words also occur in ordinary speech.
    voice_punctuation: bool = False
    # Offline Command Mode (#99): with a selection and the command key held,
    # "make this shorter" rewrites it in place using the LOCAL model configured
    # under [filters.disfluency]. OFF by default — it replaces text the user
    # already wrote, which is not something to switch on for them.
    # Linux only: Windows and macOS cannot read the selection, so it is refused there.
    rewrite: bool = False
    # Seconds a local rewrite may take before it is abandoned and the selection
    # left alone. A stalled model must not hold the dictation pipeline.
    rewrite_timeout_s: float = 20.0
    # v2.4 Wave H — Emoji & Symbol by Voice (ADR-v2-055): "shrug emoji"→🤷, "right arrow"→→.
    # Off by default: the names also occur in ordinary speech.
    symbols: bool = False
    # v2.4 Wave H — Mid-Utterance Self-Repair (ADR-v2-058): "email Sarah no I mean Sara"→"Sara".
    # Off by default: editing phrases also occur in ordinary speech.
    self_repair: bool = False
    # v2.0.0 Wave A — Spoken Edit Mode (ADR-v2-003): open-ended voice editing of the
    # last-injected span ("change X to Y", "delete the last sentence"). Command-key
    # gated to avoid dictate-vs-command ambiguity. OFF by default.
    spoken_edit: bool = False
    # Allow destructive spoken edits (delete last sentence/words). OFF by default;
    # when on, a destructive edit still updates the ledger so "scratch that" undoes
    # it. Requires spoken_edit. (ADR-v2-003)
    spoken_edit_destructive: bool = False
    # Editor command profiles: send the keys the focused editor binds — Ctrl+Y, not
    # Ctrl+Shift+K, to delete a line in a JetBrains IDE — and refuse a command the
    # editor has no safe key for. OFF by default; off, every application gets the
    # VS Code-style keys. The focused app is read via AT-SPI or X11 xdotool on Linux,
    # the frontmost app's bundle id on macOS, the foreground program's name on Windows.
    editor_profiles: bool = False


@dataclass
class LearningConfig:
    """v0.5.0 — opt-in self-improvement loop (ADR-012).

    OFF by default to honour ADR-011 (zero telemetry, no transcript persistence).
    When enabled, each dictation event is captured to a local, encrypted corpus
    (text stages + optional source audio) that never leaves the machine. The
    `yazses tune` command turns that corpus into proposed config diffs.
    """
    enabled: bool = False
    capture_audio: bool = True
    retention_days: int = 30
    max_corpus_mb: int = 500
    # Larger model used by `yazses tune` to re-transcribe captured audio and
    # produce pseudo-ground-truth for error detection.
    tune_model: str = "small.en"
    # Regexes scrubbed (replaced with [REDACTED]) from text before it is stored.
    redact_patterns: list[str] = field(default_factory=list)
    # v2.3 Wave G — Corpus Voiceprint Scrub (ADR-v2-048): speaker-anonymize stored clips.
    anonymize_audio: bool = False
    anonymize_strength: float = 1.08
    # Edit capture (signal b): after a dictation, read the editor line back and
    # record what you changed in place. Opt-in, editor-bridge only (NO keystroke
    # logging). Currently supports Neovim via a --listen socket.
    capture_edits: bool = False
    edit_capture_delay_s: float = 8.0
    editor_socket: str = ""           # e.g. nvim --listen /tmp/nvim.sock; empty = disabled


@dataclass
class MacrosConfig:
    """v2 — Say-Macro: user-programmable voice macros (spec-say-macro).

    OFF by default per ADR-011. When enabled, triggers and expansions are read
    from a dedicated ``macros.toml`` (sibling of config.toml); this section only
    carries the switches. P1 supports ``text`` and ``snippet`` expansions matched
    by whole-utterance exact match; OS-action chains land in P2.
    """
    enabled: bool = False
    path: str = "macros.toml"         # relative to config dir, or absolute
    author: str = ""                  # value substituted for ${author}


@dataclass
class ReviseConfig:
    """v2 — Mid-Thought Undo (spec-mid-thought-undo), P1 template layer.

    "scratch that" / "delete that" delete the last YazSes-injected dictation
    burst via backspaces (works in any text field). On by default with the rest
    of the command grammar; open-ended "no, make it X" rewrite is deferred to P2.
    """
    enabled: bool = True


@dataclass
class GazeConfig:
    """v2 — Glance-Type (spec-glance-type), P1 look-to-pane (design/v2-cognitive-layer §3.3).

    Glance at a coarse screen zone to target where the next dictation lands. Webcam
    gaze is coarse (~3-5 cm), so this is look-to-PANE, not look-to-caret. OFF by
    default; needs a webcam + a one-time calibration. The gaze backend lives in the
    optional ``gaze`` extra (l2cs-net + mediapipe + opencv); frames are processed
    in-RAM during a hold and never stored or sent (ADR-011).
    """
    enabled: bool = False
    backend: str = "mediapipe"        # mediapipe (light, offline) | l2cs | none
    model_path: str = ""              # override the mediapipe model asset; "" = auto-download
    zones: str = "grid3x3"            # grid3x3 | grid2x2 | windows
    camera_index: int = 0
    calibration_points: int = 9
    confidence_min: float = 0.5
    # v2.0.0 Wave C — Gaze-Routed Dictation (ADR-v2-010): route the next dictation
    # to the looked-at window (else the focused window), and confirm destructive
    # gaze-routed actions since coarse gaze can misroute. Off by default.
    route_dictation: bool = False
    confirm_destructive: bool = True
    # Gaze deixis (2026-08): in command mode, "close this" / "focus that" /
    # "minimize this" act on the window the gaze snapshot says you are looking
    # at. Sub-flag of the (opt-in) gaze feature; destructive actions honour
    # confirm_destructive above via an actionable confirm toast.
    deixis: bool = True
    # Recovery hierarchy (ADR-v2-148): when gaze could not choose a window and the target is
    # only the focused one, a destructive deixis action ("close this") is REFUSED, with
    # feedback, instead of closing the focused window. Off keeps ADR-v2-010's behaviour (run on
    # the focused window). The hands-free preset turns it on; so can you, by hand.
    refuse_destructive_fallback: bool = False


@dataclass
class GazeRefineConfig:
    """Implicit gaze calibration from ordinary mouse clicks (#101, #397, #398).

    Pairs each desktop click with the gaze sample from just before it, refines the
    gaze-to-screen map from those pairs, and promotes the refinement only if it beats the
    explicit calibration on held-out clicks. Never worse than the wizard: a loss, a tie,
    too little data, a changed monitor layout or a failed write all leave the saved
    calibration byte-for-byte as it was, and `yazses gaze rollback` restores the previous
    one exactly after a promotion.

    OFF by default, and doubly opt-in: it holds the camera open (through the shared
    `[perception]` source) and listens for clicks while on. It needs `[perception]`
    enabled, gaze on the same camera, a verified calibration for this desktop, and a
    platform click observer (X11, Windows and macOS have one, not yet tried on real
    hardware; Wayland has none, so there it explains why it is dormant). Only coordinates, timestamps and gaze numbers are used: no screenshot,
    window title, typed text or frame, and nothing is kept past the session but the
    promoted map.

    **Every number below is an unmeasured starting value**, not a finding. The aim latency
    and look-back in particular are what the field evidence for #104 is meant to set.
    """
    enabled: bool = False
    click_latency_ms: int = 100       # gaze sample aimed at this long before the click
    lookback_ms: int = 500            # oldest gaze sample a click may be paired with
    min_confidence: float = 0.5       # eye-agreement floor for a pair (and a held-out pair)
    min_train_samples: int = 30       # accepted training pairs before a comparison
    min_holdout_samples: int = 10     # held-out pairs before a comparison
    holdout_every: int = 4            # every Nth pair is held out of training (2 or more)
    min_improvement_px: float = 1.0   # held-out error the candidate must save to promote
    evaluate_every: int = 10          # compare after this many new accepted pairs
    max_holdout_samples: int = 200    # bound on retained held-out pairs


@dataclass
class FacegestureConfig:
    """Face-gesture switch access — a held facial movement as the hotkey (#102).

    The switch-access half of the hands-free bundle: MediaPipe's FaceLandmarker (the
    model Glance-Type already downloads) reports 52 blendshape activations per frame,
    and one of them becomes the key you hold. For someone who can speak but cannot
    press a key, this is the activation source that needs no hardware beyond the
    webcam already in the lid — eViacam and Google Project Gameface, the two tools
    that used to cover this on Linux, are unmaintained and archived respectively.

    OFF by default; needs a webcam + the ``gaze`` extra (opencv + mediapipe). Frames
    are processed in-RAM and never stored or transmitted (ADR-011).

    **Stuck-open guard.** A face whose resting score is at or above ``release_threshold`` fires
    once and never lets go: a microphone open indefinitely. ``max_hold_s`` (0 = off, the shipped
    state) releases a hold that has lasted that many seconds, once, with a logged reason; the
    switch re-arms only after it has read a score BELOW ``release_threshold``. It is off by
    default because a face-only user's long dictation is a legitimate long hold; ``[audio]
    max_record_seconds`` already closes the microphone at its cap and types the face-switch
    take at once (the later release does nothing), so the microphone is bounded either way;
    this only lets the switch itself let go sooner.
    ``yazses doctor`` and ``yazses facegesture calibrate``
    name the underlying cause whenever a saved resting level sits at or above the release.
    """
    enabled: bool = False
    gesture: str = "jaw_open"         # jaw_open | brow_raise | mouth_pucker | smile | eyes_closed
    mode: str = "full_text"           # full_text (dictate) | command (force command mode)
    camera_index: int = 0
    model_path: str = ""              # override the FaceLandmarker asset; "" = auto-download
    hold_threshold: float = 0.5       # open the mic at/above this blendshape score
    release_threshold: float = 0.35   # close it below this one (must be lower — hysteresis)
    min_hold_frames: int = 3          # frames above hold_threshold before the mic opens
    min_release_frames: int = 2       # frames below release_threshold before it closes
    fps: int = 15                     # camera sampling rate (1..60)
    # Calibration and confidence (EYE-FACE-001). All three are dormant defaults: an install
    # that sets none of them runs exactly the absolute-threshold switch it always did.
    use_baseline: bool = False        # normalise the score against `yazses facegesture calibrate`
    confidence_floor: float = 0.0     # 0..1; frames below it never count toward a hold (0 = off)
    refractory_frames: int = 0        # frames after a release before a new hold may begin
    max_hold_s: float = 0.0           # seconds: release a hold open this long, once (stuck-open guard; 0 = off)
    # Camera sharing (#922), dormant: by default the own-capture path holds the webcam for the
    # daemon's whole life, so a video-call app cannot open it. With `release_when_idle` the
    # camera is released after `idle_timeout_s` seconds with no face seen, and reopened by a
    # short probe every few seconds (a busy camera is retried, never fought over). `yazses
    # camera off` and a covered camera still win: nothing is probed or reopened while either
    # holds the camera. Cost: each probe holds the camera for about 3 s every 10 s or so, roughly
    # a quarter of the released time, so a call app that opens it in that window finds it busy
    # and may fail to start; this suits users who tolerate that. Ignored when the camera is the
    # shared `[perception]` source, which owns the device itself.
    release_when_idle: bool = False
    idle_timeout_s: float = 60.0      # seconds without a face before the camera is released (> 0)
    # Active-level calibration (EYE-FACE-004), dormant: `yazses facegesture calibrate --active`
    # (and `--talk`) store your own levels; with `use_active_levels` the hold/release thresholds
    # are derived between them per gesture, or left as written (reason logged) when rest, active
    # and speech cannot be separated by a margin. The fractions are unmeasured starting values.
    use_active_levels: bool = False   # derive hold/release from your rest + active (+ talk) levels
    active_hold_fraction: float = 0.5     # how far up the rest-to-active span hold sits (<= 0.8)
    active_release_fraction: float = 0.25  # how far up it release sits (must be below hold)
    # Switch mappings (EYE-FACE-002). `gesture` + `mode` above stay the one hold-to-talk
    # binding; each entry here ADDS another, as `[[facegesture.switches]]` tables with
    # `gesture` (a gesture name) and `intent` (hold_to_talk | hold_to_command | select |
    # confirm | cancel | pause_pointer | none). Empty = the single-gesture install, unchanged.
    switches: list[dict] = field(default_factory=list)


@dataclass
class PerceptionConfig:
    """Shared camera perception — one webcam owner for every camera feature (ADR-v2-145).

    Glance-Type gaze and the Face-Gesture Switch each open their own camera and
    their own FaceLandmarker today, and nothing arbitrates between them: enable
    both and whichever starts second meets "device already busy". This section
    switches on the single owner that replaces that (src/yazses/perception/), where
    the first feature to ask opens the camera once, every other feature shares that
    same observation, and the last one to let go closes it.

    OFF by default, and enabling it alone opens nothing: the lifecycle is driven by
    consumers, so zero consumers means zero camera opens. Glance-Type gaze is the
    first consumer (#396): with this on, a MediaPipe gaze backend whose
    ``[gaze] camera_index`` matches ``camera_index`` here takes a lease instead of
    opening a camera of its own, and the camera opens on its first gaze sample, as
    before. With it off, gaze and the face switch keep the path they have always had,
    so an existing install is unchanged. Frames are processed in-RAM inside the
    source and never reach a signal, a log or a file (ADR-011).
    """
    enabled: bool = False
    camera_index: int = 0             # which camera the one owner opens
    fps: int = 15                     # shared sampling rate, clamped to 1..60


@dataclass
class CameraConfig:
    """Which camera every camera feature uses (#924) -- the one shared choice.

    Written by ``yazses camera use``. Dormant by default: with ``index = -1`` (not chosen)
    nothing changes and each of ``[gaze]``, ``[facegesture]`` and ``[perception]`` keeps
    using its own ``camera_index``. Once ``index`` is 0 or more it overrides all three at
    load time, so they cannot disagree. Turning the camera off is deliberately **not** a
    setting here: it is a session-only action, never persisted.

    ``device`` is the stable handle of the chosen camera (the Linux ``/dev/v4l/by-id``
    path, otherwise the camera name) and ``index`` the number it had when chosen. At daemon
    start, and in the gaze and face-switch commands, the handle is looked up again
    (src/yazses/perception/saved.py) and the index it has now is opened. When it is
    missing or two cameras answer to it, ``index`` is used and the log, ``camera status``
    and the tray say so. The lookup only reads ``/sys/class/video4linux``; a system without
    it (macOS, Windows, the BSDs) opens ``index`` without looking.

    ``cover_detection`` (#923, off by default) releases a camera that is covered -- a
    privacy shutter or switch the hardware reports, frames that stay black and even for a
    few seconds on a feature that reads the camera continuously, or black frames over
    several key holds on gaze's own camera, confirmed by a short look -- and takes it back
    when it is uncovered. The frame thresholds are not yet measured across webcams
    (src/yazses/perception/cover.py).
    """
    device: str = ""                  # stable id of the chosen camera; "" = none chosen
    index: int = -1                   # its index when chosen; -1 = not chosen (legacy keys apply)
    cover_detection: bool = False     # release a covered camera (privacy shutter), resume when uncovered


@dataclass
class CocktailConfig:
    """v2 — Cocktail Filter (spec-cocktail-filter), P1 personal-VAD gate (§3.2).

    Drop audio frames that aren't the enrolled target speaker, so an interfering
    voice never enters the transcript. OFF by default; requires an enrolled
    voiceprint (else dormant). ``mode="suppress"`` (P2) is gated on an open model.
    """
    enabled: bool = False
    mode: str = "gate"                # gate (P1) | suppress (P2, gated on a model)
    target_threshold: float = 0.5     # per-window target-speaker cosine score to keep
    # The window the gate scores. 500 ms is NOT a recommendation -- it is the value
    # live testing on 2026-06-19 measured as broken, kept only because the feature
    # ships off and `features enable cocktail` refuses without `--force`. At this
    # granularity ECAPA scores the *enrolled speaker* low against their own
    # voiceprint, so any threshold strict enough to reject another voice rejected
    # ~90% of the user's own speech (a 5 s utterance left one surviving window).
    # design/v2-cognitive-layer/02-cocktail-filter.md says revisit only with
    # 1-1.5 s windows plus a much lower threshold tuned live, cohort scoring, or a
    # real target-speaker model -- so this is deliberately not "fixed" by guessing a
    # bigger number, which would swap a known-bad default for an unmeasured one.
    window_ms: int = 500


@dataclass
class PersonalizeConfig:
    """v2 — Voiceprint Mind (spec-voiceprint-mind), P1 biasing (§3.1).

    Personalize STT to the user. P1 (this): compose ``initial_prompt`` from the user
    vocabulary + frequent personal n-grams mined from the corpus — nearly free, no
    training. P2 (``lora``): an opt-in nightly LoRA personal fine-tune (train→merge→
    ct2-convert), gated on a held-out WER win. OFF by default.
    """
    enabled: bool = False
    bias_from_corpus: bool = True
    max_prompt_terms: int = 64
    lora: bool = False                # P2 master switch (training is heavy)
    lora_base_model: str = "small.en"
    lora_min_events: int = 200
    lora_min_improvement: float = 0.03  # min held-out relative WER win to apply (ADR-v2-021)


@dataclass
class PolyglotConfig:
    """v2 — Polyglot Switch (spec-polyglot-switch), P0 scaffolding (§3.4).

    Transcribe code-switched speech for one configured pair (e.g. "fa-en"). Needs a
    trained CS adapter (stock Whisper can't code-switch); dormant until ``adapter_path``
    is set. OFF by default.
    """
    enabled: bool = False
    pair: str = ""
    adapter_path: str = ""
    lid: str = "segment"
    mer_gate: float = 0.0


@dataclass
class VoiceprintConfig:
    """v2 shared infra — speaker enrollment + embedding (design/v2-cognitive-layer).

    A one-time enrollment produces a speaker embedding (d-vector) used by
    Cocktail Filter (target-speaker gate) and Voiceprint Mind (personalization).
    OFF by default; the embedder lives in the optional ``voiceprint`` extra and is
    imported only when enabled. The embedding is biometric → stored only in the
    encrypted learning corpus (ADR-012), never plaintext, never leaves the machine.
    """
    enabled: bool = False
    backend: str = "ecapa"            # ecapa (speechbrain) | resemblyzer
    enroll_seconds: float = 25.0      # speech captured during enrollment
    multi_profile: bool = False       # v2.1 Wave E — N-way per-speaker routing (ADR-v2-028)
    profile_min_similarity: float = 0.5  # min cosine to switch to a matched profile


@dataclass
class PunchInConfig:
    """v2 — Punch-In (spec-punch-in), P1 alignment core.

    Re-speak a phrase to correct a span; the daemon/UI surfaces the top aligned
    candidates to confirm (not auto-splice) because pure respeak fixes only ~35%
    (Suhm 2001). OFF by default; the interactive re-record + confirm flow is P2.
    """
    enabled: bool = False
    min_score: float = 0.5            # minimum difflib similarity to surface a span
    max_candidates: int = 3
    record_seconds: float = 4.0       # re-record window for the respoken phrase


@dataclass
class EndpointConfig:
    """v2 — Ghost Ahead -> endpoint anticipation (spec-ghost-ahead), P1 core.

    Predicts *when* the speaker stops (stable partial + trailing silence) to hide
    release latency. OFF by default; the authoritative transcript always stays on
    real hold-release. Phase 1 = harmless pre-warm (eager decode on endpoint);
    speculative finalize (Phase 2) stays gated behind ``speculative_finalize``.
    """
    enabled: bool = False
    min_silence_s: float = 0.3
    stable_updates: int = 2
    prewarm: bool = True              # Phase 1: eagerly decode the buffer on endpoint
    speculative_finalize: bool = False  # Phase 2 (gated): decode early, discardable
    debounce_ms: int = 500           # min gap between endpoint fires (anti-thrash)
    prefix_stable_ms: int = 400      # confirmed prefix unchanged this long = content flat
    falling_window_ms: int = 250     # window over which trailing energy must be falling


@dataclass
class ProsodyConfig:
    """v2 — Prosody Ink (spec-prosody-ink), P1 wired into the dictation pipeline.

    Maps vocal prosody to text formatting: a long inter-word pause becomes a
    paragraph break (Phase 1, no acoustic dep), vocal emphasis becomes bold
    (Phase 2, needs the ``prosody`` extra → parselmouth). OFF by default; batch +
    dictation only. ``format="none"`` keeps the universal pause→¶ whitespace but
    suppresses emphasis (no portable way to express bold in plain text). The
    pitch→question signal stays gated behind ``experimental_pitch_question`` and
    is never built into Phase 1 (acoustically unreliable, ~64.6%; PMC2631211).
    """
    enabled: bool = False
    format: str = "none"              # none | markdown
    pause_paragraph_ms: int = 700     # inter-word gap (ms) at/above which a ¶ is inserted
    # v2.0.0 Wave A — pause→sentence punctuation (ADR-v2-002). 0 disables; when >0, a gap
    # at/above this (but below pause_paragraph_ms) inserts a sentence-ending period.
    pause_sentence_ms: int = 0
    emphasis_enabled: bool = True     # bold prominent words (only when format renders bold)
    emphasis_sensitivity: float = 0.65  # 0..1; higher = fewer, surer bolds (precision bias)
    experimental_pitch_question: bool = False
    max_latency_ms: int = 150         # latency valve: above this, log + degrade to pause-only


@dataclass
class RemoteConfig:
    default_host: str = ""
    ssh_port: int = 22
    agent_port: int = 9875
    key_file: str = ""


@dataclass
class EmgConfig:
    """v0.4.0 — EMG silent speech backend (ADR-v04-003).

    v0.4.1 adds ``ble_address`` for wireless BLE transport (same YESP protocol).
    Set either ``device_port`` (USB serial) or ``ble_address`` (BLE), not both.
    """
    device_port: str = ""             # e.g. /dev/ttyUSB0; empty = disabled
    baud_rate: int = 115200
    ble_address: str = ""             # e.g. "AA:BB:CC:DD:EE:FF"; empty = disabled
    mode: str = "command"             # command | full_text
    command_map: dict[str, str] = field(default_factory=dict)


@dataclass
class OverlayConfig:
    """v0.5.0 — futuristic on-screen voice-activity indicator.

    A standalone ``yazses-overlay`` process (separate from the daemon, which is
    blocked by the hotkey loop) draws an animated "sonar" — concentric rings that
    expand near the cursor and pulse with your live mic level while you dictate.
    It is a thin IPC client that polls the daemon's ``status`` RPC, so either the
    Python or the Rust daemon can drive it. Requires PySide6 (the ``desktop``
    extra), which ``yazses features enable overlay`` installs for an end user.
    """
    # Optional, off by default: on native Wayland (Ubuntu/GNOME) the compositor gives a new
    # window keyboard focus, so the overlay can swallow the dictated text. See
    # docs/troubleshooting.md. Opt in with `yazses features enable overlay`.
    enabled: bool = False            # auto-launch the overlay with the daemon
    style: str = "sonar"             # reserved for future styles
    position: str = "cursor"         # cursor | bottom_center | top_center | corner
    react_to_voice: bool = True      # amplitude-driven vs state-only self-animation
    accent: str = "#00e5ff"          # ring colour (neon cyan)
    size_px: int = 220               # overlay window square size
    fps: int = 60                    # render tick rate
    cursor_offset_px: int = 28       # offset from the pointer so it isn't under the caret
    # auto | on | off. `auto` follows the desktop's own reduce-animations setting
    # (GNOME, macOS, Windows); a desktop it cannot read means full motion, as before.
    # Reduced motion keeps the ring and drops the travel -- it removes the animation,
    # not the answer to "am I being heard".
    reduced_motion: str = "auto"


@dataclass
class WindowConfig:
    """The desktop window opened by ``yazses settings``: how it looks.

    ``theme`` is ``violet-dark`` (the default), ``violet-light``, or ``system`` to keep
    whatever the desktop supplies. An unknown value behaves as the default.
    """
    theme: str = "violet-dark"       # violet-dark | violet-light | system


@dataclass
class TrayConfig:
    """System-tray / top-bar indicator icon with a click-menu.

    A standalone ``yazses-tray`` process (like the overlay) that polls the daemon's
    ``status`` RPC and shows a menu-bar / indicator icon whose click-menu lets you pick
    the input microphone, re-calibrate, and start/stop the daemon. On Linux it is a
    PySide6 ``QSystemTrayIcon`` (needs an SNI/AppIndicator host — standard on Ubuntu
    GNOME); on macOS/Windows the existing rumps/pystray backends. Soft no-op where no
    system tray is available.
    """
    enabled: bool = True             # auto-launch the tray with the daemon
    poll_interval_s: float = 1.0     # how often the tray refreshes daemon state


@dataclass
class StagedConfig:
    """Staged dictation — speak, review, then commit (#294).

    Bursts accumulate in a buffer instead of typing straight into the focused app,
    so a mis-transcribed token can be caught *before* it reaches a terminal or a
    source file. OFF by default: an existing install must not change behaviour.

    `spoken_commit` is opt-in on purpose. A spoken commit inside a buffer whose
    purpose is catching mis-recognition can be triggered by the very
    mis-recognition it exists to catch — prose mis-heard as "commit" types early,
    which is the accident staged mode was turned on to prevent. A *missed* commit
    costs one more action and is visible; a premature one has already typed.
    """
    enabled: bool = False
    spoken_commit: bool = False       # also accept "commit that" / "discard that" by voice
    show_in_overlay: bool = True      # show the pending text while you speak
    max_chunks: int = 200             # a runaway buffer is a bug, not a workflow


@dataclass
class SendtoConfig:
    """Send to (ADR-031) — hand dictated text to a desktop AI client, pre-filled, never sent.

    "send to Claude", "send to Claude Code" or "send to Codex" (or `yazses send-to`)
    opens that client's new-conversation screen with the staged buffer — or, without
    staged mode, the last burst — already in the prompt box. The user presses Enter.

    Deliberately a single switch. The targets are a closed table in `sendto/targets.py`
    and no key here can name a URL or a scheme: a configurable template would be a
    configurable exfiltration endpoint. OFF by default.
    """
    enabled: bool = False


@dataclass
class ConfidenceConfig:
    """v2.0.0 Wave A — Confidence Ink & Voice Re-pick (ADR-v2-001).

    Surface Whisper's per-word confidence (derived from token log-probabilities) so
    low-confidence words can be marked (overlay) and re-picked by voice instead of
    re-dictated. OFF by default; pure post-processing over the decode output.
    """
    enabled: bool = False
    threshold: float = 0.55           # words at/below this confidence (0..1) are flagged
    mark_in_overlay: bool = True      # show markers via the overlay when available


@dataclass
class ContextConfig:
    """v2.0.0 Wave A — Context-Primed Dictation & Commanding (ADR-v2-004).

    Compose Whisper's initial_prompt from already-consented, transient desktop
    signals (active window title, selection, clipboard, editor LSP symbols) and
    resolve deictic commands against them. OFF by default; content is read at decode
    time and NEVER stored or logged. ``use_git`` adds the focused window's git
    repository name and branch, read from ``.git`` files (no ``git`` binary); it is a
    new signal, so it stays off even when ``enabled`` is on.
    """
    enabled: bool = False
    use_window_title: bool = True
    use_selection: bool = True
    use_clipboard: bool = False       # clipboard is the broadest signal; opt-in separately
    use_lsp: bool = True
    use_git: bool = False             # focused repo's name + branch words; off even with [context] on
    max_terms: int = 48


@dataclass
class RecallConfig:
    """v2.0.0 Wave B — Spoken Recall & Ambient Scratch (ADR-v2-005).

    Query past dictations from the encrypted learning corpus ("what did I say
    about X") and capture spoken notes-to-self. OFF by default; recall reads the
    local corpus only (nothing leaves the machine) and scratch notes are a plain
    local JSONL file.
    """
    enabled: bool = False
    scratch: bool = False             # capture note-to-self phrases to the scratch pad
    max_hits: int = 5                 # how many recall results to return


@dataclass
class AgentConfig:
    """v2.0.0 Wave B — Voice-to-Tool / offline Spoken MCP (ADR-v2-006).

    Speak an intent → a local SLM emits a GBNF-constrained tool call executed via
    MCP against an ``allowlist``, confirming state-mutating tools. OFF by default;
    the SLM + MCP client are heavy and opt-in behind the ``agent`` extra, lazy-
    imported only when enabled.
    """
    enabled: bool = False
    allowlist: list[str] = field(default_factory=list)   # tool names allowed to run
    confirm: str = "writes"           # all | writes | none — confirm before running
    slm_model_path: str = ""          # local planner SLM; empty = disabled


@dataclass
class PilotConfig:
    """v2.0.0 Wave B — AT-SPI Voice Pilot (ADR-v2-007).

    Voice-drive the desktop via the accessibility tree ("click Save", "focus the
    terminal"). Linux-first via pyatspi (opt-in, system packages); reads element
    labels/roles only — never a screenshot. OFF by default.
    """
    enabled: bool = False
    backend: str = "atspi"            # atspi | none
    match_threshold: float = 0.5      # min label-match similarity to act
    confirm_ambiguous: bool = True    # ask when several elements tie


@dataclass
class ActivationConfig:
    """Intent-carrying activation sources (#137) and their confirmation gate (#138).

    A source that decodes *meaning* — silent speech, EMG word decoding, a BCI —
    emits a label plus a confidence instead of a bare onset. Because the best
    reported non-invasive accuracy is 96–97% on 10–30 words (Tang,
    arXiv:2504.13921; Kurotaki, doi:10.1002/aisy.70440), roughly one command in
    thirty is wrong, so an intent is gated on confidence × consequence before it
    executes. See ``activation/confirm.py`` for why these defaults.

    OFF by default: with no intent-carrying source configured this changes
    nothing, and ``EMGBackend`` (onset/offset only) is unaffected either way.
    """
    enabled: bool = False
    confirm_threshold: float = 0.90   # below this, a reversible action confirms
    reject_floor: float = 0.50        # below this, the intent is dropped outright


@dataclass
class BiosignalConfig:
    """Artifact-grade EEG/EMG/EOG switches (ADR-v2-152). OFF by default; EXPERIMENTAL.

    A research-grade biosignal board (BrainFlow-compatible: OpenBCI, Muse, ...) feeds a
    streaming pipeline that reports only the *reliable* things an electrode can tell a
    computer -- a muscle squeeze (and how hard), a double blink, a jaw clench. It never
    decodes "thoughts" (ADR-v2-129). Each detection is a switch press: it drives the same
    hold-to-talk / hold-to-command callbacks as ``[emg]``, or a single command through the
    activation confirmation gate (``[activation]``), so a mistaken press costs one
    cancellable action rather than a typed paragraph.

    Nothing here is imported, started or opened until ``enabled`` is true *and* ``source``
    names a board, a recording or the synthetic generator. Measure your own false-positive
    rate with `yazses biosignal report` before trusting a switch.
    """
    enabled: bool = False
    # Where samples come from. Empty = no source = nothing starts, even with `enabled`.
    # `synthetic` is a built-in generator that needs no hardware (for `yazses biosignal
    # monitor`/`doctor` and for trying the pipeline); `file:<path>` replays a recording
    # (CSV, .npz, EDF/EDF+/BDF, or XDF with the `xdf` extra);
    # `brainflow:<board_id>[:<serial port>]` opens a board `yazses biosignal boards` lists
    # (others are refused, network boards included),
    # e.g. `brainflow:0:/dev/ttyUSB0` for an OpenBCI Cyton (needs the `brainflow` package;
    # run `yazses biosignal doctor` to see what is installed and which ports are visible).
    # `lsl:<stream name>` or `lsl:type=EEG` reads a Lab Streaming Layer stream published
    # on this machine only (`lsl` extra); `thinkgear:<port>` a NeuroSky headset and
    # `bitalino:<port>` a BITalino board (`emg` extra); `myo:<address>` a Myo armband's raw
    # EMG over Bluetooth LE (`ble` extra).
    source: str = ""
    # Powerline frequency, 50 or 60 Hz: the notch the filters place on the mains hum that
    # otherwise swamps microvolt signals. 50 is the default because most of the world
    # (Europe, Africa, Asia, Oceania) runs 50 Hz mains; set 60 in the Americas, South
    # Korea, Taiwan and western Japan. A wrong value leaves the real hum in the signal and
    # raises the false-positive rate; `yazses biosignal monitor` reports hum it sees.
    mains_hz: int = field(default=50, metadata={"min": 50, "max": 60})
    # Which detectors run. Muscle squeeze needs an EMG channel (forearm, jaw or face).
    emg: bool = True
    # A deliberate double blink, read from a frontal EEG or an EOG channel. On because a
    # single blink is involuntary (about 15 a minute), but two quick ones are a gesture
    # almost no one makes by accident; still dormant until `enabled` and a source are set.
    double_blink: bool = True
    # A deliberate jaw clench, read from a temporal/frontal channel. Off by default: chewing,
    # talking and yawning all clench the jaw, so it is the likeliest to fire by mistake and
    # should be turned on only after `yazses biosignal replay`/`report` show a low rate.
    jaw_clench: bool = False
    # Squeeze strength -> what the squeeze does, using the same two modes as `[emg] mode`:
    # command or full_text. A light squeeze types what you say; a hard one speaks a command.
    # Keys are strength labels: light, hard, and on (a detector that reports a squeeze
    # without a strength). A strength left out is ignored, so removing `hard` leaves a
    # single-strength switch rather than guessing a mode for it.
    mode_map: dict[str, str] = field(
        default_factory=lambda: {"light": "full_text", "hard": "command"}
    )
    # Discrete events -> a command phrase the command grammar knows (not free text), run
    # through the `[activation]` confirmation gate. Undo by default for a double blink,
    # because undo is the one action that is always safe to run by mistake. Events left out
    # (jaw_clench by default) do nothing.
    intent_map: dict[str, str] = field(default_factory=lambda: {"double_blink": "undo"})
    # False-positive budget: how many activations you may cancel (undo) per hour. Past it the
    # guard first DESENSITIZES the detectors (they become harder to trigger); if the cancelled
    # rate stays above the budget it then SUSPENDS them and says so. A suspended switch comes
    # back with one action from you (`yazses handsfree resume`) or when its timer ends -- it
    # never re-enables itself while the rate is still too high. A cancelled activation is the
    # only false positive the system can observe directly, so this is the measured guard.
    # 0 = no budget: the rate is still counted, nothing is ever desensitized or suspended.
    max_cancelled_per_hour: float = 6.0
    # How often the session's activation counters (the data behind `yazses biosignal report`)
    # are written to disk while the daemon runs, in seconds. The counters are also written on
    # a clean stop; the periodic write exists so a crash or power loss costs at most this
    # much of the false-positive record.
    ledger_autosave_seconds: float = field(default=60.0, metadata={"min": 5.0, "max": 3600.0})
    # Suppress the jaw-clench detector while you are speaking (a dictation turn is being
    # recorded, plus a short hangover after it). On by default because talking moves the jaw
    # and the masseter/temporalis EMG with it: without the guard ordinary speech is the most
    # likely thing to read as a clench. Turn it off only to measure the unguarded rate
    # (`yazses biosignal report`); it has no effect while `jaw_clench` is off.
    speech_guard: bool = True
    # Path of the saved calibration profile (`yazses biosignal calibrate`); empty = the
    # default file in the data directory. Thresholds come from your own signal, never a
    # population average, which is why a switch without a profile stays conservative.
    calibration_file: str = ""
    # How old a saved calibration profile may be before the switches that depend on it
    # (double blink, jaw clench) fall back to their conservative built-ins and say so. 30 days
    # because skin impedance, electrode placement and fatigue drift over weeks, not hours: a
    # month-old profile is usually still close, a quarter-old one is a guess. Recalibrating
    # takes a minute (`yazses biosignal calibrate`). Bounds 1..365 days.
    calibration_max_age_days: float = field(default=30.0, metadata={"min": 1.0, "max": 365.0})
    # Stuck-key watchdog: if no sample block arrives for this long while a squeeze is held
    # (cable pulled, Bluetooth stall, board crash) the held dictation turn is released. 1.5 s
    # because a healthy board delivers a block every few tens to ~250 ms, so a gap of six
    # times the slowest is a dead stream rather than jitter, yet a microphone left open by a
    # vanished device never stays open for long. Bounds 0.5..30 seconds.
    watchdog_seconds: float = field(default=1.5, metadata={"min": 0.5, "max": 30.0})
    # Events whose confidence is below this are dropped before they become a switch press.
    # 0.0 = accept whatever the detector reports (the detectors already apply the thresholds
    # from your calibration); raise it to trade missed presses for fewer false ones. The
    # false-positive guard (`max_cancelled_per_hour`) lifts the effective floor on its own
    # when it desensitizes. Releasing a held squeeze is never gated by this. Bounds 0..1.
    min_event_confidence: float = field(default=0.0, metadata={"min": 0.0, "max": 1.0})


@dataclass
class ModalityConfig:
    """v2.0.0 Wave C — sEMG Command Layer & Modality Role Router (ADR-v2-011).

    Assign each input modality its fastest role (voice→dictation, EMG→command,
    gaze→targeting, keyboard→activate) via a preset + priority order. EXPERIMENTAL,
    off by default; the router is pure policy — hardware intakes stay opt-in.
    """
    enabled: bool = False
    preset: str = "balanced"          # balanced | hands-free | voice-only
    priority: list[str] = field(
        default_factory=lambda: ["voice", "emg", "gaze", "keyboard"]
    )


@dataclass
class ContinuumConfig:
    """v2.0.0 Wave C — Accessibility Continuum (ADR-v2-012).

    Opt-in capabilities for effortful/quiet speech: Whisper/Low-Effort Mode (scale
    the VAD threshold down for quiet speech), Semantic Capture (meaning-not-words
    via the LLM-cleanup path, dormant), and adaptive pacing. OFF by default.
    """
    enabled: bool = False
    whisper_mode: bool = False
    whisper_threshold_factor: float = 0.4   # VAD threshold multiplier for quiet speech
    semantic_capture: bool = False          # reuse LLM cleanup for meaning capture


@dataclass
class BridgeConfig:
    """v2.0.0 Wave C — Glasses↔Desktop Dictation Bridge (ADR-v2-013).

    A companion device (phone-as-mic; glasses later) streams audio to the desktop,
    which runs STT + injection. Reuses the remote/ transport; pairs over a shared
    token. EXPERIMENTAL, off by default; nothing leaves the paired local link.
    """
    enabled: bool = False
    listen_port: int = 9876
    pair_token: str = ""              # shared secret the companion must present
    device_name: str = ""            # last paired companion (informational)


@dataclass
class TranslateConfig:
    """v2.1 Wave D — Real-time offline speech translation (ADR-v2-014).

    Dictate in one language, inject another. ``whisper`` backend does X→English via
    Whisper's built-in translate task (zero new deps); ``seamless`` (opt-in, behind
    the translate extra) does N-to-M. OFF by default.
    """
    enabled: bool = False
    target: str = "en"               # target language (whisper backend: English only)
    backend: str = "whisper"         # whisper (X→English) | seamless (opt-in)


@dataclass
class AffectConfig:
    """v2.1 Wave D — Emotion/tone-aware formatting (ADR-v2-017).

    Reflect vocal tone as light punctuation (``!``/``?``). ``conservative`` acts only
    on clear excitement/question; ``expressive`` widens the set. The SER model is opt-
    in behind the ``affect`` extra; absent → neutral label → no-op. OFF by default.
    """
    enabled: bool = False
    mode: str = "conservative"       # conservative | expressive
    min_confidence: float = 0.6


@dataclass
class DenoiseConfig:
    """v2.1 Wave D — Real-time noise-suppression front-end (ADR-v2-015).

    Denoise/dereverb before STT so noisy rooms and quiet speech work. Identity
    passthrough when off. The installable backend is ``spectral`` (the default),
    which the ``denoise`` extra supplies as ``noisereduce``; ``deepfilternet`` is
    accepted as a name but nothing can supply it (#69). OFF by default.
    """
    enabled: bool = False
    # `spectral` is the only backend that can be installed: deepfilternet
    # pins numpy<2.0 against this project's numpy>=2.4.6 (#69), so it is
    # kept as a name the config accepts but nothing can supply.
    backend: str = "spectral"   # spectral | deepfilternet | none
    strength: float = 1.0            # graded suppression (higher = more aggressive)


@dataclass
class PredictConfig:
    """v2.1 Wave D — Predictive dictation completion (ADR-v2-016).

    A tiny on-device LLM proposes the rest of a phrase after a dictation is typed;
    say "take it" (or "accept suggestion") to type it. The generator reuses llama.cpp
    (``llama-cpp-python``, the ``slm`` extra), loads ``model_path`` lazily on a
    background thread, and stays dormant -- saying why once in the log -- when either
    is missing. OFF by default.
    """
    enabled: bool = False
    model_path: str = ""             # local planner/completion GGUF; empty = disabled
    max_tokens: int = 12


@dataclass
class VoiceguardConfig:
    """v2.1 Wave D — Voice-biometric gate + anti-spoof (ADR-v2-018).

    Inject only when the live speaker matches the enrolled voiceprint and the audio
    isn't synthetic/replayed. ECAPA match + anti-spoof models opt-in behind the
    ``voiceguard`` extra. ``fail_open`` admits when a score is unavailable (avoids
    lockout). EXPERIMENTAL, OFF by default.
    """
    enabled: bool = False
    match_threshold: float = 0.5     # min cosine similarity to the enrolled voiceprint
    spoof_threshold: float = 0.5     # max spoof probability allowed
    fail_open: bool = True           # admit when a score is unavailable


@dataclass
class ScribeConfig:
    """v2.1 Wave D — Ambient Meeting Scribe (ADR-v2-019).

    On-device "who said what" transcript. Streaming diarization backend opt-in behind
    the ``scribe`` extra; the enrolled user is labelled "You". OFF by default.
    """
    enabled: bool = False
    backend: str = "sortformer"      # sortformer | none
    max_speakers: int = 6


@dataclass
class RagConfig:
    """v2.1 Wave D — Voice-grounded RAG over personal notes (ADR-v2-020).

    Ask by voice, answer cited from local docs. Embedding model + sqlite-vec index +
    answer LLM opt-in behind the ``rag`` extra. OFF by default.
    """
    enabled: bool = False
    top_k: int = 4
    min_score: float = 0.2
    embed_model: str = "embeddinggemma"   # embedding backend (lazy)
    store_path: str = ""                  # sqlite-vec index; empty = disabled


@dataclass
class CodecConfig:
    """v2.1 Wave D — Neural-codec ultra-low-latency streaming STT (ADR-v2-022).

    Route decoding to a streaming-native codec engine (Kyutai/Mimi) when enabled, else
    keep faster-whisper. Engine opt-in behind the ``codec`` extra. OFF by default.
    """
    enabled: bool = False
    backend: str = "kyutai"          # kyutai (Mimi) | none
    max_delay_ms: int = 500


@dataclass
class HallucinationConfig:
    """v2.1 Wave E — Hallucination Guard (ADR-v2-025).

    Drop fabricated transcripts Whisper emits on silence/noise (ghost outro phrases,
    repetition loops, and — when available — low-confidence segment signals). Pure text
    checks wired into the daemon; conservative. OFF by default.
    """
    enabled: bool = False
    drop_ghost_phrases: bool = True
    drop_loops: bool = True
    no_speech_threshold: float = 0.6
    logprob_threshold: float = -1.0
    compression_ratio_threshold: float = 2.4


@dataclass
class SnippetsConfig:
    """v2.1 Wave E — Voice Snippets spoken text expander (ADR-v2-026).

    ``entries`` maps a spoken trigger phrase to a template string. OFF by default.
    """
    enabled: bool = False
    entries: dict[str, str] = field(default_factory=dict)


@dataclass
class PhoneticConfig:
    """v2.1 Wave E — Phonetic Corrector (ADR-v2-027).

    Fix mis-heard proper nouns against the personal vocabulary in sound space. A stronger
    G2P backend is opt-in behind the ``phonetic`` extra. OFF by default.
    """
    enabled: bool = False
    max_distance: float = 0.34       # normalized phonetic-key distance to accept a fix


@dataclass
class AutoStopConfig:
    """v2.1 Wave E — hands-free tap-and-speak auto-stop (ADR-v2-029).

    Tap to start; auto-stop on trailing silence or a hard duration cap. The Smart Turn v2
    semantic model is opt-in behind the ``turn`` extra. OFF by default.
    """
    enabled: bool = False
    mode: str = "silence"            # silence | semantic
    silence_timeout_ms: int = 800
    max_duration_ms: int = 30000


@dataclass
class MousegridConfig:
    """v2.1 Wave E — Voice Mouse Grid pointer control (ADR-v2-030). OFF by default."""
    enabled: bool = False
    cols: int = 3
    rows: int = 3


@dataclass
class CodeConfig:
    """v2.1 Wave E — Spoken Code Mode (ADR-v2-031). OFF by default."""
    enabled: bool = False


@dataclass
class MathConfig:
    """v2.1 Wave E — Spoken Math → LaTeX (ADR-v2-032). OFF by default."""
    enabled: bool = False


@dataclass
class WakewordConfig:
    """v2.1 Wave E — Wake-Word Activation (ADR-v2-033). Always-listening → EXPERIMENTAL,
    OFF by default; the spotter model is opt-in behind the ``wakeword`` extra."""
    enabled: bool = False
    keyword: str = "hey yaz"
    threshold: float = 0.5
    cooldown_ms: int = 2000


@dataclass
class VoicehealthConfig:
    """v2.1 Wave E — Vocal-Strain Guard (ADR-v2-034). Advisory only. OFF by default."""
    enabled: bool = False
    threshold: float = 0.6           # mean strain over the window to advise a break
    min_samples: int = 20


@dataclass
class CoachConfig:
    """v2.2 Wave F — Speaking Coach private self-analytics (ADR-v2-035). OFF by default."""
    enabled: bool = False


@dataclass
class SmartpasteConfig:
    """v2.2 Wave F — Smart-Paste format adaptation (ADR-v2-036). OFF by default."""
    enabled: bool = False


@dataclass
class ScrubConfig:
    """v2.2 Wave F — Audio-Anchored Scrubbing (ADR-v2-037). OFF by default."""
    enabled: bool = False


@dataclass
class ReflowConfig:
    """v2.2 Wave F — Dictation Reflow / Voice Outliner (ADR-v2-038). OFF by default."""
    enabled: bool = False


@dataclass
class AcousticProfilesConfig:
    """v2.2 Wave F — Acoustic Context Profiles (ADR-v2-039). OFF by default."""
    enabled: bool = False
    min_stable: int = 3              # consecutive scene observations before switching


@dataclass
class SentimentConfig:
    """v2.2 Wave F — Mood Ledger speech-sentiment journal (ADR-v2-040). OFF by default."""
    enabled: bool = False


@dataclass
class PronunciationConfig:
    """v2.2 Wave F — Pronunciation Feedback L2 practice mode (ADR-v2-041). OFF by default."""
    enabled: bool = False
    good_threshold: float = 0.7      # GOP >= this is "good"
    poor_threshold: float = 0.4      # GOP < this is "poor" (needs practice)


@dataclass
class ItnConfig:
    """v2.3 Wave G — Entity Inverse Text Normalization (ADR-v2-045). OFF by default."""
    enabled: bool = False


@dataclass
class RedactionConfig:
    """v2.3 Wave G — Redaction Ink: mask secrets at injection time (ADR-v2-046). OFF by default."""
    enabled: bool = False
    mode: str = "mask"               # mask | hold


@dataclass
class FieldawareConfig:
    """v2.3 Wave G — Field-Aware Dictation (ADR-v2-047). OFF by default."""
    enabled: bool = False


@dataclass
class ComposeConfig:
    """v2.3 Wave G — Compose-in-Target-Language (ADR-v2-049). OFF by default."""
    enabled: bool = False
    source: str = ""                 # your spoken language (empty = autodetect)
    target: str = "en"               # language to inject


@dataclass
class GecConfig:
    """v2.3 Wave G — Grammar Repair, minimal-edit GEC (ADR-v2-050). OFF by default."""
    enabled: bool = False


@dataclass
class ScreengroundedConfig:
    """v2.3 Wave G — Screen-Grounded Dictation (ADR-v2-051). OFF by default."""
    enabled: bool = False
    max_terms: int = 32


@dataclass
class HeadpointerConfig:
    """v2.3 Wave G — Head-Pointer hands-free cursor (ADR-v2-052). OFF by default.

    Needs `[perception] enabled` (the one shared camera owner, ADR-v2-145) and a pointer
    backend; with either missing the feature stays dormant and `yazses headpointer status`
    says which. **None of the numbers below is a measured recommendation.** The gains,
    dead zone, dwell radius and hold length are the pure core's own values
    (`headpointer/pointer.py`); `freshness_ms` and `min_confidence` are placeholders until
    hardware evidence exists (design/eye-control/GOVERNANCE.md). The one exception is the
    **sign** of `x_gain`, which is geometry and not tuning: on a real webcam (2026-10-13) turning
    the head to the user's left reads as *positive* yaw, so `x_gain` is negative by default to
    make the pointer follow the head. `y_gain` needs no flip: chin-up is negative pitch and
    moves the pointer up.

    **Speed is in real time, not per camera frame.** The head's offset from neutral sets the
    pointer's *velocity*: `x_gain`/`y_gain` are pointer units per **second** per radian, a
    sample moves the pointer by that velocity times the real time since the previous sample, and
    `max_speed_x`/`max_speed_y`/`max_speed_overall` cap it (units per second, cannot be disabled; a value
    of 0 or less falls back to the default). The same head motion therefore moves the pointer
    the same distance on a 15, 30 or 60 fps camera. These gains used to mean "per frame": an
    old value reads as a far slower pointer now, never a faster one. **All the magnitudes and
    caps are provisional first-principles values, not measurements.**

    **Dwell is in real time too.** `dwell_ms` is how long the pointer must hold still before the
    click, measured on the camera samples' own timestamps, so a 15 and a 30 fps camera click
    after the same wait; a gap longer than a quarter of a second between samples (a stall) is not
    counted as stillness and restarts the dwell. It replaces `dwell_hold_frames`, which counted
    samples and so lasted whatever the camera made it. An old `dwell_hold_frames` still works:
    when set above 0 it wins, read as that many frames at a nominal 30 fps (the old default of 20
    is ~667 ms) -- delete it to use `dwell_ms`. **The 700 ms default is provisional, about the
    old default at 30 fps, not a measurement.** `dwell_ms` and `freshness_ms` declare their bounds
    in their field metadata, enforced by `configcheck.build_section`: a `freshness_ms` of 0 would
    have called every real sample stale (the pointer silently never moved) and one past a minute
    means "never stale", so a value outside the bounds is repaired to the default and reported.
    """
    enabled: bool = False
    x_gain: float = -1200.0       # pointer units per second per radian of yaw; negative: left turn -> pointer left
    y_gain: float = 900.0         # pointer units per second per radian of pitch; negative flips
    max_speed_x: float = 800.0    # fastest horizontal pointer speed, units per second; provisional safety cap
    max_speed_y: float = 600.0    # fastest vertical pointer speed, units per second; provisional safety cap
    max_speed_overall: float = 800.0  # fastest combined pointer speed, units per second; provisional safety cap
    deadzone: float = 0.02        # radians around the neutral pose that produce no motion
    freshness_ms: int = field(default=500, metadata={"min_exclusive": 0, "max": 60_000})  # a head pose older than this is "no signal"; unmeasured
    min_confidence: float = 0.5   # samples below this presence confidence are "no signal"
    dwell_enabled: bool = False   # click by holding still; off so motion never clicks unasked
    dwell_radius_px: float = 15.0  # stay within this many pointer units to count as holding still
    dwell_ms: int = field(default=700, metadata={"min": 50, "max": 10_000})  # how long to hold still before the click, real time; provisional, unmeasured
    dwell_hold_frames: int = 0    # legacy, replaced by dwell_ms: when above 0, that many frames at a nominal 30 fps


@dataclass
class HandsfreeSafetyConfig:
    """Hands-free global stop + stale-signal watchdog (ADR-v2-148). OFF by default.

    One ACTIVE/PAUSED/FAULTED state every camera-driven input consults before it moves a cursor
    or commits a click, so a runaway pointer can be stopped by a path that does not require
    pointing, and a camera that goes quiet stops the pointer instead of replaying the last pose.

    `stale_after_ms` is the age at which a source's newest sample stops being allowed to act.
    **It is not a measured value** — no frame-interval or tracking-loss distribution exists for
    this programme yet, and `design/eye-control/GOVERNANCE.md` requires measurement before a
    threshold becomes a recommended default. 500 ms is a deliberately generous placeholder: a
    guard is judged on how rarely it fires (ADR-021), and a false trip costs a hands-free user
    their input method until they re-arm.

    The field's bounds (`min_exclusive`, `max` in its metadata) are enforced by
    `configcheck.build_section`: zero cannot express a freshness judgement
    (`SafetyLimits.window_ms()` would apply 500 while `Config` reported 0), and a window past a
    minute means "never stale", the guard silently off.
    """
    enabled: bool = False  # off until the hands-free preset and its consumers are wired
    stale_after_ms: int = field(default=500, metadata={"min_exclusive": 0, "max": 60_000})  # a signal older than this cannot act; unmeasured placeholder
    # Voice stop word: saying exactly this phrase (the WHOLE utterance, never a substring of
    # dictation) pauses every hands-free input, like `yazses handsfree pause`. "" = off. It can
    # only pause; there is no resume phrase (`yazses handsfree resume`, or Settings → Hands-free).
    # 2-6 words, validated at load (handsfree/stopword.py). `[handsfree] enabled` supplies
    # "pause hands free" -- a PROVISIONAL, unmeasured default -- unless you set this yourself.
    stop_phrase: str = ""


@dataclass
class HandsfreeConfig:
    """Hands-free preset -- a composition of ordinary feature configs (ADR-v2-148). OFF by default.

    ``enabled = true`` makes the loader fill in the same keys you could have written by hand
    (`yazses handsfree explain` prints them, with where each came from); nothing reads this
    section at runtime, so the preset adds no code path of its own. A key you set yourself
    always wins over the preset, except the safety floor (global stop, destructive-command
    confirmation, no destructive fallback), where a contrary value makes the preset refuse
    and say which key. The other keys choose which roles to compose; all default to on.

    **Every value the preset supplies is a provisional, unmeasured starting value**
    (design/eye-control/GOVERNANCE.md): no field evidence exists to tune them from.
    """
    enabled: bool = False  # experimental preset: every value it sets is provisional, none validated with users
    gaze: bool = True      # Glance-Type: look at a window to target dictation and "close this"
    pointer: bool = True   # Head-Pointer: the head moves the cursor
    dwell: bool = True     # commit a click by holding the pointer still (needs [overlay] shown)
    switch: bool = True    # face switch: hold a jaw-open to dictate, no key
    chords: bool = True    # Gesture Chords: brow-raise + nod recenters, brow-raise + shake stops
    voice_stop: bool = True  # say "pause hands free" (the whole utterance) to pause every hands-free input


@dataclass
class LipreadConfig:
    """v2.3 Wave G — Silent Lip-Reading Input / VSR (ADR-v2-053). OFF by default."""
    enabled: bool = False
    mouth_threshold: float = 0.35


@dataclass
class SignConfig:
    """v2.3 Wave G — Sign-Language Input / SLR (ADR-v2-054). OFF by default."""
    enabled: bool = False
    pause_frames: int = 8


@dataclass
class ConvertConfig:
    """v2.4 Wave H — Voice Unit Conversion (ADR-v2-056). OFF by default."""
    enabled: bool = False


@dataclass
class TemporalConfig:
    """v2.4 Wave H — Spoken Temporal Normalizer (ADR-v2-057). OFF by default."""
    enabled: bool = False


@dataclass
class SpreadsheetConfig:
    """v2.4 Wave H — Spoken Spreadsheet / Table Mode (ADR-v2-059). OFF by default."""
    enabled: bool = False


@dataclass
class CliphistoryConfig:
    """v2.4 Wave H — Clipboard-History by Voice (ADR-v2-060). OFF by default."""
    enabled: bool = False
    capacity: int = 20


@dataclass
class AudioguardConfig:
    """v2.4 Wave H — Ambient Audio-Event Guard (ADR-v2-061). OFF by default."""
    enabled: bool = False
    cooldown_frames: int = 30


@dataclass
class CondenseConfig:
    """v2.4 Wave H — On-Device Condense (ADR-v2-062). OFF by default."""
    enabled: bool = False
    max_sentences: int = 2


@dataclass
class SlotfillConfig:
    """v2.4 Wave H — Structured Form / Slot-Filling Dictation (ADR-v2-063). OFF by default."""
    enabled: bool = False


@dataclass
class CmdspotterConfig:
    """v2.4 Wave H — Few-Shot Personal Command Spotter (ADR-v2-064). OFF by default."""
    enabled: bool = False
    threshold: float = 0.75


@dataclass
class CmdsafetyConfig:
    """Command Safety Gate — hold a dangerous dictated command pending a spoken confirm
    (ADR-v2-065). OFF by default.

    **Why this does not gate on "am I in a terminal".** The feature was designed as a
    *terminal* gate, and the obvious implementation asks the focus detector whether a
    terminal is focused. That answer is unavailable in exactly the sessions where the
    guard matters most: `TargetDetector` needs AT-SPI or X11, so on Wayland without
    AT-SPI the app class is `""`. A guard that silently stops protecting on a whole
    display server is worse than no guard, because the user believes it is on.

    So the gate reads the *command text* and nothing else. That is defensible because
    the patterns in `cmdsafety/classify.py` are highly specific -- `rm -rf`, `mkfs`,
    `dd of=`, a fork bomb, `curl | sh`. Prose that matches one of them is vanishingly
    rare, and when it happens the cost is one spoken "confirm". The reverse mistake --
    letting a mis-heard `rm -rf /` through because the display server hid the window
    class -- is unrecoverable. Asymmetric costs, so the gate fails safe.
    """
    enabled: bool = False
    # Phrases that release a held command / discard it. Empty falls back to the
    # defaults in `cmdsafety/spoken.py` rather than disabling the words, because a
    # held command with no release phrase cannot be run at all.
    confirm_words: list[str] = field(default_factory=list)
    cancel_words: list[str] = field(default_factory=list)


@dataclass
class SpokenregexConfig:
    """v2.5 Wave I — Spoken Regex Builder (ADR-v2-066). OFF by default."""
    enabled: bool = False


@dataclass
class MarkupConfig:
    """v2.5 Wave I — Structured-Markup Dictation (ADR-v2-067). OFF by default."""
    enabled: bool = False
    flavor: str = "markdown"


@dataclass
class FindreplaceConfig:
    """v2.5 Wave I — Document-Wide Find-and-Replace (ADR-v2-068). OFF by default."""
    enabled: bool = False


@dataclass
class HotwordsConfig:
    """v2.5 Wave I — Hotwords (ADR-v2-069, folded into vocab_correct #73). OFF by default.

    Turns on the guarded post-decode vocabulary correction (`postprocess/vocab_correct.py`)
    for your `yazses vocab` dictionary: the same corrector as `[stt] vocab_correction`, which
    turns it on too (either one is enough). It does
    not touch decoding: the original N-best rescorer had no producer, because faster-whisper
    exposes no N-best list.

    It runs only when `enabled` AND `opted_in` are both true (see `active`). First-run
    setup in v2.11.0-dev.9 through v2.13.0 wrote `enabled = true` into every new config,
    because hotwords was in the recommended tier then and did nothing; so `enabled` alone
    is not a choice anybody made, and must not start rewriting their words.
    """
    enabled: bool = False
    # Retired with the N-best rescorer (biasing/trie.py), which had no producer. Read by
    # nothing; kept so an existing config that sets it still loads.
    boost: float = 2.0
    # Extra terms to correct toward, on top of the `yazses vocab` dictionary. Only read
    # while hotwords is active (`enabled` and `opted_in`). Words under four characters are
    # never corrected.
    terms: list[str] = field(default_factory=list)
    # The deliberate opt-in: `yazses features enable hotwords` and the Settings toggle write
    # it next to `enabled = true`. Hotwords runs only when both are true, because older
    # first-run setup wrote `enabled = true` into configs on its own.
    opted_in: bool = False

    @property
    def active(self) -> bool:
        """True only for a deliberate opt-in: `enabled` and `opted_in` both set. Pure."""
        return bool(self.enabled) and bool(self.opted_in)

    @property
    def stale_enabled(self) -> bool:
        """`enabled = true` without the opt-in -- the shape older first-run setup wrote. Pure."""
        return bool(self.enabled) and not bool(self.opted_in)


@dataclass
class WindowctlConfig:
    """v2.5 Wave I — Voice Window/Workspace Management (ADR-v2-070). OFF by default."""
    enabled: bool = False


@dataclass
class CiteConfig:
    """v2.5 Wave I — Citation-by-Voice (ADR-v2-071). OFF by default."""
    enabled: bool = False
    bib_path: str = ""
    style: str = "latex"


@dataclass
class LangrouteConfig:
    """v2.5 Wave I — Per-Language Auto Model Switching (ADR-v2-072). OFF by default."""
    enabled: bool = False
    min_confidence: float = 0.5


@dataclass
class LatencyConfig:
    """v2.5 Wave I — Adaptive Latency Governor (ADR-v2-073). OFF by default.

    Watches the system load average and decodes the next utterance with a cheaper
    policy while the machine is busy. POSIX-only: Windows exposes no load average,
    so the governor logs once that it is inactive and changes nothing.
    """
    enabled: bool = False
    high_load: float = 85.0
    low_load: float = 40.0
    # The model used while load is at or above `high_load`, with greedy decoding.
    # It is loaded in the background the first time that happens and then stays
    # resident alongside `[stt] model` — roughly 75 MB for tiny.en, and the reason
    # this feature is off by default rather than free.
    light_model: str = "tiny.en"


@dataclass
class DiarizeConfig:
    """v2.5 Wave I — Diarized Conversation Capture (ADR-v2-074). OFF by default."""
    enabled: bool = False


@dataclass
class SpellingConfig:
    """v2.6 Wave J — Phonetic Spelling Mode (ADR-v2-075). OFF by default."""
    enabled: bool = False


@dataclass
class GitvoiceConfig:
    """v2.6 Wave J — Voice Git Choreographer (ADR-v2-076). OFF by default."""
    enabled: bool = False


@dataclass
class ReaskConfig:
    """v2.6 Wave J — Confidence-Gated Re-Ask (ADR-v2-077). OFF by default."""
    enabled: bool = False
    threshold: float = -1.0


@dataclass
class VerbatimConfig:
    """v2.6 Wave J — Verbatim⇄Autoformat Toggle (ADR-v2-078). OFF by default."""
    enabled: bool = False


@dataclass
class CorrdictConfig:
    """v2.6 Wave J — Self-Learning Correction Dictionary (ADR-v2-079). OFF by default."""
    enabled: bool = False
    min_support: int = 3


@dataclass
class FileopenConfig:
    """v2.6 Wave J — Voice Fuzzy File Open (ADR-v2-080). OFF by default."""
    enabled: bool = False
    threshold: float = 0.4


@dataclass
class JumpConfig:
    """v2.6 Wave J — Voice Jump-to-Symbol (ADR-v2-081). OFF by default."""
    enabled: bool = False


@dataclass
class ShellpipeConfig:
    """v2.6 Wave J — Spoken Shell Pipeline Builder (ADR-v2-082). OFF by default."""
    enabled: bool = False


@dataclass
class McpConfig:
    """Being callable by another agent over MCP (ADR-020). Off by default.

    Two tools and only two. `transcribe` reads a file the caller already has and
    returns text — it touches no microphone and no window, so it needs no
    permission beyond running the server at all.

    `ask_human` is the one with restraints, because an agent that can speak to you
    at will is an agent that can interrupt you at will. ADR-020 §4 makes the
    interrupt budget a condition of the feature existing rather than a setting:
    `ask_human_per_hour = 0` keeps the tool listed and always refusing, which is
    different from the tool being absent — the caller learns *why*.
    """

    #: Offer `ask_human` at all. `yazses mcp-server` always offers `transcribe`.
    ask_human: bool = False
    #: Spoken questions allowed per rolling hour, shared across every caller — it
    #: protects the person, not each agent's fair share. 0 = never.
    ask_human_per_hour: int = 3
    #: Seconds of quiet after you have started answering that end the answer, so a
    #: two-word reply frees the microphone in about a second instead of holding it for
    #: the agent's whole wait. Never below 0.3 s (a between-word pause).
    ask_human_end_silence_s: float = 1.2
    #: Seconds to wait for you to start answering before returning no answer. 0 waits
    #: for the caller's whole timeout instead.
    ask_human_no_speech_s: float = 8.0


@dataclass
class RecimportConfig:
    """Recording Import — offline batch file transcription with speaker attribution.

    ADR-v2-083 (batch transcription) + ADR-v2-125 (diarization + naming). OFF by default.
    Diarization is transient; speaker naming is opt-in, consent-gated, and on-device.
    """
    enabled: bool = False
    diarize: bool = False              # attribute speakers; false = plain transcript
    # sherpa (default, ONNX/no torch) | pyannote (accuracy; needs the
    # `diarization-pyannote` extra + a one-time gated HF model download) | none
    backend: str = "sherpa"
    # NOT an upper bound on the shipped `sherpa` backend, despite the name: it becomes
    # FastClusteringConfig(num_clusters=N), which is an EXACT cluster count. Measured
    # against sherpa-onnx 1.13.5 on two well-separated speakers: num_clusters=2 gave
    # 2 clusters, 4 gave 4, and 6 gave 6 -- it splits real speakers to reach the
    # number. So a generous "at most 6" invents six people. 0 auto-detects, which is
    # why it is the default. Only the pyannote backend -- optional, behind the
    # `diarization-pyannote` extra -- treats it as a cap.
    max_speakers: int = 0              # EXACT count on sherpa, not a cap; 0 auto-detects
    min_speakers: int = 0
    # Complete-linkage dendrogram CUT HEIGHT, so higher is more permissive -- backwards
    # from most tuning intuitions. It has to clear the worst-case SAME-speaker pair in the
    # recording, which is why the useful value grows with how long and how variable that
    # recording is, and why no single constant is right for every input (ADR-v2-133).
    # `1.0` rather than `0.5`, which was copied from a sherpa-onnx Mandarin example and is
    # optimal on no corpus measured. This path takes arbitrary files, so it is tuned on
    # VoxConverse (15 recordings, 1-20 speakers): 41.72% DER at 0.5, 16.30% at 0.9, 17.34%
    # at 1.0. `0.9` wins on DER by 1 pp and `1.0` is chosen anyway -- it over-counts by
    # +0.73 speakers where 0.9 over-counts by +5.20, and the naming path downstream reads
    # the labels; and on meeting audio, which this command is also handed, 0.9 scores
    # 46.28% where 1.0 scores 33.58%. See `[meeting] cluster_threshold`, which is 1.2.
    cluster_threshold: float = 1.0     # sherpa fast-clustering threshold (auto-count mode)
    output_format: str = "txt"         # txt | md | srt | vtt | json
    model: str = ""                    # "" => inherit the [stt] model
    language: str = "en"               # Whisper code ("en", "fa", …); "" auto-detects;
                                       # "translate" renders any language into English
    batched: bool = True               # BatchedInferencePipeline on long files
    name_from_voiceprints: bool = True # match enrolled voiceprints (needs enrollment)
    min_speaker_seconds: float = 3.0   # min aggregated cluster speech to attempt naming
    name_threshold: float = 0.5        # reject-biased cosine similarity to accept a name
    model_dir: str = ""                # "" => <data_dir>/diarization


@dataclass
class MeetingConfig:
    """Meeting Mode — hands-free continuous capture + hybrid speaker diarization.

    ADR-v2-127 (live meeting mode) + ADR-v2-128 (on-device minutes). OFF by default.
    Transcript streams live for the status view; the *authoritative* speaker-attributed
    transcript is produced by a batch diarization post-pass over the whole recording at
    stop (reusing the ADR-v2-125 ``recimport`` cores). On-device only (ADR-011): audio is
    a local temp file, kept only for the post-pass and deleted unless ``retain_audio``.
    The diarization/naming fields mirror ``RecimportConfig`` so the finalize step can pass
    this config straight to ``recimport.pipeline.transcribe_file``.
    """
    enabled: bool = False
    output_dir: str = ""               # "" => <data_dir>/meetings
    retain_audio: bool = False         # keep audio.wav after finalize (else deleted)
    live_transcript: bool = True       # stream a rolling transcript for `meeting status`
    # Write `live-transcript.md` as the meeting runs, not only at stop. `live.jsonl` was
    # already crash-proof but is newline-delimited JSON; this is the same content in a
    # form a person can open or `tail -f` mid-meeting. Costs one appended line per
    # decoded utterance and is repaired by the whole-file re-render at finalize.
    live_markdown: bool = True         # append live-transcript.md during the meeting
    # --- diarization (batch post-pass; RecimportConfig-compatible) ---
    diarize: bool = True               # attribute speakers at stop
    # sherpa (default, ONNX/no torch) | pyannote (accuracy; needs the
    # `diarization-pyannote` extra + a one-time gated HF model download) | none
    backend: str = "sherpa"
    # Exact cluster count on the shipped backend, not a cap -- see RecimportConfig.
    max_speakers: int = 0              # EXACT count on sherpa, not a cap; 0 auto-detects
    min_speakers: int = 0
    # `1.2`, not `[recimport]`'s `1.0`: this path only ever sees audio YazSes recorded
    # itself, one room and one microphone, so it takes its own corpus's optimum outright.
    # AMI test split, 16 recordings, 543.7 min: 75.21% DER at the old 0.5 default (finding
    # 81 to 272 speakers in four-person rooms), 26.71% at 1.2 -- which also beats forcing
    # the exact count with `max_speakers = 4` (29.42%), without asking the user anything.
    # The window is narrow: 1.3 merges a whole meeting into one cluster. See ADR-v2-133.
    cluster_threshold: float = 1.2     # sherpa fast-clustering threshold (auto-count mode)
    model: str = ""                    # "" => inherit the [stt] model
    language: str = "en"               # Whisper code ("en", "fa", …); "" auto-detects;
                                       # "translate" renders any language into English
    vad_backend: str = "calibrated"    # calibrated | silero -- silero needs the `silero` extra: ~3 GB (torch + CUDA)
    silero_threshold: float = 0.5      # silero speech-probability gate (only read when vad_backend = "silero")
    name_from_voiceprints: bool = True # match enrolled voiceprints (needs enrollment)
    participants_dir: str = ""         # "" => <data_dir>/participants (enrolled speakers)
    min_speaker_seconds: float = 3.0   # min aggregated cluster speech to attempt naming
    name_threshold: float = 0.5        # reject-biased cosine similarity to accept a name
    model_dir: str = ""                # "" => <data_dir>/diarization
    output_format: str = "md"          # md | txt | srt | vtt | json
    max_minutes: int = 180             # auto-stop safety cap (0 = unlimited)
    # --- minutes / notes (ADR-v2-128; opt-in, dormant unless a model is set) ---
    notes: bool = False                # generate notes.md at stop (needs the `notes` extra)
    notes_model: str = ""              # path to a local GGUF; "" = dormant
    # Recommended GGUF (Q4_K_M, CPU-fit): Phi-4-mini-instruct or Qwen2.5-3B-Instruct.
    notes_grammar: bool = True         # constrain minutes JSON with a GBNF grammar (falls back to tolerant parse)
    notes_window_turns: int = 40       # map-reduce window size (utterance turns, upper bound)
    notes_max_tokens: int = 1024       # per-window generation cap
    notes_ctx_tokens: int = 4096       # the GGUF context llama.cpp is opened with


@dataclass
class CrowdproofConfig:
    """v2.6 Wave J — Crowd-Proof Dictation (ADR-v2-084). OFF by default."""
    enabled: bool = False
    threshold: float = 0.5


@dataclass
class ChordsConfig:
    """v2.7 Wave K — Chorded Shortcut Synthesis (ADR-v2-085). OFF by default."""
    enabled: bool = False


@dataclass
class ComputeConfig:
    """v2.7 Wave K — Inline Compute (ADR-v2-086). OFF by default."""
    enabled: bool = False


@dataclass
class CasetransformConfig:
    """v2.7 Wave K — Voice Case & Identifier Transform (ADR-v2-087). OFF by default."""
    enabled: bool = False


@dataclass
class AutopairConfig:
    """v2.7 Wave K — Auto-Pairing & Wrap-Selection (ADR-v2-088). OFF by default."""
    enabled: bool = False


@dataclass
class TimelineConfig:
    """v2.7 Wave K — Voice Undo/Redo Timeline (ADR-v2-089). OFF by default."""
    enabled: bool = False


@dataclass
class BookmarksConfig:
    """v2.7 Wave K — Session Bookmarks & Resume (ADR-v2-090). OFF by default."""
    enabled: bool = False


@dataclass
class TablecsvConfig:
    """v2.7 Wave K — Spoken Table→CSV Data Entry (ADR-v2-091). OFF by default."""
    enabled: bool = False
    delimiter: str = ","


@dataclass
class WordgoalConfig:
    """v2.7 Wave K — Word-Count & Goal Tracker (ADR-v2-092). OFF by default."""
    enabled: bool = False
    goal: int = 0


@dataclass
class VoicetimerConfig:
    """v2.7 Wave K — Local Voice Timer & Break Reminder (ADR-v2-093). OFF by default."""
    enabled: bool = False


@dataclass
class FocusprofileConfig:
    """v2.7 Wave K — Focus-Class Auto-Profile Switching (ADR-v2-094). OFF by default."""
    enabled: bool = False


@dataclass
class VocaljoystickConfig:
    """v2.8 Wave L — Vocal Joystick continuous analog control (ADR-v2-095). OFF by default."""
    enabled: bool = False
    max_speed: float = 20.0
    click_pitch: float = 250.0


@dataclass
class EarconConfig:
    """v2.8 Wave L — Earcon Feedback Language (ADR-v2-096). OFF by default."""
    enabled: bool = False


@dataclass
class SpatialvadConfig:
    """v2.8 Wave L — Beam-Steered Spatial VAD (ADR-v2-098). OFF by default."""
    enabled: bool = False
    target_angle: float = 0.0
    tolerance_deg: float = 35.0
    mic_distance_m: float = 0.14


@dataclass
class ProsodypunctConfig:
    """v2.8 Wave L — Prosodic Auto-Punctuation (ADR-v2-104). OFF by default."""
    enabled: bool = False
    sentence_pause_ms: float = 700.0
    comma_pause_ms: float = 250.0


@dataclass
class HesitationConfig:
    """v2.8 Wave L — Hesitation-Hold Endpointing (ADR-v2-101). OFF by default.

    Experimental, and only active in hands-free ``[autostop]`` turns (hold-to-talk ends on
    key release). ``[autostop] silence_timeout_ms`` stays the base commit threshold; after a
    detected filled pause ("uhh...") the turn waits ``hold_extra_ms`` longer. ``commit_ms``
    is kept for older configs: ``0`` (the default) means "use the auto-stop timeout", and any
    other value is ignored with a warning, so there is never a second competing threshold.
    The detector's thresholds were tuned on synthetic signals only.
    """
    enabled: bool = False
    commit_ms: float = 0.0
    hold_extra_ms: float = 1200.0


@dataclass
class ContourConfig:
    """v2.8 Wave L — Pitch-Contour Vocal Gestures (ADR-v2-103). OFF by default."""
    enabled: bool = False


@dataclass
class BreathConfig:
    """v2.8 Wave L — Breath-Paced Dictation (ADR-v2-099). OFF by default."""
    enabled: bool = False
    min_gap_s: float = 1.0
    onset_threshold: float = 0.6


@dataclass
class WhispermodeConfig:
    """v2.8 Wave L — Whisper-Aware Mode (ADR-v2-100). OFF by default.

    With ``command_channel`` (the sotto-voce channel, DualVoice pattern): a
    *whispered* burst is parsed as a command and never typed literally, while
    normally-voiced speech dictates — a hands-free, socially-silent mode switch
    on a plain microphone.
    """
    enabled: bool = False
    voicing_max: float = 0.3
    tilt_min: float = -1.0
    gain_db: float = 6.0
    vad_scale: float = 0.5
    command_channel: bool = True


@dataclass
class MouthswitchConfig:
    """v2.8 Wave L — Mouth-Sound Switch Access (ADR-v2-097). OFF by default.

    Single-switch scanning: a lip pop starts/stops a highlight that steps through
    ``scan_items`` every ``dwell_s`` seconds; a tongue click runs the lit item. Armed by
    `yazses handsfree resume`. The overlay draws the highlight; where it cannot run, each
    step is announced instead when ``[earcon]`` or ``[tts]`` is on (an announced step is
    lit for its tick or name, the detector's deaf window after it, then ``dwell_s``, so a
    full ``dwell_s`` to click always follows the name). ``speak_names`` speaks the
    item names in the offline voice without turning on read-back of your dictation.
    """
    enabled: bool = False
    # Seconds per highlight step (clamped to 0.5-10 by mouthswitch/scanner.py). Where the
    # scan is announced, it is the time left to click after the item's tick or name and the
    # detector's deaf window behind it, so those steps run longer.
    dwell_s: float = 1.2
    # Where the overlay cannot draw the scan, say each item's name in the offline [tts]
    # voice even with read-back off; your dictation is still not read back. Needs the tts
    # extra and its voice model already on disk (never downloaded for this); without
    # them the steps are announced with earcons only, and the log says why once.
    speak_names: bool = False
    # What the scan offers, in order. "click", "scroll up" and "scroll down" are pointer
    # operations; anything else is a command phrase the command grammar must know and run
    # without confirmation, or it is dropped (with a log line) when the daemon starts.
    scan_items: list[str] = field(
        default_factory=lambda: ["enter", "undo", "scroll up", "scroll down", "click"]
    )


@dataclass
class InvoluntaryConfig:
    """v2.8 Wave L — Involuntary-Vocalization Auto-Excision (ADR-v2-102). OFF by default."""
    enabled: bool = False


@dataclass
class MorsevoxConfig:
    """v2.9 Wave M — Vocal Morse two-tone AAC (ADR-v2-105). OFF by default. Experimental.

    Morse mode is entered by saying "morse mode" (the whole utterance) or by humming one
    long, steady tone for ``entry_hum_s`` seconds, and left after ``exit_silence_s`` of
    silence. While it is on, short hums are dots, long hums are dashes, and the decoded
    characters are typed; speech-to-text is not run. ``entry_hum_s = 0`` turns the hum
    entry off — the microphone then opens only when the spoken command enters the mode.
    With it on, the microphone stays open (a level only, nothing recorded) while the
    daemon runs. Both timings are provisional and untested on a real voice.
    """
    enabled: bool = False
    dot_max_ms: float = 200.0
    letter_gap_ms: float = 600.0
    word_gap_ms: float = 1400.0
    #: Seconds of one steady, unbroken hum that enter Morse mode. 0 = only the spoken "morse mode" enters.
    entry_hum_s: float = 1.5
    #: Seconds of silence that leave Morse mode. Raised above the word gap if set at or below it.
    exit_silence_s: float = 3.0


@dataclass
class CheckdigitConfig:
    """Checksum-Validated Data Entry (ADR-v2-106, wired by ADR-021). OFF by default.

    A mis-heard digit in a card number, IBAN or ISBN is the cheapest error to catch and
    one of the most expensive to miss: nothing downstream will notice, and the failure
    surfaces as a declined payment or a wrong record rather than as a typo.

    **It fires only on arithmetic, never on a guess.** The utterance must look like a
    checkable number *and* fail its check digit. Digits that pass are typed with no
    comment, and anything that is not a plausible number is not examined at all — which
    is what keeps a guard like this from training the user to dismiss it (ADR-021: judge
    these on how rarely they fire, not on how much they catch).
    """
    enabled: bool = False
    #: Which checksums to test, in order. `luhn` covers payment cards and many national
    #: IDs; `isbn13`/`isbn10` books; `verhoeff` several government schemes (e.g. Aadhaar).
    schemes: list[str] = field(default_factory=lambda: ["luhn", "isbn13", "isbn10"])
    #: Shortest run of digits worth checking. Below this, false positives dominate —
    #: a 4-digit year or a house number is not a card number, and Luhn will happily
    #: reject it.
    min_digits: int = 12
    #: Offer the single-digit correction when exactly one candidate passes. More than one
    #: candidate means the suggestion would be a guess between them, so none is offered.
    suggest_fix: bool = True


@dataclass
class SembrConfig:
    """v2.9 Wave M — Semantic Line Breaks (ADR-v2-111). OFF by default."""
    enabled: bool = False
    max_len: int = 0


@dataclass
class AcronymsConfig:
    """v2.9 Wave M — Acronym/Glossary First-Use Manager (ADR-v2-114). OFF by default."""
    enabled: bool = False


@dataclass
class StyleguardConfig:
    """v2.9 Wave M — Local Style-Consistency Enforcer (ADR-v2-109). OFF by default."""
    enabled: bool = False
    path: str = "style-rules.toml"    # relative to config dir, or absolute


@dataclass
class SuggestmodeConfig:
    """v2.9 Wave M — Suggestion-Mode Dictation (ADR-v2-113). OFF by default."""
    enabled: bool = False


@dataclass
class ScreenplayConfig:
    """v2.9 Wave M — Screenplay & Dialogue Auto-Format (ADR-v2-110). OFF by default."""
    enabled: bool = False


@dataclass
class SrscapConfig:
    """v2.9 Wave M — Spoken Spaced-Repetition Capture (ADR-v2-112). OFF by default."""
    enabled: bool = False


@dataclass
class DiagramvoxConfig:
    """v2.9 Wave M — Diagrams-as-Code by Voice (ADR-v2-107). OFF by default."""
    enabled: bool = False
    flavor: str = "mermaid"


@dataclass
class ProofbackConfig:
    """v2.9 Wave M — Interruptible Read-Back Proofreading (ADR-v2-108). OFF by default.

    Rides on the Read-Back Loop (``[tts] enabled`` and ``[accessibility] read_back``):
    holding the dictation key while a dictated burst is read back marks the word being
    read, and the next dictated burst replaces the text from that word to the burst's end.
    """
    enabled: bool = False


@dataclass
class HatselectConfig:
    """v2.10 Wave N — HatSelect spoken structural token addressing (ADR-v2-115). OFF by default."""
    enabled: bool = False


@dataclass
class TranslitConfig:
    """v2.10 Wave N — Romanized→Native-Script Transliteration (ADR-v2-116). OFF by default."""
    enabled: bool = False
    scheme: str = "finglish"


@dataclass
class BrailleoutConfig:
    """v2.10 Wave N — BrailleOut Unicode Braille output (ADR-v2-117). OFF by default."""
    enabled: bool = False
    grade: int = 2


@dataclass
class OutlineConfig:
    """v2.10 Wave N — Spoken Outline structuring (ADR-v2-124). OFF by default."""
    enabled: bool = False
    format: str = "markdown"


@dataclass
class DiacritizeConfig:
    """v2.10 Wave N — Diacritics restoration (ADR-v2-122). OFF by default."""
    enabled: bool = False


@dataclass
class SafeglyphConfig:
    """v2.10 Wave N — SafeGlyph confusable-hazard detection (ADR-v2-123). OFF by default."""
    enabled: bool = False


@dataclass
class WordfindConfig:
    """v2.10 Wave N — WordFind offline reverse dictionary (ADR-v2-118). OFF by default."""
    enabled: bool = False
    max_candidates: int = 5


@dataclass
class LoadguardConfig:
    """v2.10 Wave N — LoadGuard cognitive-load guardrails (ADR-v2-121). OFF by default."""
    enabled: bool = False
    threshold: float = 0.7


@dataclass
class EchoConfig:
    """v2.10 Wave N — Echo own-audio replay (ADR-v2-119). OFF by default."""
    enabled: bool = False


@dataclass
class SrpaceConfig:
    """v2.10 Wave N — SRPace screen-reader-paced injection (ADR-v2-120). OFF by default."""
    enabled: bool = False
    wpm: float = 180.0


@dataclass
class ProfilesConfig:
    """v2.10 Wave N — Per-app tone & formatting profiles (ADR-v2-100). OFF by default."""
    app: dict[str, str] = field(default_factory=dict)


@dataclass
class GestureConfig:
    """v2.2 Wave F — Gesture Chords (ADR-v2-043, ADR-v2-147). OFF by default.

    A chord is a set of abstract tokens made together -- a face gesture (`jaw_open`,
    `brow_raise`, `mouth_pucker`, `smile`, `eyes_closed`) and/or a head gesture (`nod`,
    `shake`, `tilt`) -- bound to an abstract action in `[gesture.chords]`::

        [gesture.chords]
        "brow_raise+nod" = "recenter"
        "jaw_open+shake" = "pause_pointer"
        "jaw_open+hold" = "recenter"        # keep the jaw open for `hold_ms`

    `hold` is a sixth kind of token: "the face or tilt tokens now held have stayed held for
    `hold_ms`". It needs at least one holdable token beside it (a face gesture or `tilt`, not
    `nod`/`shake`), and a chord cannot be bound both with and without it.

    **The mapping is empty by default, so enabling the feature does nothing until you bind
    a chord.** An unknown token, an unknown action, and two spellings of one chord are each
    refused (logged, and listed by `yazses gesture status`) rather than guessed at. Face tokens use the thresholds of
    `[facegesture]` (so one calibration serves both); needs `[perception]` and a webcam only
    when a chord uses a sensor token. **None of the numbers below is a measured
    recommendation** -- no false-activation study exists yet (design/eye-control/ROADMAP.md
    P5.4), which is why the head-gesture defaults ask for a deliberate double nod or shake.
    """
    enabled: bool = False
    chords: dict[str, str] = field(default_factory=dict)  # "token+token" -> action; empty = nothing bound
    chord_window_ms: int = 400    # tokens made within this window of the first count as one chord
    refractory_ms: int = 1000     # after a chord, nothing fires until every token is released and this passes
    # A sample older than this is "no signal"; unmeasured placeholder. Bounded like
    # `[headpointer] freshness_ms` and `[handsfree_safety] stale_after_ms`: 0 would call every real
    # sample stale (chords silently dead while Config reports a valid 0), and a huge value means
    # "never stale". Outside (0, 60000] the loader repairs it to 500 and says so.
    freshness_ms: int = field(default=500, metadata={"min_exclusive": 0, "max": 60_000})
    min_confidence: float = 0.5   # samples below this presence confidence are "no signal"
    freeze_tail_ms: int = 300     # keep the pointer frozen this long after a chord token lets go
    onset_rewind_ms: int = 150    # when the freeze lands a frame late, take back up to this much pointer motion since the expression began; 0 = never. Provisional
    hold_ms: int = field(default=800, metadata={"min_exclusive": 0, "max": 60_000})  # the `hold` token: tokens held unchanged this long. Provisional
    # Each leg of a nod/shake must swing at least this far. Bounded (0, 90]: 0 is "no gesture can
    # ever be seen" and the detector would be silently dead. Provisional sanity bound, not measured.
    head_amplitude_deg: float = field(default=10.0, metadata={"min_exclusive": 0, "max": 90})
    head_swings: int = 4          # legs per nod/shake: 4 is a double nod, 2 a single down-up
    head_window_ms: int = 1500    # a nod/shake must complete within this long
    # Roll beyond this, either way, is a tilt. Bounded (0, 90]: at 0 a perfectly level head is "tilted"
    # and the `tilt` token is held for ever (any chord using it fires with no movement at all); past 90
    # no head can reach it. Provisional sanity bound, not measured.
    tilt_deg: float = field(default=20.0, metadata={"min_exclusive": 0, "max": 90})
    tilt_hold_ms: int = 400       # ...held this long


@dataclass
class InterpretConfig:
    """v2.2 Wave F — Two-Way Live Interpreter (ADR-v2-044). OFF by default."""
    enabled: bool = False
    pair: str = "en-es"              # language pair to interpret between


@dataclass
class Config:
    stt: SttConfig = field(default_factory=SttConfig)
    residency: ResidencyConfig = field(default_factory=ResidencyConfig)
    hotkey: HotkeyConfig = field(default_factory=HotkeyConfig)
    audio: AudioConfig = field(default_factory=AudioConfig)
    injection: InjectionConfig = field(default_factory=InjectionConfig)
    general: GeneralConfig = field(default_factory=GeneralConfig)
    streaming: StreamingConfig = field(default_factory=StreamingConfig)
    filters: FiltersConfig = field(default_factory=FiltersConfig)
    accessibility: AccessibilityConfig = field(default_factory=AccessibilityConfig)
    commands: CommandsConfig = field(default_factory=CommandsConfig)
    macros: MacrosConfig = field(default_factory=MacrosConfig)
    revise: ReviseConfig = field(default_factory=ReviseConfig)
    punch_in: PunchInConfig = field(default_factory=PunchInConfig)
    endpoint: EndpointConfig = field(default_factory=EndpointConfig)
    prosody: ProsodyConfig = field(default_factory=ProsodyConfig)
    remote: RemoteConfig = field(default_factory=RemoteConfig)
    emg: EmgConfig = field(default_factory=EmgConfig)
    learning: LearningConfig = field(default_factory=LearningConfig)
    overlay: OverlayConfig = field(default_factory=OverlayConfig)
    tray: TrayConfig = field(default_factory=TrayConfig)
    window: WindowConfig = field(default_factory=WindowConfig)
    tts: TtsConfig = field(default_factory=TtsConfig)
    voiceprint: VoiceprintConfig = field(default_factory=VoiceprintConfig)
    gaze: GazeConfig = field(default_factory=GazeConfig)
    facegesture: FacegestureConfig = field(default_factory=FacegestureConfig)
    perception: PerceptionConfig = field(default_factory=PerceptionConfig)
    camera: CameraConfig = field(default_factory=CameraConfig)
    gaze_refine: GazeRefineConfig = field(default_factory=GazeRefineConfig)
    cocktail: CocktailConfig = field(default_factory=CocktailConfig)
    personalize: PersonalizeConfig = field(default_factory=PersonalizeConfig)
    polyglot: PolyglotConfig = field(default_factory=PolyglotConfig)
    # v2.0.0 Wave A (Voice-First Interaction Layer)
    confidence: ConfidenceConfig = field(default_factory=ConfidenceConfig)
    staged: StagedConfig = field(default_factory=StagedConfig)
    sendto: SendtoConfig = field(default_factory=SendtoConfig)
    context: ContextConfig = field(default_factory=ContextConfig)
    recall: RecallConfig = field(default_factory=RecallConfig)
    agent: AgentConfig = field(default_factory=AgentConfig)
    pilot: PilotConfig = field(default_factory=PilotConfig)
    modality: ModalityConfig = field(default_factory=ModalityConfig)
    activation: ActivationConfig = field(default_factory=ActivationConfig)
    biosignal: BiosignalConfig = field(default_factory=BiosignalConfig)
    continuum: ContinuumConfig = field(default_factory=ContinuumConfig)
    bridge: BridgeConfig = field(default_factory=BridgeConfig)
    translate: TranslateConfig = field(default_factory=TranslateConfig)
    affect: AffectConfig = field(default_factory=AffectConfig)
    denoise: DenoiseConfig = field(default_factory=DenoiseConfig)
    predict: PredictConfig = field(default_factory=PredictConfig)
    voiceguard: VoiceguardConfig = field(default_factory=VoiceguardConfig)
    scribe: ScribeConfig = field(default_factory=ScribeConfig)
    rag: RagConfig = field(default_factory=RagConfig)
    codec: CodecConfig = field(default_factory=CodecConfig)
    hallucination: HallucinationConfig = field(default_factory=HallucinationConfig)
    snippets: SnippetsConfig = field(default_factory=SnippetsConfig)
    phonetic: PhoneticConfig = field(default_factory=PhoneticConfig)
    autostop: AutoStopConfig = field(default_factory=AutoStopConfig)
    mousegrid: MousegridConfig = field(default_factory=MousegridConfig)
    code: CodeConfig = field(default_factory=CodeConfig)
    math: MathConfig = field(default_factory=MathConfig)
    wakeword: WakewordConfig = field(default_factory=WakewordConfig)
    voicehealth: VoicehealthConfig = field(default_factory=VoicehealthConfig)
    coach: CoachConfig = field(default_factory=CoachConfig)
    smartpaste: SmartpasteConfig = field(default_factory=SmartpasteConfig)
    scrub: ScrubConfig = field(default_factory=ScrubConfig)
    reflow: ReflowConfig = field(default_factory=ReflowConfig)
    acoustic_profiles: AcousticProfilesConfig = field(default_factory=AcousticProfilesConfig)
    sentiment: SentimentConfig = field(default_factory=SentimentConfig)
    pronunciation: PronunciationConfig = field(default_factory=PronunciationConfig)
    gesture: GestureConfig = field(default_factory=GestureConfig)
    interpret: InterpretConfig = field(default_factory=InterpretConfig)
    itn: ItnConfig = field(default_factory=ItnConfig)
    redaction: RedactionConfig = field(default_factory=RedactionConfig)
    fieldaware: FieldawareConfig = field(default_factory=FieldawareConfig)
    compose: ComposeConfig = field(default_factory=ComposeConfig)
    gec: GecConfig = field(default_factory=GecConfig)
    screengrounded: ScreengroundedConfig = field(default_factory=ScreengroundedConfig)
    headpointer: HeadpointerConfig = field(default_factory=HeadpointerConfig)
    handsfree_safety: HandsfreeSafetyConfig = field(default_factory=HandsfreeSafetyConfig)
    handsfree: HandsfreeConfig = field(default_factory=HandsfreeConfig)
    lipread: LipreadConfig = field(default_factory=LipreadConfig)
    sign: SignConfig = field(default_factory=SignConfig)
    convert: ConvertConfig = field(default_factory=ConvertConfig)
    temporal: TemporalConfig = field(default_factory=TemporalConfig)
    spreadsheet: SpreadsheetConfig = field(default_factory=SpreadsheetConfig)
    cliphistory: CliphistoryConfig = field(default_factory=CliphistoryConfig)
    audioguard: AudioguardConfig = field(default_factory=AudioguardConfig)
    condense: CondenseConfig = field(default_factory=CondenseConfig)
    slotfill: SlotfillConfig = field(default_factory=SlotfillConfig)
    cmdspotter: CmdspotterConfig = field(default_factory=CmdspotterConfig)
    cmdsafety: CmdsafetyConfig = field(default_factory=CmdsafetyConfig)
    spokenregex: SpokenregexConfig = field(default_factory=SpokenregexConfig)
    markup: MarkupConfig = field(default_factory=MarkupConfig)
    findreplace: FindreplaceConfig = field(default_factory=FindreplaceConfig)
    hotwords: HotwordsConfig = field(default_factory=HotwordsConfig)
    windowctl: WindowctlConfig = field(default_factory=WindowctlConfig)
    cite: CiteConfig = field(default_factory=CiteConfig)
    langroute: LangrouteConfig = field(default_factory=LangrouteConfig)
    latency: LatencyConfig = field(default_factory=LatencyConfig)
    diarize: DiarizeConfig = field(default_factory=DiarizeConfig)
    spelling: SpellingConfig = field(default_factory=SpellingConfig)
    gitvoice: GitvoiceConfig = field(default_factory=GitvoiceConfig)
    reask: ReaskConfig = field(default_factory=ReaskConfig)
    verbatim: VerbatimConfig = field(default_factory=VerbatimConfig)
    corrdict: CorrdictConfig = field(default_factory=CorrdictConfig)
    fileopen: FileopenConfig = field(default_factory=FileopenConfig)
    jump: JumpConfig = field(default_factory=JumpConfig)
    shellpipe: ShellpipeConfig = field(default_factory=ShellpipeConfig)
    mcp: McpConfig = field(default_factory=McpConfig)
    recimport: RecimportConfig = field(default_factory=RecimportConfig)
    meeting: MeetingConfig = field(default_factory=MeetingConfig)
    crowdproof: CrowdproofConfig = field(default_factory=CrowdproofConfig)
    chords: ChordsConfig = field(default_factory=ChordsConfig)
    compute: ComputeConfig = field(default_factory=ComputeConfig)
    casetransform: CasetransformConfig = field(default_factory=CasetransformConfig)
    autopair: AutopairConfig = field(default_factory=AutopairConfig)
    timeline: TimelineConfig = field(default_factory=TimelineConfig)
    bookmarks: BookmarksConfig = field(default_factory=BookmarksConfig)
    tablecsv: TablecsvConfig = field(default_factory=TablecsvConfig)
    wordgoal: WordgoalConfig = field(default_factory=WordgoalConfig)
    voicetimer: VoicetimerConfig = field(default_factory=VoicetimerConfig)
    focusprofile: FocusprofileConfig = field(default_factory=FocusprofileConfig)
    vocaljoystick: VocaljoystickConfig = field(default_factory=VocaljoystickConfig)
    earcon: EarconConfig = field(default_factory=EarconConfig)
    spatialvad: SpatialvadConfig = field(default_factory=SpatialvadConfig)
    prosodypunct: ProsodypunctConfig = field(default_factory=ProsodypunctConfig)
    hesitation: HesitationConfig = field(default_factory=HesitationConfig)
    contour: ContourConfig = field(default_factory=ContourConfig)
    breath: BreathConfig = field(default_factory=BreathConfig)
    whispermode: WhispermodeConfig = field(default_factory=WhispermodeConfig)
    mouthswitch: MouthswitchConfig = field(default_factory=MouthswitchConfig)
    involuntary: InvoluntaryConfig = field(default_factory=InvoluntaryConfig)
    morsevox: MorsevoxConfig = field(default_factory=MorsevoxConfig)
    checkdigit: CheckdigitConfig = field(default_factory=CheckdigitConfig)
    sembr: SembrConfig = field(default_factory=SembrConfig)
    acronyms: AcronymsConfig = field(default_factory=AcronymsConfig)
    styleguard: StyleguardConfig = field(default_factory=StyleguardConfig)
    suggestmode: SuggestmodeConfig = field(default_factory=SuggestmodeConfig)
    screenplay: ScreenplayConfig = field(default_factory=ScreenplayConfig)
    srscap: SrscapConfig = field(default_factory=SrscapConfig)
    diagramvox: DiagramvoxConfig = field(default_factory=DiagramvoxConfig)
    proofback: ProofbackConfig = field(default_factory=ProofbackConfig)
    hatselect: HatselectConfig = field(default_factory=HatselectConfig)
    translit: TranslitConfig = field(default_factory=TranslitConfig)
    brailleout: BrailleoutConfig = field(default_factory=BrailleoutConfig)
    outline: OutlineConfig = field(default_factory=OutlineConfig)
    diacritize: DiacritizeConfig = field(default_factory=DiacritizeConfig)
    safeglyph: SafeglyphConfig = field(default_factory=SafeglyphConfig)
    wordfind: WordfindConfig = field(default_factory=WordfindConfig)
    loadguard: LoadguardConfig = field(default_factory=LoadguardConfig)
    echo: EchoConfig = field(default_factory=EchoConfig)
    srpace: SrpaceConfig = field(default_factory=SrpaceConfig)
    profiles: ProfilesConfig = field(default_factory=ProfilesConfig)


def handsfree_preset(config: Config) -> HandsfreeConfig:
    """``[handsfree]`` as the file says it, for the capability *status* surfaces only.

    The preset is expanded by the loader into ordinary keys (ADR-v2-148), and nothing at run
    time may branch on this section (`tests/test_handsfree_no_second_path.py`). The features
    registry still has to show the one switch as on or off, so this is the one named place
    that reads it, and the same test pins its callers to the registry.
    """
    return config.handsfree


def _load_filters(data: dict) -> FiltersConfig:
    filters_raw = data.get("filters", {})
    disf_raw = filters_raw.get("disfluency", {})
    return FiltersConfig(disfluency=DisfluencyConfig(**disf_raw))


def _load_emg(data: dict) -> EmgConfig:
    raw = data.get("emg", {})
    return EmgConfig(
        device_port=raw.get("device_port", ""),
        baud_rate=raw.get("baud_rate", 115200),
        ble_address=raw.get("ble_address", ""),
        mode=raw.get("mode", "command"),
        command_map=raw.get("command_map", {}),
    )


def default_config_path() -> Path:
    """Where the config is read from when no path is given.

    A named seam rather than an expression inlined into ``load_config_checked``, for
    two reasons. It was copied by hand into ``system/firstrun.py`` with a docstring
    saying it "mirrors ``config.load_config``'s default" — a comment is not a
    mechanism, and the seeding path and the loading path drifting apart would leave a
    daemon reading a file nothing writes. And the whole test suite calls
    ``load_config(None)`` meaning *the defaults*, which silently meant *whatever is on
    the developer's machine* until a fixture could point this somewhere empty.

    It also resolves through the platform layer rather than restating a POSIX path:
    ``Path.home() / ".config"`` **is** the config dir on Linux by coincidence, but it
    is a directory nothing writes to on Windows (the product uses
    ``%LOCALAPPDATA%\\yazses``) or macOS (``~/Library/Application Support``). The
    daemon loaded ``load_config()`` with no path, so on those two it read defaults
    forever while the CLI read and wrote the platform file: ``yazses hotkey set
    left_ctrl`` updated the file, ``yazses status`` kept reporting ``right_ctrl`` —
    the platform default — and no restart could ever help, because no restart had
    ever looked at that file. Recorded as #330.

    The factory import is function-local on purpose: ``platform.factory`` must never
    need ``yazses.config`` at module level, and this is the one edge where config
    reaches for a path. ``get_paths()`` resolves platformdirs directly even where no
    OS backend exists, so the OS-independent half of the product gets the same answer
    as the half with a backend.
    """
    from yazses.platform.factory import get_paths

    return get_paths().config_file


def legacy_default_config_path() -> Path:
    """The path ``default_config_path`` returned before #330 — a historical fact.

    The pre-#330 seam restated ``Path.home() / ".config" / "yazses" /
    "config.toml"`` on every platform, so that is where first-run seeding
    stranded configs on Windows and macOS. Named here — the module that owns
    the live seam — rather than restated by callers: ``system.firstrun.
    migrate_legacy_config`` moves files at this path to wherever
    ``default_config_path()`` points today. On Linux the two coincide, which
    is exactly why nothing on Linux was ever stranded.
    """
    return Path.home() / ".config" / "yazses" / "config.toml"


@dataclass(frozen=True)
class LoadedConfig:
    """A config, plus everything that was wrong with the file it came from."""

    config: Config
    problems: list[ConfigProblem]
    path: Path | None


def load_config_checked(path: Path | None = None) -> LoadedConfig:
    """Load the config, repairing what can be repaired and reporting the rest.

    Deliberately total: there is no input to this function that makes it raise. A
    dictation daemon that refuses to start because of one mistyped line is useless in
    exactly the moment you reach for the key, so a broken file degrades to defaults and
    the reasons come back in ``problems`` for the daemon to log and ``doctor`` to show.

    Sections are built by walking ``Config``'s own fields, so a new section is covered the
    day it is added rather than the day someone remembers to update this function.
    """
    if path is None:
        path = default_config_path()
    problems: list[ConfigProblem] = []
    if not path.exists():
        return LoadedConfig(Config(), problems, None)

    try:
        data = tomlio.read(path)
    except (tomllib.TOMLDecodeError, OSError, ValueError) as exc:
        # Unparseable file: still start, on defaults, and say so loudly. Refusing to run
        # would turn a typo into "my dictation is gone" with no way to hear why.
        problems.append(
            ConfigProblem("", "", f"could not be read ({exc}); using defaults throughout", False)
        )
        return LoadedConfig(Config(), problems, path)

    # The hands-free preset (ADR-v2-148) is a rewrite of the *raw file* into the ordinary keys a
    # user could have written, done before any section is built, so everything downstream reads
    # an ordinary config. It is the only thing that ever reads `[handsfree]`.
    from yazses.handsfree.preset import resolve_raw

    data, preset = resolve_raw(data)
    # The refusal is computed whether or not the preset was asked for.
    if preset.requested and preset.refusal:
        problems.append(ConfigProblem("handsfree", "enabled", f"preset not applied: {preset.refusal}", False))

    hints = typing.get_type_hints(Config)
    fields = {f.name for f in dataclasses.fields(Config)}
    for name in data:
        if name not in fields:
            problems.append(
                ConfigProblem(str(name), "", "is not a known section; ignored", False)
            )

    sections = {
        name: build_section(hints[name], data[name], name, problems)
        for name in fields
        if name in data
    }
    config = Config(**sections)
    problems.extend(_chord_problems(config))
    problems.extend(_switch_problems(config))
    problems.extend(_biosignal_problems(config))
    config = _apply_presets(config)
    config = _apply_shared_camera(config)
    # Which safety keys the *file* weakens: a refused preset leaves the built config on defaults,
    # which look the same as a value the user wrote. Not a field, so not a config section.
    setattr(config, "handsfree_weakened", tuple(
        f"[{item.setting.section}] {item.setting.key}"
        for item in preset.resolved
        if item.setting.protected and item.overridden
    ))
    # After the presets, so the pair judged is the one the daemon will build (#515).
    problems.extend(language_pairing_problems(config))
    return LoadedConfig(config, problems, path)


def _switch_problems(config: Config) -> list[ConfigProblem]:
    """Why any ``[[facegesture.switches]]`` entry will not be used, found at load, not at fire time.

    ``facegesture.switches.parse_bindings`` is the one place a mapping is understood, and it
    already skips (never coerces) what it cannot honour. Before this, only the camera backend
    asked it, so a typo in ``intent`` loaded clean, ``doctor`` reported nothing wrong, and the
    reason surfaced only as a log line when the daemon built the switch -- or never, for a user
    who does not read the log. Asking here puts the line, and the valid names, in front of
    ``doctor`` and the config log. Never raises; costs nothing for the shipped empty list.
    """
    face = config.facegesture
    if not face.switches:
        return []
    try:
        from yazses.facegesture.detector import DEFAULT_GESTURE, GESTURES
        from yazses.facegesture.switches import parse_bindings

        primary = (face.gesture or DEFAULT_GESTURE).strip().lower()
        if primary not in GESTURES:
            primary = DEFAULT_GESTURE  # the key's own problem is reported by its enum check
        _, refused = parse_bindings(face.switches, primary, face.mode)
    except Exception:  # a mapping check must never be what stops the daemon starting
        return []
    return [ConfigProblem("facegesture", "switches", reason, False) for reason in refused]


#: The strength labels `[biosignal] mode_map` may name, and the modes they may map to.
_BIOSIGNAL_STRENGTHS = ("light", "hard", "on")
_BIOSIGNAL_MODES = ("command", "full_text")
#: The discrete events `[biosignal] intent_map` may name.
_BIOSIGNAL_EVENTS = ("double_blink", "jaw_clench")


def _biosignal_problems(config: Config) -> list[ConfigProblem]:
    """Why any ``[biosignal]`` map entry will not be used, found at load, not at fire time.

    ``mode_map`` and ``intent_map`` are free tables, so the type check cannot see a
    mistyped mode -- and a mistyped mode that fell through to the other branch would turn a
    command squeeze into typed dictation (the `[emg] mode` failure, repeated per entry).
    Entries are reported and then left to the runtime, which ignores what it cannot honour.
    Reads plain data only: nothing from ``yazses.biosignal`` is imported, so a config that
    never sets the section pays nothing. Never raises.
    """
    bio = config.biosignal
    if not bio.enabled:
        return []
    problems: list[ConfigProblem] = []
    try:
        for strength, mode in bio.mode_map.items():
            if strength not in _BIOSIGNAL_STRENGTHS:
                problems.append(ConfigProblem(
                    "biosignal", "mode_map",
                    f"{strength!r} is not a squeeze strength ({', '.join(_BIOSIGNAL_STRENGTHS)}); ignored",
                    False))
            elif str(mode).strip().lower() not in _BIOSIGNAL_MODES:
                problems.append(ConfigProblem(
                    "biosignal", "mode_map",
                    f"{strength} = {mode!r} is not a mode ({', '.join(_BIOSIGNAL_MODES)}); ignored",
                    False))
        for event, phrase in bio.intent_map.items():
            if event not in _BIOSIGNAL_EVENTS:
                problems.append(ConfigProblem(
                    "biosignal", "intent_map",
                    f"{event!r} is not an event ({', '.join(_BIOSIGNAL_EVENTS)}); ignored", False))
            elif not str(phrase).strip():
                problems.append(ConfigProblem(
                    "biosignal", "intent_map", f"{event} has an empty command; ignored", False))
        if bio.max_cancelled_per_hour < 0:
            problems.append(ConfigProblem(
                "biosignal", "max_cancelled_per_hour",
                f"{bio.max_cancelled_per_hour} is negative; use 0 for no budget", False))
        # The metadata bounds reject these at load; this names a value that is out of range
        # (or NaN, which a plain comparison misses) in the same place as the map problems.
        for key, low_b, high_b in (("calibration_max_age_days", 1.0, 365.0),
                                   ("watchdog_seconds", 0.5, 30.0),
                                   ("min_event_confidence", 0.0, 1.0)):
            value = float(getattr(bio, key))
            if not (low_b <= value <= high_b):
                problems.append(ConfigProblem(
                    "biosignal", key,
                    f"{value} is outside {low_b:g}..{high_b:g}; the default is used instead",
                    False))
        if not (bio.emg or bio.double_blink or bio.jaw_clench):
            problems.append(ConfigProblem(
                "biosignal", "emg",
                "emg, double_blink and jaw_clench are all off; no detector runs, so the "
                "source streams but nothing can fire", False))
        # The blink/clench intents go through the `[activation]` gate, whose two thresholds
        # the daemon now reads for them: a floor above the threshold would reject every
        # intent that should have asked for a confirmation, so say so at load.
        act = config.activation
        if act.enabled:
            low, high = float(act.reject_floor), float(act.confirm_threshold)
            if not (0.0 <= low <= 1.0 and 0.0 <= high <= 1.0):
                problems.append(ConfigProblem(
                    "activation", "confirm_threshold",
                    "confirm_threshold and reject_floor are confidences and must be between "
                    "0 and 1; biosignal intents use the built-in 0.90 / 0.50 instead", False))
            elif low > high:
                problems.append(ConfigProblem(
                    "activation", "reject_floor",
                    f"reject_floor {low} is above confirm_threshold {high}; biosignal "
                    "intents use the built-in 0.90 / 0.50 instead", False))
    except Exception:  # a map check must never be what stops the daemon starting
        return []
    return problems


def _chord_problems(config: Config) -> list[ConfigProblem]:
    """Why any ``[gesture.chords]`` entry will not be used, found at load rather than at start.

    ``gesture.engine.parse_chords`` is the one place a chord is understood and it already skips
    what it cannot honour; this only asks it early so ``doctor`` and the log name the line. Never
    raises, and costs nothing for the shipped empty table.
    """
    chords = config.gesture.chords
    if not chords:
        return []
    try:
        from yazses.gesture.engine import parse_chords, shadowed_chords, switch_collisions

        bound, refused = parse_chords(chords)
        # Chords that stay bound but will not behave as written. `repaired=True` because nothing
        # was dropped (doctor shows a WARN, not a "using default" FAIL).
        notes = shadowed_chords(bound)
        if config.gesture.enabled and config.facegesture.enabled:
            from yazses.facegesture.switches import parse_bindings

            switches, _ = parse_bindings(
                config.facegesture.switches, config.facegesture.gesture, config.facegesture.mode
            )
            notes.extend(switch_collisions(bound, switches))
    except Exception:  # a chord check must never be what stops the daemon starting
        return []
    return [ConfigProblem("gesture.chords", "", reason, False) for reason in refused] + [
        ConfigProblem("gesture.chords", "", note, True) for note in notes
    ]


def load_config(path: Path | None = None) -> Config:
    """Load the config. Never raises; problems are logged and the daemon carries on."""
    loaded = load_config_checked(path)
    for problem in loaded.problems:
        log.warning("config.toml: %s", problem)
    return loaded.config


def _apply_shared_camera(cfg: Config) -> Config:
    """Let ``[camera] index`` (when chosen, >= 0) set every feature's camera (#924).

    Unset (-1, the default) leaves the three legacy ``camera_index`` keys exactly as
    written, so an install that never ran ``yazses camera use`` is unchanged.
    """
    from yazses.perception.devices import effective_camera_index

    shared = cfg.camera.index
    for section in (cfg.gaze, cfg.facegesture, cfg.perception):
        section.camera_index = effective_camera_index(shared, section.camera_index)
    return cfg


def _apply_presets(cfg: Config) -> Config:
    """Apply convenience presets that flip several keys from one switch.

    Dysfluency-Friendly Mode (ADR-015): enable the disfluency collapse pass and
    widen pre-speech padding. It does NOT alter endpointing — YazSes is hold-to-talk,
    so the user controls utterance end.

    The padding widening was written for delayed voice onset and **that is not what it
    does**, which is worth saying where it happens rather than leaving it for someone to
    rediscover. `pre_speech_padding_ms` sizes two things: a ring buffer of real
    pre-keypress audio, which is deliberately never fed (see
    `tests/test_pre_speech_buffer_is_never_fed.py` — feeding it means listening while
    the key is up), and a block of synthetic silence prepended before decode, which was
    measured on 200 utterances and does nothing when the onset is intact
    (`docs/benchmarks.md`). A soft, slow onset after the key goes down is *captured*;
    nothing is missing, so there is nothing for padding to restore. What actually helps
    that user is the gate the quiet speech has to clear — `[accessibility]
    vad_threshold`, which `yazses mic-level --set` and the enrollment wizard tune, and
    which `adaptive_vad` lowers on its own when a run of bursts is discarded.

    The widening is kept because it is harmless and because narrowing an accessibility
    preset on the strength of one corpus of read speech would be the wrong direction to
    be wrong in.
    """
    if cfg.accessibility.dysfluency_friendly:
        cfg.filters.disfluency.collapse_repetitions = True
        cfg.filters.disfluency.collapse_prolongations = True
        cfg.accessibility.pre_speech_padding_ms = max(
            cfg.accessibility.pre_speech_padding_ms, 400
        )
    return cfg
