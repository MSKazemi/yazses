"""Cross-platform daemon orchestrator.

Wires the hotkey backend → audio recorder → STT engine → injector pipeline,
exposes a JSON-RPC IPC server for the CLI and tray, and manages PID/signal
lifecycle. All platform-specific concerns are reached through
:mod:`yazses.platform`.
"""

from __future__ import annotations

import contextlib
import dataclasses
import functools
import logging
import os
import re
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass
from types import FrameType
from typing import TYPE_CHECKING, Any

import numpy as np

if TYPE_CHECKING:
    from pathlib import Path

    # All imported lazily at runtime (in _build_gaze_targeter and the other builders
    # below) so the optional/heavy dependencies stay dormant; the names exist here only
    # so the `X | None` attribute annotations resolve for the type checker.
    from yazses.acoustic.gate import AcousticGate
    from yazses.bookmarks.service import BookmarkService
    from yazses.commands.profiles import Keymap, ProfileRegistry
    from yazses.earcon.play import EarconPlayer
    from yazses.endpoint.autostop import AutoStopTurn
    from yazses.gaze.camera_binding import CameraBinding, CameraRef
    from yazses.gaze.refine_runtime import RefinementRuntime
    from yazses.gaze.targeter import GazeTargeter
    from yazses.handsfree.holdowner import HoldOwner
    from yazses.handsfree.switchhold import SwitchHold
    from yazses.hesitation.stream import HesitationMonitor
    from yazses.hotkeys.toggle import ToggleTurn
    from yazses.inject.replace import InjectionTally, ReplacementOutcome, ReplacementSteps, Wording
    from yazses.inject.target import TargetDetector
    from yazses.latency.pool import EnginePool
    from yazses.learning.capture import CorpusWriter
    from yazses.learning.edit_watch import EditWatcher
    from yazses.meeting.controller import MeetingController
    from yazses.meeting.lock import MeetingLock
    from yazses.perception import SharedPerceptionSource
    from yazses.perception.coverwatch import CoverWatch
    from yazses.perception.saved import SavedCamera
    from yazses.perception.switch import CameraSwitch
    from yazses.pilot.service import PilotService
    from yazses.predict.runtime import PredictRuntime
    from yazses.predict.session import Suggestion
    from yazses.proofback.bargein import ProofbackController, ProofTarget, ReadbackSession
    from yazses.reask.gate import ReaskGate
    from yazses.screengrounded.sampler import ScreenTermSampler
    from yazses.stt.resident import IdleUnloadEngine
    from yazses.styleguard.rules import Rule as StyleRule
    from yazses.system.single_instance import SingleInstanceLock
    from yazses.timeline.history import InjectionTimeline
    from yazses.tts.base import TtsBackend
    from yazses.verbatim.gate import VerbatimGate
    from yazses.voiceprint.base import SpeakerEmbedder

from yazses.audio.adaptive_vad import AdaptiveThreshold
from yazses.audio.device_monitor import DeviceMonitor, SilentStreakTracker, capture_proved
from yazses.audio.mic_prompt import MicPrompt
from yazses.audio.padding import PreSpeechRingBuffer
from yazses.audio.recorder import AudioRecorder
from yazses.audio.speech_presence import (
    prime_detector,
    speech_check_applies,
    speech_verdict,
)
from yazses.audio.vad_calibrated import is_silent_calibrated
from yazses.cmdsafety.classify import ConfirmGate
from yazses.commands.dispatch import dispatch as cmd_dispatch
from yazses.commands.dispatch import types_text
from yazses.commands.grammar import CommandIntent, IntentType, classify
from yazses.commands.grammars.registry import resolve_command_language
from yazses.commands.macros import MacroContext, build_macro_table
from yazses.commands.revise import DictationLedger, parse_revise
from yazses.config import Config, DisfluencyConfig, RedactionConfig, load_config
from yazses.core.inflight import InFlight
from yazses.inject.erase import (
    CopiedAfterPartialTyping,
    PartialEraseError,
    backspace_count,
    send_backspaces,
)
from yazses.inject.streaming import StreamingInjector
from yazses.ipc.protocol import Request
from yazses.mcp.budget import HOLD_RETRY_S, InterruptBudget
from yazses.platform import Platform, get_platform
from yazses.platform.base import (
    PRIMARY_MODIFIER_CMD,
    PRIMARY_MODIFIER_CTRL,
    HotkeyBackend,
    HotkeyPermissionError,
    InjectorBackend,
    IpcServer,
    TrayState,
)
from yazses.postprocess.cjk import count_words
from yazses.postprocess.cleaner import clean_text
from yazses.postprocess.llm_cleanup import LlmCleaner, build_cleaner, join_added_lines
from yazses.postprocess.prosody import Word, annotate
from yazses.postprocess.punch_in import apply_top_candidate
from yazses.postprocess.spacing import continuation_prefix
from yazses.postprocess.voice_punctuation import apply_voice_punctuation
from yazses.remote.forwarder import RemoteForwarder
from yazses.remote.local_proxy import RemoteInjectorProxy
from yazses.spokencmd.registry import build_handlers as build_spoken_handlers
from yazses.spokencmd.router import route as route_spoken
from yazses.spokencmd.timers import TimerService
from yazses.staged.buffer import StagedAction, StagedBuffer
from yazses.staged.buffer import classify as staged_classify
from yazses.staged.buffer import describe as staged_describe
from yazses.stt.base import SttEngine
from yazses.stt.endpoint import EndpointAnticipator
from yazses.stt.errors import ModelUnavailableError
from yazses.stt.factory import build_engine, describe_active_engine
from yazses.stt.filters.disfluency import filter_transcript
from yazses.stt.latency import LatencyWindow
from yazses.stt.streaming import StreamingEngine
from yazses.stt.vocabulary import is_prompt_echo
from yazses.system.outcomes import OutcomeWindow, classify_outcome
from yazses.system.relaunch import Mode, command_for
from yazses.system.uptime import monotonic_including_suspend

# `[earcon]`, `[learning]`, `[styleguard]` and `[tts]` are imported inside the branch
# that runs when each is enabled, never here: a feature that is off must cost a
# default start no import (tests/test_base_weight_budget.py,
# docs/contribute/startup-budget.md).

log = logging.getLogger(__name__)

#: What the daemon logs at start when `[polyglot] enabled = true`. Code-switch routing
#: (ADR-v2-008) has no producer for the per-span language IDs it needs, so nothing
#: routes; this replaced a log line that announced routing as "active".
POLYGLOT_NOT_WIRED_WARNING = (
    "[polyglot] is enabled, but code-switch routing is not wired in this build: every "
    "burst is decoded by the [stt] model, and [polyglot] pair, adapter_path and mer_gate "
    "are not used. Clear it with `yazses features disable polyglot`."
)
#: Daemon states in which Vocal Morse may listen and type (ADR-v2-105). Every other state
#: means the microphone or the user is busy with something else -- a hold-to-talk
#: recording, a meeting, read-back speaking aloud, enrollment -- and Morse mode yields.
#: TRANSCRIBING and INJECTING are included because that is the state the spoken
#: "morse mode" command is heard in: excluding them would end the mode as it began.
_MORSE_QUIET_STATES = frozenset({TrayState.IDLE, TrayState.TRANSCRIBING, TrayState.INJECTING})
#: How often the ask_human listener reads the mic level: the hands-free watcher's
#: cadence (`_autostop_watch`), well under the 0.3 s silence floor.
_ASK_HUMAN_POLL_S = 0.05
#: How long a take the recording cap kept (#1020) holds off other sources. Past this its
#: key-up is taken as lost, so a switch user is not locked out until that key is pressed.
_CAPPED_KEY_UP_WAIT_S = 300.0
#: Command actions that neither change the text nor move the caret, so "scratch that"
#: and the undo timeline stay valid after them. Anything not listed is assumed to.
_KEEPS_TYPED_TEXT = frozenset({"copy", "save"})
#: Commands that take typed words back, so "send to" must not hand over that burst.
_RETRACTS_TYPED_TEXT = frozenset({"undo", "undo_n", "delete_words", "delete_lines"})
#: Commands that only move or scroll, so they still reach the app while staged text is
#: pending. Anything not listed is held: it could edit or submit the document.
_RUNS_WHILE_STAGED = frozenset({
    "page_up", "page_down", "line_home", "line_end",
    "arrow_up", "arrow_down", "arrow_left", "arrow_right",
})
#: How often a latched toggle recording (`[hotkey] mode = "toggle"`, #869) is checked
#: against the `max_record_seconds` cap and for having ended some other way.
_TOGGLE_POLL_S = 0.1
#: How long a burst waits for the corpus lock before mining it at a later burst instead.
#: A start-up prune or a `corpus destroy` can hold it, and the words are waiting.
_CORPUS_MINE_WAIT_S = 2.0
#: States in which a toggle-mode press neither starts nor stops anything: the previous
#: dictation is still being transcribed or typed, or the microphone belongs to enrollment.
#: READBACK and MEETING are absent on purpose: a press there starts dictation (and barges
#: in on read-back) exactly as a hold-to-talk press does.
#: States that belong to a burst, a meeting or enrolment in progress. A remote session
#: coming up must not overwrite them.
_REMOTE_KEEPS_STATES = frozenset(
    {TrayState.RECORDING, TrayState.TRANSCRIBING, TrayState.INJECTING,
     TrayState.MEETING, TrayState.ENROLLING}
)
_TOGGLE_BUSY_STATES = frozenset(
    {TrayState.TRANSCRIBING, TrayState.INJECTING, TrayState.LOADING, TrayState.ENROLLING}
)


class _SilentEarcon:
    """What ``Daemon._earcon`` is while ``[earcon]`` is off.

    `EarconPlayer(False).play` returns at once and is constructed once, so this is
    the same behaviour without importing `yazses.earcon` on every start. Kept beside
    the daemon because it is the daemon's seam, not part of the feature.
    """

    enabled = False

    def play(self, event: str, confidence: float | None = None) -> None:
        return None


#: The name the biosignal source goes by in the global hands-free gate (ADR-v2-148).
_BIOSIGNAL_SAFETY_SOURCE = "biosignal"
#: Daemon states in which the user is speaking: a dictation turn is being recorded (this
#: includes a turn a squeeze itself started) or a meeting is being captured. Jaw and face
#: EMG during these is articulation, not a deliberate clench.
_BIOSIGNAL_SPEAKING_STATES = frozenset({TrayState.RECORDING, TrayState.MEETING})
#: How recent the newest biosignal block must be for the source to count as alive to the
#: hands-free gate. Far above any block interval (tens of ms .. ~250 ms for a BLE headband),
#: and the gate's own staleness window comes on top of it.
_BIOSIGNAL_FRESH_S = 1.0
#: How long, with fresh samples, a hold-only biosignal source waits before re-arming itself
#: after a *stale* disarm (the facegesture amendment to ADR-v2-148; pause/fault still need
#: an explicit Resume). Unmeasured; same placeholder as the face switch.
_BIOSIGNAL_REARM_AFTER_MS = 1500.0
#: How often the biosignal watcher feeds and polls the hands-free gate.
_BIOSIGNAL_GUARD_POLL_S = 0.1
#: The camera inputs `handsfree pause` stops through the camera switch while the global stop
#: is off (#1017): camera-consumer name -> the name the reply and the panel use. With the
#: gate on, `handsfree pause` pauses the gate and does not touch them, as before.
_HANDSFREE_CAMERA_INPUTS: dict[str, str] = {"facegesture": "Face switch", "gaze": "Gaze"}
#: Shown by `yazses camera status` while `handsfree pause` holds a camera input.
_HANDSFREE_CAMERA_NOTE = (
    "Paused by `yazses handsfree pause`: {names}. `yazses camera on` does not reopen them; "
    "`yazses handsfree resume` does."
)


def _handsfree_paused_inputs(switch) -> tuple[str, ...]:
    """The user-facing names of the camera inputs `handsfree pause` holds now (#1017)."""
    if switch is None:
        return ()
    return tuple(
        _HANDSFREE_CAMERA_INPUTS[name] for name in switch.withheld
        if name in _HANDSFREE_CAMERA_INPUTS
    )


def _handsfree_paused_switches(daemon) -> tuple[str, ...]:
    """The `[emg]` switch and Gesture Chords, when `handsfree pause` holds them with the
    global stop off."""
    if getattr(daemon, "_handsfree_safety", None) is not None:
        return ()
    held: tuple[str, ...] = ()
    if (
        getattr(daemon, "_handsfree_switches_paused", False)
        and getattr(daemon, "_emg_hold", None) is not None
    ):
        held = ("EMG switch",)
    if getattr(daemon, "_handsfree_paused_gesture", False):
        runner = getattr(getattr(daemon, "_gesture", None), "runner", None)
        # `yazses gesture resume` lifts it on its own; then it is not held any more.
        if runner is not None and runner.engine.paused:
            held += ("Gesture Chords",)
    return held


def _handsfree_camera_note(switch) -> str:
    names = _handsfree_paused_inputs(switch)
    return _HANDSFREE_CAMERA_NOTE.format(names=", ".join(names)) if names else ""


class _BiosignalGuarded:
    """The biosignal source plus a watcher thread for the global hands-free gate.

    The daemon starts an activation source as ``source.run`` on a thread and stops it with
    ``source.stop()``. This wraps the real source (the runner, or the older persistence
    adapter) and, only while it runs, calls ``tick`` every ``_BIOSIGNAL_GUARD_POLL_S``:
    that is what feeds the gate a heartbeat while blocks arrive and releases a held squeeze
    the moment a pause lands -- a pause must not wait for the user to relax their muscle
    before the microphone closes. Every other attribute is the wrapped source's own.

    Shutdown order (``stop``): (1) stop the watcher, so no gate poll races the release below;
    (2) ``inner.stop()`` -- the runner releases any held squeeze synchronously and saves its
    ledger on this thread, even if its own thread is stuck in a hung read; (3) join the
    watcher and wait (bounded) for ``run`` to return. Each step is isolated: a failure in
    one is logged and never skips the next, because the key-release and the ledger save are
    the two things that must happen.
    """

    #: How long ``stop`` waits for the watcher and for ``run`` to return. Short: both are
    #: daemon threads, and the process must not hang on a source stuck in a device read.
    _JOIN_S = 1.0

    def __init__(self, inner: Any, tick: Callable[[], object]) -> None:
        self._inner = inner
        self._tick = tick
        self._halt = threading.Event()
        self._finished = threading.Event()
        self._finished.set()  # not running yet: nothing to wait for
        self._watcher: threading.Thread | None = None
        self._run_thread: threading.Thread | None = None

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)

    def run(self) -> None:
        self._halt.clear()
        self._finished.clear()
        self._run_thread = threading.current_thread()
        watcher = threading.Thread(target=self._watch, name="biosignal-guard", daemon=True)
        self._watcher = watcher
        watcher.start()
        try:
            self._inner.run()
        finally:
            self._halt.set()
            if watcher is not threading.current_thread():
                watcher.join(timeout=self._JOIN_S)
            self._finished.set()

    def stop(self) -> None:
        self._halt.set()                 # 1. the watcher stops polling the gate
        try:
            self._inner.stop()           # 2. release a held squeeze, save the ledger
        except Exception:
            log.exception("Biosignal source stop raised")
        watcher = self._watcher
        try:
            if watcher is not None and watcher is not threading.current_thread():
                watcher.join(timeout=self._JOIN_S)   # 3. join the watcher ...
            if self._run_thread is not threading.current_thread():
                self._finished.wait(timeout=self._JOIN_S)   # ... and the run loop
        except Exception:
            log.debug("biosignal guard join failed", exc_info=True)

    def _watch(self) -> None:
        while not self._halt.wait(_BIOSIGNAL_GUARD_POLL_S):
            try:
                self._tick()
            except Exception:  # a watcher that dies would leave a pause unenforced
                log.debug("biosignal guard tick failed", exc_info=True)


@functools.cache
def _running_version() -> str:
    """The version of the yazses package this daemon imported. Never raises.

    Deferred rather than module-level: `importlib.metadata` is the single most
    expensive import in the tree (52 ms, measured), and CLI start-up cost is
    guarded by `tests/test_cli_startup_cost.py`.

    Cached because this is not a one-shot: `_handle_status` reads it on **every**
    IPC status call, and the pollers are relentless -- the overlay asks 4x a second
    while idle and 20x while recording, the tray 1x and 6.7x. The lookup is not
    free: `importlib.metadata.version` walks `sys.path` for a `.dist-info` on each
    call and cost **2.1 ms** measured here, so an idle daemon with the overlay on
    spent ~30 s of CPU an hour re-reading a string that cannot change -- inside
    `self._lock`, the same mutex `_on_hold_start` takes when the key goes down.
    A process runs the build it imported; that is the very fact this field exists
    to report, so one lookup is all there can be to do.
    """
    try:
        from importlib.metadata import version

        return version("yazses")
    except Exception:
        return ""



def should_launch_overlay(
    config: Config, env: Mapping[str, str], *, platform: str | None = None
) -> bool:
    """Whether the daemon should auto-spawn the voice-activity overlay.

    Only when enabled in ``[overlay]`` AND a graphical session is present. The second
    half used to be a bare ``DISPLAY``/``WAYLAND_DISPLAY`` test -- an X11/Wayland
    question, not a desktop one -- so the sonar overlay was never spawned on Windows
    or macOS, on any install, while dictation itself worked perfectly. A suppressed
    overlay is indistinguishable from one the user switched off, which is why it went
    unreported for so long. See :mod:`yazses.system.graphical`. Headless servers and
    the test suite still never spawn it.
    """
    from yazses.system.graphical import has_graphical_session

    if not config.overlay.enabled:
        return False
    if overlay_steals_focus(env, platform=platform):
        return False
    return has_graphical_session(env, platform=platform)


def overlay_steals_focus(env: Mapping[str, str], *, platform: str | None = None) -> bool:
    """True where showing the overlay takes keyboard focus away from the user's app.

    Under a native Wayland Qt session the compositor (Mutter, measured on GNOME 46)
    focuses every new top-level window. ``WindowDoesNotAcceptFocus`` and
    ``WA_ShowWithoutActivating`` are X11 hints with no Wayland equivalent, so the
    overlay appears the moment the hotkey goes down and the dictated text is typed
    into *it* -- the daemon logs "Injecting N chars", ``status`` reports the burst as
    typed, and nothing shows up anywhere. An overlay that eats the dictation is worse
    than none, so it is not spawned there. Setting ``QT_QPA_PLATFORM`` explicitly
    (e.g. ``xcb``) says the user has chosen where it goes, and lifts the block.
    """
    import sys

    platform = sys.platform if platform is None else platform
    if not platform.startswith("linux") or env.get("QT_QPA_PLATFORM"):
        return False
    return bool(env.get("WAYLAND_DISPLAY")) or env.get("XDG_SESSION_TYPE") == "wayland"


def overlay_dependency_available() -> bool:
    """Whether PySide6 (the optional ``overlay`` extra) is importable.

    The overlay is on by default, but PySide6 stays an optional dependency so the
    base install never fails on older distros without a compatible Qt6 wheel. When
    it's missing we skip the launch quietly rather than spawn a process that dies
    on the import — see :meth:`Daemon._maybe_launch_overlay`.
    """
    import importlib.util

    return importlib.util.find_spec("PySide6") is not None


@dataclass
class _DaemonState:
    state: TrayState = TrayState.LOADING
    last_error: str | None = None
    started_at: float = 0.0
    ready: bool = False
    # Live mic level (mean(|samples|)) of the most recent audio chunk while
    # recording; 0.0 otherwise. Surfaced over `status` to drive the overlay.
    audio_level: float = 0.0
    # Audio-input health (surfaced over `status`, driven by the device monitor +
    # silent-streak detector): the device capture last opened, the last device that
    # produced usable audio ("last-good", the auto-heal target), the current run of
    # consecutive silent-discards, and when the default input last changed.
    input_device: str | None = None
    last_good_device: str | None = None
    silent_streak: int = 0
    device_changed_at: float | None = None
    # "No text target" guard: whether the focused element accepts text for the current
    # burst — True (editable field), False (no target → warn/clipboard), None (unknown).
    target_ok: bool | None = None
    # Why `target_ok` is False when the window itself refuses our input rather than
    # lacking a text field (Windows: "elevated", UIPI). None otherwise.
    target_block: str | None = None
    # Per-app profiles (ADR-v2-100): the focused application, resolved alongside
    # `target_ok` by the same detector, so a profile can key off it. "" when unknown.
    app_class: str = ""
    # Field-Aware Dictation (ADR-v2-047): the AT-SPI role of the focused *widget*,
    # resolved by the same detector as `app_class`. Distinct from it because the
    # application says nothing about whether the caret sits in a password box.
    # "" when nothing can report one, which keeps the capability inert rather than
    # guessing.
    field_role: str = ""


# Tone names with house phrasing. Anything else in `[profiles.app]` is appended
# verbatim as "Use a <tone> tone." — see `Daemon._clean_dictation`.
# How many undelivered toasts to hold for the tray. Small on purpose: these are
# transient status messages, and a tray that has been quit must not make the
# daemon accumulate them for the rest of the session.
_MAX_PENDING_NOTIFICATIONS = 10

# The tray's [Re-calibrate] measures the room, then the voice. The lead gives the toast
# that asks for each a moment to be read before the recording it describes starts.
_RECAL_ROOM_S = 2.0
_RECAL_SPEECH_S = 4.0
_RECAL_LEAD_S = 1.5

# How long a newly started daemon waits for an older one it asked to stop to give up the
# lock. An idle daemon tears down in ~0.5 s (measured: the IPC accept loop's 0.5 s poll
# dominates). But `_shutdown` now releases the lock LAST, so the wait covers every step's
# bounded join: a dictation in flight up to 8 s, voice-health 2 s, streaming decoder up to 4 s, device monitor 1 s,
# perception 2 s (+2 s lease), each hands-free mic stream 2 s, remote tunnel 5 s, IPC 2 s,
# and -- if a meeting is being recorded -- the live-transcript drain, up to 30 s. A wait
# shorter than that sum makes the successor give up and exit while the old daemon also
# exits, leaving no daemon at all, so this errs long: it costs nothing when the old
# daemon is quick, because the loop returns the moment the lock is free.
_TAKEOVER_WAIT_S = 45.0

# How long teardown waits for a dictation another thread is still transcribing or typing.
# Inside the 10 s that `yazses restart` and the Windows `stop` give a daemon to exit
# before they force it, and far inside systemd's stop timeout (the unit sets no
# TimeoutStopSec, so it is the manager's default, normally 90 s).
_INFLIGHT_WAIT_S = 8.0

# How long a starting daemon keeps asking an unreachable lock holder for its status. The
# holder takes the lock a moment before it opens its socket, so a first miss is not yet
# an answer; one that is still silent after this is reported and left alone.
_INCUMBENT_ANSWER_WAIT_S = 3.0

_TONE_INSTRUCTIONS: dict[str, str] = {
    "casual": "Use a casual, conversational tone.",
    "formal": "Use a formal, professional tone.",
}



#: A user-written cleanup prompt that asks for output made of lines: "format as a
#: bulleted markdown list", "one item per line". Never applied to the built-in prompt,
#: whose "paragraph breaks" wording is not the user asking for Return to be pressed.
#: Match through `_prompt_wants_lines`, which drops negated requests first.
_PROMPT_WANTS_LINES = re.compile(
    r"\b(?:list|lists|checklist|bullet|bullets|bulleted|steps|lines|per\s+line|"
    r"new\s+line|line\s+breaks?|paragraphs|poem|haiku|limerick)\b",
    re.I,
)

#: "no line breaks", "do not add new lines", "never use bullets or lists": the same
#: words, refused. Only the listed filler words may sit between the negation and the
#: keyword, so "do not change words, format as a list" still asks for a list.
_PROMPT_REFUSES_LINES = re.compile(
    r"\b(?:no|not|never|without|avoid|don['\u2019]?t)\s+"
    r"(?:(?:add|adding|use|using|insert|inserting|include|including|create|make|produce|"
    r"output|put|introduce|format|break|split|it|them|this|the|text|into|as|in|a|an|any|"
    r"new|extra|additional|more|markdown|bulleted|numbered|one|each|item|items)\s+){0,5}?"
    + _PROMPT_WANTS_LINES.pattern
    + r"(?:\s+points?)?"
    # "... lists, steps or line breaks": commas only continue a series that ends in
    # or/nor/and, so "no paragraphs, bulleted list" still asks for the list.
    + r"(?:(?:\s*,\s*(?:(?:any|new)\s+)?"
    + _PROMPT_WANTS_LINES.pattern
    + r")*\s*,?\s*\b(?:or|nor|and)\s+(?:(?:any|new)\s+)?"
    + _PROMPT_WANTS_LINES.pattern
    + r")?",
    re.I,
)


def _prompt_wants_lines(prompt: str) -> bool:
    """True if a user-written cleanup prompt asks for output made of lines. Pure."""
    return _PROMPT_WANTS_LINES.search(_PROMPT_REFUSES_LINES.sub(" ", prompt)) is not None


def _in_flight(method: Callable[..., None]) -> Callable[..., None]:
    """Mark a `Daemon` method as dictation work that shutdown waits for."""

    @functools.wraps(method)
    def wrapper(self: Daemon, *args: Any, **kwargs: Any) -> None:
        with self._bursts_in_flight().track():
            method(self, *args, **kwargs)

    return wrapper


def _redact_for_typing(text: str, cfg: RedactionConfig) -> str:
    """Redaction Ink (ADR-v2-046) for dictated text on its way to the keyboard.

    Protective, not formatting: verbatim mode bypasses formatting and must still call
    this, as must every other path that types dictated words. A no-op while
    ``[redaction]`` is off, and in any mode but ``mask``.
    """
    if not cfg.enabled:
        return text
    from yazses.redaction.scrub import redact

    return redact(text, mode=cfg.mode).text


def _warn_unreadable_corpus(exc: BaseException) -> None:
    """Say so when the corpus cannot be decrypted; mining it would look merely empty."""
    from yazses.learning.store import UnreadableCorpusError, damage_advice

    if isinstance(exc, UnreadableCorpusError):
        log.warning("%s", damage_advice(exc))


def _gate_status(gate):
    """The global hands-free gate's snapshot, or None when there is no gate or it cannot answer."""
    if gate is None:
        return None
    try:
        return gate.status()
    except Exception:  # pragma: no cover - defensive
        log.debug("hands-free safety status failed", exc_info=True)
        return None


def _head_facts(runtime) -> dict[str, Any]:
    """The Head-Pointer's state and its pointer, for the hands-free status payload.

    Names, flags and a sample age only -- ``HeadPointerRuntime.command("status")`` is the
    same value-free dict ``yazses headpointer status`` prints. ``{}`` when the runtime
    cannot answer, which the renderers read as "not determined", never as healthy. Bounded
    free text: the controller's reason and the pointer backend's own consent detail are
    sentences about the desktop, and the report bundle redacts every string in this block.
    """
    if runtime is None or not getattr(runtime, "active", False):
        reason = str(getattr(runtime, "reason", "") or "")[:200]
        return {
            "head_built": False,
            "head_state": "not_running",
            "head_state_reason": reason,
            "pointer_available": False,
            "pointer_reason": reason or "the Head-Pointer was not built at start-up",
        }
    try:
        status = runtime.command("status")
    except Exception:  # pragma: no cover - defensive
        log.debug("head-pointer status for the hands-free payload failed", exc_info=True)
        return {}
    if not isinstance(status, dict) or not status.get("ok"):
        return {}
    out: dict[str, Any] = {
        "head_built": True,
        "head_state": str(status.get("state") or ""),
        "head_state_reason": str(status.get("reason") or "")[:200],
    }
    age = status.get("sample_age_s")
    if isinstance(age, (int, float)) and not isinstance(age, bool):
        out["head_age_ms"] = float(age) * 1000.0
    backend = str(status.get("backend") or "")
    if backend:
        out["pointer_backend"] = backend
        out["pointer_available"] = True
        out["pointer_consent"] = str(status.get("consent") or "")
        out["pointer_consent_reason"] = str(status.get("consent_reason") or "")[:200]
    return out


def _switch_action_lines(daemon) -> tuple[str, ...]:
    """One line per bound face-switch action saying what it last did; ``()`` if none exists.

    A free function over ``getattr`` so the status payload keeps working against the partial
    daemon stand-ins the IPC tests use, and against a daemon that never built a face switch.
    """
    outcomes = getattr(daemon, "_switch_outcomes", None)
    if outcomes is None:
        return ()
    return outcomes.lines(getattr(daemon, "_switch_bound", frozenset()))


#: How often the start-up thread looks for a stop while the model loads, and how long it
#: then still gives the load before leaving it behind.
_LOAD_POLL_S = 0.1
_LOAD_STOP_GRACE_S = 1.0


class _LoadAbandoned(Exception):
    """A stop arrived while the speech model was still loading."""


class _FieldGuardedInjector:
    """Fails every keystroke while *refused()*, so recovery falls back to the clipboard."""

    def __init__(self, injector, refused: Callable[[], bool]) -> None:
        self._injector = injector
        self._refused = refused

    def _check(self):
        if self._refused():
            raise RuntimeError("the focused field does not take dictation")
        return self._injector

    def inject(self, text: str):
        return self._check().inject(text)

    def inject_backspaces(self, count: int):
        return self._check().inject_backspaces(count)

    def inject_key_sequence(self, keys: list[str]):
        return self._check().inject_key_sequence(keys)


class Daemon:
    """The dictation daemon. Holds a hotkey listener and an IPC server."""

    #: Tier 2 SLM intent router, or None (the default, and what almost every
    #: install runs). Declared on the class, not only in `__init__`, because
    #: `_on_hold_end` reads it on the dictation path and a good deal of the suite
    #: exercises that path against a deliberately partial daemon — nine tests went
    #: red on `'Daemon' object has no attribute '_slm_router'` the moment this was
    #: an instance-only attribute. A missing router must degrade to Tier 1, and an
    #: AttributeError raised mid-burst does the opposite: it loses the words.
    _slm_router = None
    #: Editor command profiles (`commands/profiles.py`), or None -- the default, and
    #: what `[commands] editor_profiles = false` keeps it. Class-level for the same
    #: partial-daemon reason as `_slm_router`: every command dispatch reads it.
    _command_profiles: ProfileRegistry | None = None
    #: Returns the focused application's identifier (an X11 class / AT-SPI name, a macOS
    #: bundle id, a Windows image name) for the profile lookup, or None when nothing can. Injected, so a test hands in a lambda instead of a desktop.
    _focused_app_class: Callable[[], str] | None = None
    #: Returns the focused window's working directory for `[context] use_git`, or None.
    #: Built lazily from `Platform.focused_cwd_factory` on the first decode that needs
    #: it; injected in tests. Holds a callable only -- never a path or a branch.
    _focused_cwd_source: Callable[[], Path | None] | None = None
    _focused_cwd_built: bool = False
    #: True once `_announce_model_download` has told the user a first-run download is
    #: under way. The one signal `_announce_ready_after_download` fires on. Class-level
    #: so a daemon whose announcement is stubbed (most of the suite) stays silent.
    _model_download_announced = False
    #: A detector built only for the profile lookup (when `[injection] target_guard`
    #: is "off" and the guard built none), so `_shutdown` can stop its AT-SPI thread.
    _profile_detector: TargetDetector | None = None
    #: Reads the focused field's role for `[fieldaware]` while the text-target guard is
    #: off. Apart from `_target_detector`, whose presence is what switches the guard on.
    _role_detector: TargetDetector | None = None
    #: Vocal Morse types a letter at a time: one refusal notice, not one per letter.
    _morse_refused: bool = False
    #: Set once the "could not read the focused app" reason has been logged.
    _command_profile_blind_logged: bool = False
    #: Same reason: `_shutdown` and the IPC handler read these on paths that a partial
    #: daemon (a test, a startup that failed early) never assigned them on.
    _headpointer = None
    _handsfree_safety = None
    _vocaljoystick = None
    #: Mouth-Sound Switch Access (ADR-v2-097): the runtime, or None -- the default.
    _mouthswitch = None
    #: Vocal Morse (ADR-v2-105): the level-stream runner, or None -- the default.
    _morsevox = None
    #: Biosignal switches (ADR-v2-152): the activation source around the runner, or None
    #: -- the default. `_biosignal_mode` is the dictation mode a held squeeze started
    #: ("" when relaxed); `_biosignal_lock` guards it (the runner calls from its own thread).
    _biosignal = None
    _biosignal_mode: str = ""
    _biosignal_lock = None
    #: The runner itself (its public API: `note_cancelled`, `governor_release`, `status`),
    #: or None. `_biosignal_latched` is True from the moment a held squeeze was cut short by
    #: a global pause until the squeeze is let go, so resuming does not restart a turn the
    #: user never re-made. `_biosignal_gate_armed` records that the safety gate has heard
    #: from the source (it registers itself on its first sample, as the face switch does).
    _biosignal_runner = None
    _biosignal_latched: bool = False
    #: A start is running on the runner's thread; an end that arrives now waits for it.
    #: Both guarded by `_biosignal_lock`.
    _biosignal_starting: bool = False
    _biosignal_end_deferred: bool = False
    #: Ending a squeeze's turn on a pause raised: its release tries once more.
    _biosignal_end_failed: bool = False
    #: Numbers each squeeze's turn; `_biosignal_ending` is the turn a pause is ending now,
    #: `_biosignal_late` that the squeeze was let go meanwhile, `_biosignal_retrying` that
    #: the end is being retried for it (no new turn may open under it).
    _biosignal_turn: int = 0
    _biosignal_ending: int | None = None
    _biosignal_late: bool = False
    _biosignal_retrying: bool = False
    _biosignal_gate_armed: bool = False
    #: True while the runner's exposure accounting is paused because the hands-free gate said
    #: no. Flipped only on a transition (see `_biosignal_set_accounting`), so the watcher's
    #: 10 Hz poll does not hammer the runner. Guarded by `_biosignal_lock`.
    _biosignal_accounting_paused: bool = False
    #: How many daemon callbacks are running on the runner's own thread right now.
    #: See `_biosignal_runner_busy`. Guarded by `_biosignal_lock`.
    _biosignal_callbacks: int = 0
    # The face switch's select/confirm/cancel outcome log and the actions bound to it
    # (facegesture/actions.py). None / empty until a face switch is built.
    _switch_outcomes = None
    _switch_bound: frozenset[str] = frozenset()
    _switch_select_limiter = None
    _gesture = None
    #: Voice Mouse Grid (ADR-v2-030): the grid runtime, or None -- the default.
    _mousegrid = None
    #: Hands-free auto-stop (ADR-v2-029): the tap-to-latch turn, or None -- the default.
    #: Class-level for the same partial-daemon reason as the attributes above; while it is
    #: None the two hold handlers behave exactly as they always have.
    _autostop: AutoStopTurn | None = None
    #: Toggle dictation (`[hotkey] mode = "toggle"`, #869): the press-to-start,
    #: press-to-stop latch on the dictation key, or None -- the default, hold-to-talk.
    _toggle: ToggleTurn | None = None
    #: Bumped on every toggle start, so a cap watcher left from an earlier turn exits.
    _toggle_gen: int = 0
    #: A command-key press refused because a toggle recording is latched open; its
    #: release must then be refused too, or it would end the dictation as a command.
    _command_press_ignored: bool = False
    #: True from a hold-start whose microphone failed to open until the next hold-start.
    #: Read by `_autostop_defer_end`: a tap on a burst that never began must not latch.
    _hold_start_failed: bool = False
    #: Numbers each burst; the open burst's number is `_cap_seq` (#1020).
    _hold_seq: int = 0
    #: `_hold_seq` when the `ask_human` question in progress began.
    _ask_human_hold_seq: int | None = None
    #: The number of the burst a `max_record_seconds` cap may still end, or None when no
    #: burst is open for it: set by `_on_hold_start`, cleared when a release or the cap
    #: takes the burst, so a cap and a release can never both end it (#1020).
    _cap_seq: int | None = None
    #: Numbers each reset of the focused-target fields, so a probe that answers after
    #: a newer burst began is dropped. Guarded by `_lock`.
    _probe_seq: int = 0
    #: Meeting post-passes still running; `_meeting_finalizing` is true while any is.
    _meetings_in_post_pass: int = 0
    #: The open burst was started by a face switch or biosignal hold (no keyboard key is
    #: down), so the cap may type its text at once (#1020).
    _hold_keyless: bool = False
    #: A face-switch or biosignal hold that the cap already ended and transcribed; its own
    #: release is then a no-op. Cleared by that release or the next hold-start (#1020).
    _hold_capped: bool = False
    #: A keyboard hold that the cap ended: the microphone is closed and the clip is kept in
    #: the recorder for the key-up to transcribe and type, so no text lands while the key is
    #: still held. Cleared by that key-up, or by the next press, which drops the clip (#1020).
    _capped_clip: bool = False
    #: `_command_mode` of the burst held in `_capped_clip`, for its key-up.
    _capped_command_mode: bool = False
    #: `time.monotonic()` when the cap kept that clip.
    _capped_at: float = 0.0
    #: The thread running `_end_capped_hold`, joined before the next burst starts.
    _cap_thread: threading.Thread | None = None
    #: `ask_human` and Punch-In borrow the hold-to-talk recorder. The token names the
    #: borrowing take in progress; a hold that starts clears it and owns the microphone.
    _side_take: object | None = None
    _side_lock = threading.Lock()
    #: A release has taken the hold but `recorder.stop()` has not handed its clip over
    #: yet, and the state no longer reads RECORDING. Guarded by `_lock`.
    _hold_closing: bool = False
    #: Per thread: set (by `_keyless_hold`) while a face switch or biosignal hold calls the
    #: hold handlers, so they know no keyboard key is down. A thread-local rather than an
    #: argument, so the handlers keep the one signature every activation source calls.
    _keyless_local = threading.local()
    #: Which activation source owns the open hold (handsfree/holdowner.py); see `_hold_owner`.
    _hold_owner_state: "HoldOwner | None" = None
    #: The `[emg]` devices' shared hold (handsfree/switchhold.py), or None: none configured.
    _emg_hold: "SwitchHold | None" = None
    #: `handsfree pause` with the global stop off: `[emg]` squeezes are refused.
    #: With the gate on, its own `user_paused` is the answer and this is not read.
    _handsfree_switches_paused: bool = False
    #: Gesture Chords were paused by that same gate-off `handsfree pause`, so its resume
    #: lifts it. A `gesture pause` of the user's own is never lifted by it.
    _handsfree_paused_gesture: bool = False
    #: Hesitation-hold (ADR-v2-101): the filled-pause judge of a latched turn, or None.
    _hesitation: HesitationMonitor | None = None
    #: `[stt] idle_unload_s` (ADR-029): the engine wrapper that may release the model, or
    #: None -- the default, and the only value a partial daemon in a test ever sees. Set
    #: by `_with_idle_unload`; the residency helpers read this, never `self._engine`, so a
    #: test double standing in for the engine can never be mistaken for one.
    _idle_unload_engine: "IdleUnloadEngine | None" = None

    def __init__(
        self,
        config: Config | None = None,
        platform: Platform | None = None,
    ) -> None:
        self._config = config or load_config()
        self._platform = platform or get_platform()
        self._command_language = resolve_command_language(
            self._config.commands.language,
            self._config.stt.language,
        )
        self._state = _DaemonState()
        self._lock = threading.RLock()
        # One interruption budget for the daemon's lifetime, built here and not on the
        # first `ask_human` request: two simultaneous first requests could each build
        # one, and each would then enjoy a full hour (audit AGT-01). The limit is
        # applied per request, so a changed `[mcp] ask_human_per_hour` still lands.
        self._ask_human_budget = InterruptBudget(max_per_hour=self._config.mcp.ask_human_per_hour)
        # Held by the one `ask_human` exchange or Punch-In re-speak using the speaker and
        # the microphone. Never waited for: the second caller is told to try again.
        self._side_mic_turn = threading.Lock()
        self._hotkey: HotkeyBackend | None = None
        # Optional dedicated command key (force-command mode). Runs its own
        # listener in a background thread; _command_mode is set while held.
        self._command_hotkey: HotkeyBackend | None = None
        self._command_thread: threading.Thread | None = None
        self._command_mode: bool = False
        # Toasts awaiting collection by the tray, where the OS has no libnotify.
        self._pending_notifications: list[dict[str, str]] = []
        # Non-keyboard activation sources (EMG squeeze — [emg] device_port).
        # Each is a HotkeyBackend duck-type driving the same hold callbacks.
        self._extra_activations: list[HotkeyBackend] = []
        # The runtime camera on/off switch (perception/switch.py, #922/#924). Always built,
        # always starts ON, never persisted; camera features register their owners below.
        # Built on first use, never at start: the perception package pulls in the gaze
        # package, which a daemon with no camera feature must not import (budget tests).
        self._camera_switch_obj: CameraSwitch | None = None
        # The covered-camera watch (#923): None unless `[camera] cover_detection` and a
        # camera feature was built. `_register_camera_consumers` starts it.
        self._cover_watch: CoverWatch | None = None
        # How `yazses camera list|use` finds cameras (perception/devices.py). Injected so a
        # test never touches /sys; the real one reads sysfs on Linux and probes elsewhere.
        self._camera_enumerator_fn: Callable[[], Any] | None = None
        # The listing that opens no camera (sysfs; None where there is none). Injected
        # like the enumerator above.
        self._camera_listing_fn: Callable[[], Any] | None = None
        # `[camera] device` looked up at start (perception/saved.py); None = none saved.
        self._saved_camera: SavedCamera | None = None
        # Whether the live camera is the one gaze was calibrated on (gaze/camera_binding.py),
        # and why look-to-pane never started when a saved camera was the reason.
        self._gaze_camera: CameraBinding | None = None
        self._gaze_camera_start_note = ""
        # The camera the user wants, as (hashed identity, is the saved one): the last
        # `camera use`, or ("", True) for `[camera] device`, looked up again each time.
        # Followed to its new index on every reopen (#924); None = the index decides.
        self._wanted_camera: tuple[str, bool] | None = None
        self._camera_missing_note = ""
        # Verbatim/autoformat mode (ADR-v2-078): a persistent gate toggled by the
        # spoken commands "dictate verbatim" / "resume formatting". Lazily created on
        # first use when [verbatim] enabled; holds mode across bursts. None = feature off.
        self._verbatim_gate: VerbatimGate | None = None
        # Features that are switched on but cannot actually run: warned once each, so a
        # user never sits through a whole session wondering why nothing changed.
        self._warned_inert: set[str] = set()
        self._injector: InjectorBackend | None = None
        self._engine: SttEngine | None = None
        # The engine's own description, taken while its model is loaded, keyed by the
        # engine object: `[stt] idle_unload_s` releases the model and the live lookup then
        # says nothing, which would hide a fallback again (#644).
        self._engine_info: tuple[int, dict[str, str]] | None = None
        # Adaptive Latency Governor (ADR-v2-073). None unless `[latency] enabled`
        # and this platform reports a load average; see `_decode_engine`.
        self._governor: "EnginePool | None" = None
        self._recorder: AudioRecorder | None = None
        self._ipc_server: IpcServer | None = None
        self._padding_buffer: PreSpeechRingBuffer | None = None
        self._remote_forwarder: RemoteForwarder | None = None
        self._remote_injector: RemoteInjectorProxy | None = None
        # Bumped by every remote_start and remote_stop, so a connect still waiting on SSH
        # cannot bring a session up after the user has stopped or replaced it.
        self._remote_generation = 0
        self._stream_engine: StreamingEngine | None = None
        self._stream_injector: StreamingInjector | None = None
        # Glance-Type look-to-pane targeter (None unless [gaze] enabled + routing
        # + calibration + an X11 desktop backend all present — otherwise dormant).
        self._gaze_targeter: GazeTargeter | None = None
        # The one shared camera owner (ADR-v2-145). Declared here rather than only in
        # `_build_pipeline`, which runs under `run()`: `shutdown` closes it, and an
        # attribute that exists only after a successful startup would make that
        # release silently skip on any path that never got there.
        self._perception: SharedPerceptionSource | None = None
        # Whether Glance-Type gaze holds a lease on that source (#396) rather than
        # owning a camera of its own. Only `_build_gaze_targeter` sets it; `status`
        # reads it so a payload never claims shared state for a consumer that is not.
        self._gaze_on_shared_source = False
        # The same fact for the face switch: True only when `_build_face_gesture_source`
        # handed the backend a lease instead of letting it open a camera of its own.
        self._face_on_shared_source = False
        # What `_build_gaze_refinement` needs to know about the calibration that was
        # loaded: (verified against this desktop, its source, a live context check).
        self._gaze_calibration_facts: tuple[bool, str, Callable[[], bool] | None] = (
            False, "explicit", None
        )
        # The capture's layout watch (#397): a throttled fingerprint of the live display
        # context, or None when the layout cannot be read. Set beside the facts above.
        self._gaze_context_fingerprint: Callable[[], str | None] | None = None
        # Implicit gaze calibration (#398): None unless [gaze_refine] is on and every
        # precondition held. `shutdown` stops it before the camera is released.
        self._gaze_refinement: RefinementRuntime | None = None
        # Why it is None while [gaze_refine] is on, for `status` (#607): the same sentence
        # the start-up warning logs, so `doctor` and `gaze status` can name a refused hook.
        self._gaze_refinement_reason = ""
        # Ghost Ahead endpoint anticipator (None when [endpoint] disabled — dormant).
        self._endpoint: EndpointAnticipator | None = (
            EndpointAnticipator(
                min_silence_s=self._config.endpoint.min_silence_s,
                stable_updates=self._config.endpoint.stable_updates,
                debounce_s=self._config.endpoint.debounce_ms / 1000.0,
            )
            if self._config.endpoint.enabled
            else None
        )
        self._poll_stop: threading.Event | None = None
        self._poll_thread: threading.Thread | None = None
        # monotonic timestamp of the last dictation injection; drives
        # continuation spacing between successive hold-to-talk bursts.
        self._last_dictation_monotonic: float | None = None
        # Last character that injection typed, so continuation spacing can judge a
        # seam from both sides: two Han clauses take no space between them (#501).
        self._last_dictation_tail: str = ""
        self._streaming_active: bool = False
        self._corpus: CorpusWriter | None = None
        # Personal Adapter P1 (ADR-v2-009): corpus-mined biasing terms, computed
        # once and cached (None = not yet computed). Off unless [personalize].
        self._personal_bias: list[str] | None = None
        # Self-Learning Correction Dictionary (ADR-v2-079); see `_correction_table`.
        self._correction_table_cache: dict[str, str] | None = None
        # `corpus forget`/`destroy` run in another process; see `_drop_forgotten_caches`.
        self._corpus_generation: str | None = None
        # Echo own-audio replay (ADR-v2-119): the most recent burst's decoded audio,
        # its sample rate and its word timings. None until a burst is captured with
        # `[echo] enabled`; see `_on_hold_end` and `_echo_play`.
        self._replay: "tuple[np.ndarray, int, list[Word]] | None" = None
        # Confidence Ink (ADR-v2-001): low-confidence word count from the last
        # burst, surfaced in `yazses status` (metadata only, never the words).
        self._last_low_confidence_words: int = 0
        # Confidence-Gated Re-Ask (ADR-v2-077): built on first use, only when [reask] is on.
        self._reask: ReaskGate | None = None
        # Predictive Completion (ADR-v2-016): built after the first dictation typed with
        # [predict] on, and only when its model can load (`_predict_runtime`). A missing
        # model or llama-cpp-python sets `_predict_dormant` so the check runs once.
        self._predict: PredictRuntime | None = None
        self._predict_dormant = False
        # Recent decode times per model, for the p50/p95 in `yazses status`
        # (#296). Bounded and in-memory: a diagnostic must not depend on the
        # opt-in learning corpus, and it must not write anything to disk.
        self._latency = LatencyWindow()
        self._outcomes = OutcomeWindow()
        # Staged dictation (#294): when on, a burst lands here for review instead
        # of typing straight into the focused app. Off by default.
        self._staged = StagedBuffer()
        self._no_target_copied = False  # set by `_handle_no_target`
        # Send to (ADR-031): the last burst this daemon typed, kept only while
        # [sendto] is on, so "send to Claude" without staged mode has a text to hand
        # over. In memory, one burst, never logged. The opener is the injectable seam
        # (None = sendto.handoff.default_opener) so tests never launch a program.
        self._sendto_last_burst = ""
        self._sendto_opener: Callable[[str], bool] | None = None
        # Command Safety Gate (ADR-v2-065): holds one dangerous dictated command
        # pending a spoken confirm. Always constructed — it is a couple of fields and
        # stays inert unless [cmdsafety] enabled, which keeps `_on_hold_end` free of
        # a None check on the hot path.
        self._cmdsafety = ConfirmGate()
        # When the held thing came from COMMAND mode rather than dictation, the intent
        # is kept beside it so a confirm re-dispatches the command — pressing Return —
        # instead of typing the released text as words. Without this the gate could
        # still protect the command path, but confirming would leave the command sitting
        # unexecuted on the prompt, which is a different feature from the one the user
        # asked for.
        self._cmdsafety_intent: CommandIntent | None = None
        # The held text, when it was a dictated burst: a confirm then delivers it the
        # way dictation is delivered (staged buffer, suggestion markup).
        self._cmdsafety_dictated: str | None = None
        # When the mic guard last asked something, so a spoken answer can be
        # scoped to an open question rather than to the whole session.
        self._mic_prompt = MicPrompt()
        # Earcon feedback (ADR-v2-096): non-speech tones for state changes, so the
        # daemon is usable without seeing the tray. Never None and inert unless
        # [earcon] enabled, keeping the hot path free of a None check. The player is
        # imported only when it can make a sound; off, a no-op stands in.
        self._earcon: EarconPlayer | _SilentEarcon = _SilentEarcon()
        if self._config.earcon.enabled:
            from yazses.earcon.play import EarconPlayer as _EarconPlayer

            self._earcon = _EarconPlayer(True)
        # Spoken capabilities (ADR-v2-131): phonetic spelling, spoken code, spoken
        # maths, snippets, spoken regex and voice timers answer to a *phrase*, not
        # to a key of their own. Built once from config into a list the command
        # path walks; every one is off by default, so the usual value here is an
        # empty tuple and the hot path pays a single falsy check.
        self._spoken_handlers = list(build_spoken_handlers(self._config))
        # Constructed only when a timer is actually set — it owns a thread, and a
        # daemon whose user never says "set a timer" should not have one.
        self._timers: TimerService | None = None
        self._bookmarks: BookmarkService | None = None  # built on first "bookmark" phrase
        # Voice Pilot (ADR-v2-007) and Screen-Grounded Dictation (ADR-v2-051), the two
        # consumers of the platform's accessibility backend (#164). Built on first use --
        # the first pilot phrase, the first hold -- so a daemon with both off, the
        # default, never touches the accessibility bus.
        self._pilot: PilotService | None = None
        self._screen_terms: ScreenTermSampler | None = None
        self._screen_terms_probed = False
        self._edit_watcher: EditWatcher | None = None
        self._cleaner: LlmCleaner | None = None
        # Read-Back Loop TTS backend (None when [tts] disabled — dormant).
        self._tts: TtsBackend | None = None
        # Read-back is spoken on a worker thread and cancelled from the hotkey
        # thread, so "which utterance did this cancel mean?" cannot be left to the
        # scheduler. Every request claims a number; a barge-in bumps it under
        # `_lock`; the worker takes the claim in one critical section. See
        # `_speak_readback`. Initialised here rather than beside `build_tts` in
        # `_build_pipeline`, which only runs under `run()`.
        self._readback_seq = 0
        # Utterances whose worker is inside `speak`. The tray state does not say
        # this: a burst still being typed replaces READBACK while speech plays on.
        self._readback_live = 0
        # v2 cognitive layer: speaker embedder + enrolled voiceprint (Cocktail Filter).
        # None when [voiceprint]/[cocktail] dormant or unavailable.
        self._embedder: SpeakerEmbedder | None = None
        # The enrolled speaker's d-vector itself, not the Embedding wrapper —
        # `_load_voiceprint_vector` unwraps it (`emb.vector`).
        self._voiceprint: np.ndarray | None = None
        # Single-instance lock; prevents a second daemon (detached `yazses start`
        # vs the systemd unit) from grabbing the hotkey and double-injecting.
        self._instance_lock: SingleInstanceLock | None = None
        self._overlay_proc: subprocess.Popen | None = None
        self._tray_proc: subprocess.Popen | None = None
        self._tray_supervisor: threading.Thread | None = None
        # Set on shutdown so background supervisors stop waiting and exit promptly.
        self._stop_event = threading.Event()
        # Say-Macro table (None when [macros] disabled — feature dormant).
        self._macro_table = build_macro_table(
            self._config, self._platform.paths.config_file.parent
        )
        # Style-Consistency Enforcer rules (None when [styleguard] disabled).
        self._style_rules: list[StyleRule] | None = None
        if self._config.styleguard.enabled:
            from yazses.styleguard.loader import build_style_rules

            self._style_rules = build_style_rules(
                self._config, self._platform.paths.config_file.parent
            )
        # Mid-Thought Undo: ledger of injected dictation bursts for "scratch that".
        self._ledger = DictationLedger()
        # Voice Undo/Redo Timeline (ADR-v2-089) — None when [timeline] is off.
        self._timeline: InjectionTimeline | None = None
        if self._config.timeline.enabled:
            from yazses.timeline.history import InjectionTimeline as _InjectionTimeline

            self._timeline = _InjectionTimeline()
        # Interruptible Proofreading (ADR-v2-108) — None when [proofback] is off. A hold
        # during the read-back of a dictated burst arms "replace from the word being
        # read"; the next dictated burst is typed in that span's place. See
        # `_proofback_barge_in` and `_proofback_prepare`.
        self._proofback: ProofbackController | None = None
        if self._config.proofback.enabled:
            from yazses.proofback.bargein import ProofbackController as _ProofbackController

            # Kokoro stamps each chunk with time.monotonic(); the barge-in must read
            # the same clock or the word lookup compares two unrelated timelines.
            self._proofback = _ProofbackController(clock=time.monotonic)
        # Meeting Mode (ADR-v2-127): active controller + its dedicated mic recorder,
        # None when no meeting is running. `_meeting_finalizing` guards the post-pass.
        self._meeting_controller: MeetingController | None = None
        self._meeting_recorder: AudioRecorder | None = None
        self._meeting_finalizing = False
        # Held from the start of a meeting until its post-pass ends, so no `yazses
        # meeting` command writes the folder meanwhile.
        self._meeting_lock: MeetingLock | None = None
        # slug -> monotonic time it was last reported to the user, so a fault that
        # recurs on every burst is explained once rather than every time. See
        # `system/diagnosis.py::should_notify` for why the ceiling matters more than
        # the repeats do.
        self._diagnosed_at: dict[str, float] = {}
        # What the OS said about Input Monitoring when this daemon started (macOS only;
        # empty elsewhere). The hotkey tap reads that grant once, at creation, so a grant
        # that arrives later is invisible to it -- see `_stale_permissions` (#578).
        self._grants_at_start: dict[str, str | None] = {}
        self._stale_checked_at = 0.0
        self._stale_cached: list[str] = []
        # The permission answers `status` reports (macOS only, see `_permission_view`).
        self._permissions_checked_at = 0.0
        self._permissions_cached: dict[str, str] = {}
        # Audio-input resilience: count consecutive silent-discards and watch the OS
        # default input device so a mic that silently switches (e.g. a USB-C monitor
        # stealing capture) is auto-healed to the last-good device + notified, instead
        # of dropping speech in silence. Built in _build_pipeline; monitor may be None.
        self._silent_streak = SilentStreakTracker()
        # Learns the silence gate from outcomes, so a threshold that no longer fits this
        # mic stops being a silent "I speak and nothing happens".
        self._adaptive_vad = AdaptiveThreshold()
        # Acoustic Context Profiles (ADR-v2-039): built on the first burst, only when on.
        self._acoustic: AcousticGate | None = None
        # Vocal-Strain Guard (ADR-v2-034): built on the first decoded burst, only when on.
        self._voicehealth: Any = None
        self._device_monitor: DeviceMonitor | None = None
        # "No text target" guard: detects whether the focused element accepts text so a
        # burst with no field focused is warned (yellow tray) + saved to the clipboard
        # instead of typed into the wrong place. None until built ([injection] target_guard).
        self._target_detector: TargetDetector | None = None
        # The platform's "will the window in front take our input?" check, asked again
        # just before typing (see `_recheck_input_block`). None when the guard is off.
        self._input_block_probe: Callable[[], str | None] | None = None
        # The hold-end hotkey key-up while it runs alongside the decode; joined before
        # any keystroke (`_await_hotkey_release`). None when nothing is in flight.
        self._hotkey_release_thread: threading.Thread | None = None
        # True once we've auto-healed for the current silent streak, so a device that
        # is genuinely gone doesn't re-trigger the switch on every subsequent clip.
        self._healed_this_streak = False

    # ---- Public entrypoints -----------------------------------------------

    def _acquire_instance_lock(self) -> bool:
        """Take the single-instance lock; False (and log) if a daemon already runs."""
        from yazses.system.single_instance import SingleInstanceLock

        self._instance_lock = SingleInstanceLock(
            self._platform.paths.data_dir / "daemon.lock"
        )
        if not self._instance_lock.acquire():
            if self._replace_older_daemon(self._instance_lock):
                return True
            log.error(
                "Another YazSes daemon is already running — exiting. "
                "To restart it, run: yazses restart "
                "(on Linux with systemd: systemctl --user restart yazses)."
            )
            return False
        return True

    def _replace_older_daemon(self, lock: SingleInstanceLock) -> bool:
        """Ask a stale daemon to stop and take its place. False if not applicable.

        A daemon reads its code and, on macOS, the keyboard permission once, at its own
        start. After an upgrade, or after the user grants a permission and opens the app
        again, the old daemon kept running with the old answer while the new one exited
        as a duplicate (#562, #578). The incumbent is replaced only on its own report
        (`core/takeover.py::startup_replacement_reason`): it is strictly older, or it is
        idle (or in error) and says grants arrived after it started. A current, healthy
        daemon, one that will not say, and one that does not answer are all left alone
        and the caller reports the duplicate as before.
        """
        from yazses.core.takeover import startup_replacement_reason

        platform = self._platform
        try:
            client = platform.ipc_client_factory(platform.paths.ipc_socket)
            status = self._incumbent_status(client)
            if status is None:
                return False
            mine = _running_version()
            reason = startup_replacement_reason(status, mine)
            if reason is None:
                return False
            if reason == "older":
                log.warning(
                    "YazSes %s is still running from before the upgrade; asking it to "
                    "stop so %s can take over.", status.get("version"), mine,
                )
            else:
                log.warning(
                    "The running daemon started before a permission was granted (%s); "
                    "asking it to stop so this one, which can see the grant, takes over.",
                    ", ".join(str(g) for g in status.get("stale_permissions") or []),
                )
            client.call("shutdown")
        except Exception:
            log.debug("Could not ask the running daemon to stop", exc_info=True)
            return False
        deadline = time.monotonic() + _TAKEOVER_WAIT_S
        while time.monotonic() < deadline:
            if lock.acquire():
                log.info("The previous daemon stopped; this one has taken over.")
                return True
            time.sleep(0.25)
        log.error(
            "The previous daemon was asked to stop and still holds the lock after %.0f s. "
            "Run: yazses restart", _TAKEOVER_WAIT_S,
        )
        return False

    def _incumbent_status(self, client: Any) -> dict[str, Any] | None:
        """The lock holder's ``status`` reply, or None when it gives none. Never raises.

        A holder that cannot be reached is retried for :data:`_INCUMBENT_ANSWER_WAIT_S`,
        because one that has only just taken the lock opens its socket a moment later.
        One that still does not answer is *named* (pid, and what to run) and left
        running: an unanswered socket is not proof the daemon is stuck, and stopping a
        healthy one on that guess would be worse than the duplicate it prevents (ADR-021).
        """
        from yazses.ipc.client import IpcUnreachableError

        deadline = time.monotonic() + _INCUMBENT_ANSWER_WAIT_S
        while True:
            try:
                # Not consuming: this reader displays nothing, and the holder's one-shot
                # toast queue is the only notification channel on Windows and macOS.
                reply = client.call("status", consume_notifications=False)
            except IpcUnreachableError:
                if time.monotonic() < deadline:
                    time.sleep(0.25)
                    continue
                pid = None
                try:
                    pid = self._platform.lifecycle.read_pid()
                except Exception:  # noqa: BLE001 - the report must not fail the start
                    pass
                log.error(
                    "A YazSes daemon%s holds the single-instance lock but has not answered "
                    "for %.0f s. It was left running. If dictation does not work, run: "
                    "yazses restart",
                    f" (pid {pid})" if pid is not None else "", _INCUMBENT_ANSWER_WAIT_S,
                )
                return None
            except Exception:
                log.debug("The running daemon's status call failed", exc_info=True)
                return None
            return reply if isinstance(reply, dict) else None

    def run(self) -> None:
        self._load_abandoned = False
        self._configure_logging()
        # Refuse to start a duplicate daemon (prevents double-typing).
        if not self._acquire_instance_lock():
            return
        self._install_signal_handlers()
        # Where a toast goes when this OS has no libnotify: onto the status reply
        # for the tray to show. No-op on Linux, which uses notify-send directly.
        from yazses.system.notify import set_fallback_sink

        set_fallback_sink(self._queue_notification)

        lifecycle = self._platform.lifecycle
        lifecycle.write_pid()
        with self._lock:
            # Not `time.monotonic()`: that clock stops while the machine is suspended,
            # so a laptop daemon reported an uptime short by however long the lid was
            # shut -- measured here at 5 h 29 m against a real 9 h 25 m. Uptime's job is
            # to reveal a daemon that predates an upgrade, which is exactly what that
            # under-report hides. `_handle_status` must read the same clock.
            self._state.started_at = monotonic_including_suspend()
            self._state.state = TrayState.LOADING
        try:
            # Start IPC FIRST so the tray and CLI see honest state immediately,
            # rather than getting "daemon not reachable" for the 5–10 seconds
            # the model takes to load on first run.
            self._start_ipc_server()
            try:
                self._build_pipeline()
            except ModelUnavailableError as exc:
                # The one startup failure the user can fix themselves, and the one
                # that used to kill the daemon with a raw traceback (#310). Hold the
                # process in ERROR state instead: IPC is already up, so the tray goes
                # red with the reason and `yazses status` can answer, rather than the
                # daemon vanishing and leaving "not running" as the only clue.
                self._await_shutdown_in_error(exc)
                return
            except _LoadAbandoned:
                log.info("Shutdown was requested while the speech model was loading.")
                return
            # A stop that arrived while the model was loading (SIGTERM, IPC `shutdown`,
            # `yazses stop`) found no hotkey to stop -- `shutdown()` only sets the event.
            # Without this check the daemon finished loading and then blocked in
            # `hotkey.run()` for good, after `yazses stop` had already said "stopped".
            if self._stop_event.is_set():
                log.info("Shutdown was requested during start-up; not starting the listener.")
                return
            with self._lock:
                self._state.ready = True
                self._state.state = TrayState.IDLE
            assert self._hotkey is not None
            log.info("YazSes ready. Hold %s to dictate.", self._resolved_hotkey())
            self._maybe_launch_overlay()
            self._maybe_launch_tray()
            # Run the optional command-key listener in the background; the
            # dictation listener owns the main thread (blocking) as before.
            if self._command_hotkey is not None:
                self._command_thread = threading.Thread(
                    target=self._command_hotkey.run,
                    daemon=True,
                    name="command-hotkey",
                )
                self._command_thread.start()
            # Non-keyboard activation sources (EMG squeeze, …): each runs its
            # own blocking loop like the command key does.
            for i, source in enumerate(self._extra_activations):
                threading.Thread(
                    target=source.run,
                    daemon=True,
                    name=f"activation-{i}",
                ).start()
            # Watch for the OS default input device changing under us.
            if self._device_monitor is not None:
                self._device_monitor.start()
                log.info("Watching for audio-input device changes.")
            self._start_update_watcher()
            self._load_shown_notices()
            self._announce_ready_after_download()
            self._announce_permissions()
            self._announce_dormant_features()
            self._warm_portal_session()
            self._start_portal_idle_reaper()
            self._start_stt_idle_unloader()
            self._start_latency_pool_evictor()
            self._start_headpointer()
            self._start_gesture()
            self._start_morsevox()
            # The start-up above is not instant (overlay, tray, every optional feature),
            # so a stop can land in it as well. `shutdown()` has stopped the hotkey by
            # now, and a hotkey that has been told to stop before it runs may not
            # remember it. The finally below tears everything down.
            if self._stop_event.is_set():
                log.info("Shutdown was requested during start-up; not starting the listener.")
                return
            try:
                self._hotkey.run()
            except HotkeyPermissionError as exc:
                self._await_shutdown_without_hotkey(exc)
        finally:
            self._shutdown()
            if self._load_abandoned:
                self._exit_abandoning_load()

    def _await_shutdown_in_error(self, exc: ModelUnavailableError) -> None:
        """Report a fixable startup failure and stay up until asked to stop.

        Exiting here would be worse than it looks: the tray dies with the daemon,
        so the user is left with a window that closed and no statement of why.
        Staying resident costs nothing (no model is loaded, no hotkey is hooked)
        and keeps every channel that can explain the problem alive — the tray
        icon, `yazses status`, and the log.
        """
        message = str(exc)
        log.error("%s", message)
        with self._lock:
            self._state.state = TrayState.ERROR
            self._state.last_error = message
            self._state.ready = False
        try:
            from yazses.system import notify as notify_mod

            # Asked of the exception rather than composed here: this text used to
            # say "missing and could not be downloaded" unconditionally, so the
            # toast contradicted the log line above it for any cause that was not
            # a missing model.
            title, body = exc.notification()
            notify_mod.notify(title, body)
        except Exception:  # noqa: BLE001 — a toast must not mask the real error
            log.debug("Could not send the model-unavailable notification", exc_info=True)
        self._stop_event.wait()

    def _await_shutdown_without_hotkey(self, exc: HotkeyPermissionError) -> None:
        """The OS refused the keyboard hook: say so and stay up until asked to stop.

        Exiting took the explanation with it (#562): macOS has no libnotify, so the
        permission notices wait on the `status` reply for the tray to show, and launchd
        does not restart a daemon that exited on an error. Staying also lets `status`
        report a grant given from now on, which the tray answers with a restart.
        """
        from yazses.system import permission_alerts as pa

        message = str(exc)
        log.error("%s", message)
        state = pa.probe_state(
            getattr(self._platform, "permissions", None), "check_keyboard_capture"
        )
        if state is not None:
            # Only here: a tap that was refused is the case where Accessibility granted
            # later needs a restart too.
            self._grants_at_start["keyboard_capture"] = state
        with self._lock:
            self._state.state = TrayState.ERROR
            self._state.last_error = message
        self._stop_event.wait()

    def _maybe_launch_overlay(self) -> None:
        """Spawn the sonar overlay as a detached process when configured."""
        if not should_launch_overlay(self._config, os.environ):
            if self._config.overlay.enabled and overlay_steals_focus(os.environ):
                log.info(
                    "Overlay skipped: on Wayland it takes keyboard focus and your "
                    "dictation would be typed into it. Set QT_QPA_PLATFORM=xcb to force it."
                )
            return
        if not overlay_dependency_available():
            log.info(
                "Overlay is enabled but PySide6 is not installed; skipping. "
                "Install it with: yazses features enable overlay"
            )
            return
        try:
            self._overlay_proc = subprocess.Popen(
                command_for(Mode.OVERLAY),
                start_new_session=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            log.info("Launched voice-activity overlay (pid %d).", self._overlay_proc.pid)
        except Exception:
            log.exception("Failed to launch overlay; continuing without it")

    def _maybe_launch_tray(self) -> None:
        """Spawn the system-tray indicator as a detached process when configured."""
        from yazses.tray.launch import missing_tray_modules, should_launch_tray

        if not should_launch_tray(self._config, os.environ):
            return
        # The platform's own tray backend says what it needs. On Windows that is
        # pystray, not Qt, and the tray is also what restarts a crashed daemon there.
        missing = missing_tray_modules(self._platform)
        if missing:
            log.info(
                "Tray is enabled but %s %s not installed; skipping. "
                "Install it with: yazses features enable tray",
                " and ".join(missing), "is" if len(missing) == 1 else "are",
            )
            return
        try:
            self._tray_proc = subprocess.Popen(
                command_for(Mode.TRAY),
                start_new_session=True,
                stdout=subprocess.DEVNULL,
                stderr=self._open_tray_stderr(),
            )
            log.info("Launched system-tray indicator (pid %d).", self._tray_proc.pid)
        except Exception:
            log.exception("Failed to launch tray; continuing without it")
            return
        self._start_tray_supervisor()

    def _start_tray_supervisor(self) -> None:
        """Watch the tray for the rest of the session and bring it back if it dies.

        Without this the icon is launched once and never checked again, so a tray that
        crashes leaves dictation working with no indicator at all — and the indicator is
        the only thing that says whether YazSes is listening, in command mode, or has
        nowhere to type.
        """
        if self._tray_supervisor is not None:
            return
        self._tray_supervisor = threading.Thread(
            target=self._supervise_tray, name="tray-supervisor", daemon=True
        )
        self._tray_supervisor.start()

    def _tray_stderr_path(self):
        """Where a tray process's stderr is parked until someone asks why it died."""
        return self._platform.paths.data_dir / "tray-stderr.log"

    def _open_tray_stderr(self):
        """A write handle for the next tray's stderr, or DEVNULL if that is impossible.

        Truncated per launch: this answers "why did the tray that just died die?", and a
        growing file would answer it with the previous six failures as well. Falls back
        to DEVNULL rather than raising -- a tray that cannot be launched at all is a
        worse outcome than a tray whose error is unreadable, which is the status quo.
        """
        try:
            from yazses.system.private_files import ensure_private_file

            path = self._tray_stderr_path()
            path.parent.mkdir(parents=True, exist_ok=True)
            ensure_private_file(path)  # owner-only before anything is written to it
            return path.open("w", encoding="utf-8", errors="replace")
        except Exception:  # noqa: BLE001 - diagnostics must never block the tray
            return subprocess.DEVNULL

    def _last_tray_error(self) -> str:
        """What the tray printed before it died, formatted for one log call."""
        from yazses.tray.supervisor import describe_exit

        try:
            text = self._tray_stderr_path().read_text(encoding="utf-8", errors="replace")
        except Exception:  # noqa: BLE001 - no file is the normal case
            return ""
        summary = describe_exit(text)
        if not summary:
            return ""
        indented = summary.replace("\n", "\n    ")
        return f"\n  the previous tray said:\n    {indented}"

    def _supervise_tray(self) -> None:
        from yazses.system.single_instance import holder_pid
        from yazses.tray.supervisor import DEFAULT_INTERVAL_S, decide, lock_state

        lock = self._platform.paths.data_dir / "tray.lock"
        relaunches = 0
        while not self._stop_event.wait(DEFAULT_INTERVAL_S):
            try:
                holder = holder_pid(lock)
                decision = decide(alive=holder is not None, relaunches_so_far=relaunches)
                if decision.give_up:
                    # Say why, not just that. The reason text tells the user to run
                    # `yazses tray` to see the error -- advice that only ever existed
                    # because the error was being discarded.
                    log.warning(
                        "Tray supervisor: %s%s", decision.reason, self._last_tray_error()
                    )
                    return
                if not decision.relaunch:
                    continue
                log.info(
                    "Tray supervisor: %s (tray.lock: %s)%s",
                    decision.reason,
                    lock_state(lock.exists(), holder),
                    self._last_tray_error(),
                )
                proc = subprocess.Popen(
                    command_for(Mode.TRAY),
                    start_new_session=True,
                    stdout=subprocess.DEVNULL,
                    stderr=self._open_tray_stderr(),
                )
                self._tray_proc = proc
                relaunches += 1
                log.info("Relaunched system-tray indicator (pid %d).", proc.pid)
            except Exception:  # noqa: BLE001 — supervision must outlive its own errors
                log.exception("Tray supervisor iteration failed")

    # ---- update watcher ---------------------------------------------------

    def _announce_model_download(self, cfg) -> None:
        """Say that the first run is fetching a model, before it blocks. Never raises.

        The speech model is several hundred megabytes and it is downloaded on the
        daemon's startup path. Until now the only record was a `log.info`, so a user
        who installed from App Center, a `.dmg` or an app-grid icon saw an
        application that had started and then did nothing, for minutes, with no
        progress, no estimate and no way to tell a slow download from a hung one.
        Failure was already handled -- `_await_shutdown_in_error` notifies -- so the
        gap was only ever the *successful* wait, which is the common case.

        Silent when the model is already on disk, which is every run but the first.
        """
        try:
            from yazses.system.hfcache import offline_requested

            # An offline install is not waiting on a download, and telling it one is
            # coming would be a false statement about the thing it cares most about.
            if offline_requested():
                return
            model = str(getattr(cfg.stt, "model", "") or "")
            if not model:
                return
            from yazses.stt.download import is_cached

            if is_cached(model):
                return
            from yazses.system import notify as notify_mod

            log.info("Speech model %r is not cached; downloading it now.", model)
            # Set before the toast, so a notifier that raises still gets the ready
            # notice tried: the download is under way either way.
            self._model_download_announced = True
            # No size here: one figure cannot fit every model (base.en is ~150 MB on
            # disk, the large models are gigabytes).
            notify_mod.notify(
                "YazSes is downloading its speech model",
                f"First run only: fetching {model}. Dictation starts working as "
                "soon as it finishes — you will be told when it is ready.",
            )
        except Exception:  # noqa: BLE001 — never let an announcement block the load
            log.debug("could not announce the model download", exc_info=True)

    def _announce_ready_after_download(self) -> None:
        """Close the first-run wait `_announce_model_download` opened. Never raises.

        That notice tells the user dictation will work once the download finishes,
        and the end of the wait was only a log line -- invisible to anyone who
        started YazSes from an app grid or a `.dmg`. Fires on one checkable signal,
        a download announced *this run*, so a cached or offline start never sees it;
        and through the persisted shown-notices record, so a crash loop that
        re-enters the download cannot repeat it.
        """
        try:
            if not self._model_download_announced:
                return
            from yazses.system import notify as notify_mod
            from yazses.system.diagnosis import should_notify

            with self._lock:
                fresh = should_notify("first-run-ready", time.time(), self._diagnosed_at)
            if not fresh:
                return
            self._persist_shown_notices()
            key = self._resolved_hotkey()
            urgency, expire_ms = notify_mod.toast_policy(False)
            notify_mod.notify(
                f"YazSes is ready — hold {key} to dictate",
                "The speech model has finished downloading.",
                urgency=urgency, expire_ms=expire_ms,
            )
        except Exception:  # noqa: BLE001 — startup must survive its own notices
            log.debug("could not announce that YazSes is ready", exc_info=True)

    def _announce_permissions(self) -> None:
        """Say which OS permissions are missing, on the desktop. Never raises.

        Every probe and every remedy string used here already existed; their only
        consumer was `yazses doctor`, a command you have to know to run. So the
        daemon would start with keyboard access denied, reach IDLE, paint the tray
        healthy, and let the user hold the key into a void -- which is, word for
        word, what the first human to run the macOS build reported on #182.

        Only DENIED is announced. UNKNOWN stays silent because it means "I could
        not tell": macOS reports a microphone nobody has been asked about yet as
        `NotDetermined`, and an absent PyObjC reports UNKNOWN too. Reddening a
        working install on the strength of a probe that did not run is the mistake
        `system/snap.py` already documents.

        Rate-limited through the same persisted record as `_report_failure`, so a
        crash loop under ``Restart=on-failure`` cannot turn one missing grant into
        five identical toasts.
        """
        try:
            from yazses.system import notify as notify_mod
            from yazses.system import permission_alerts as pa
            from yazses.system.diagnosis import should_notify

            perms = getattr(self._platform, "permissions", None)
            if perms is None:
                return

            def _state(name: str) -> str | None:
                check = getattr(perms, name, None)
                if check is None:
                    return None
                try:
                    return str(getattr(check(), "value", "")) or None
                except Exception:
                    # A probe that raises is a probe that did not run. Same rule as
                    # UNKNOWN: it must not become a finding.
                    return None

            def _advice(name: str) -> str:
                getter = getattr(perms, name, None)
                if getter is None:
                    return ""
                try:
                    return str(getter() or "")
                except Exception:
                    return ""

            probe = pa.PermissionProbe(
                keyboard=_state("check_keyboard_capture") or pa.UNKNOWN,
                microphone=_state("check_microphone") or pa.UNKNOWN,
                input_monitoring=_state("check_input_monitoring"),
                keyboard_fix=_advice("how_to_grant"),
                microphone_fix=_advice("how_to_grant_microphone"),
                input_monitoring_fix=_advice("how_to_grant_input_monitoring"),
            )

            if probe.input_monitoring is not None:
                self._grants_at_start = {"input_monitoring": probe.input_monitoring}

            # Raise the OS's own prompt for what it can still be asked (#562). Same
            # slug-keyed, persisted rate limit as the toasts below, so a login item does
            # not put a system dialog up at every start.
            for slug, method in pa.requests_for(probe):
                ask = getattr(perms, method, None)
                if ask is None:
                    continue
                with self._lock:
                    fresh = should_notify(
                        f"request-{slug}", time.time(), self._diagnosed_at
                    )
                if not fresh:
                    continue
                self._persist_shown_notices()
                try:
                    ask()
                except Exception:  # noqa: BLE001 - a prompt that cannot be raised is not fatal
                    log.debug("could not request %s", slug, exc_info=True)

            for alert in pa.alerts_for(probe):
                with self._lock:
                    fresh = should_notify(
                        f"permission-{alert.key}", time.time(), self._diagnosed_at
                    )
                if not fresh:
                    continue
                self._persist_shown_notices()
                log.warning("%s — %s", alert.title, alert.body.replace("\n", " "))
                # Informational, per `toast_policy`: there is no button to press, so
                # a `critical` toast would outrank everything on screen and sit there
                # until dismissed like an alarm. The state stays in the tray and in
                # `yazses doctor` after this clears itself.
                urgency, expire_ms = notify_mod.toast_policy(False)
                notify_mod.notify(
                    alert.title, alert.body, urgency=urgency, expire_ms=expire_ms
                )
        except Exception:  # noqa: BLE001 — startup must survive its own warnings
            log.debug("could not announce missing permissions", exc_info=True)

    def _announce_dormant_features(self) -> None:
        """Say which enabled features cannot run because their libraries are missing.

        The routes to that state never pass through `features enable`'s install: a
        hand-edited config, `--no-install`, a failed install whose key stood, and an
        upgrade that rebuilt the environment without the extra. Each feature's own
        factory then logged one line — some naming `uv sync --extra …`, which does
        nothing outside a source checkout — and the capability was dead from then
        on. This names every one, from the registry, with the one command that
        fixes it — and, where an install can work, an **Install now** button
        (`system/ondemand.py`). Nothing installs without that click: the download
        stays the user's action (ADR-019).

        Rate-limited through the same persisted record as `_announce_permissions`,
        so a crash loop cannot multiply it, and a desktop-only feature on a
        headless box is not a finding at all (see `system/dormant.py`).
        """
        try:
            from yazses.system import notify as notify_mod
            from yazses.system import ondemand
            from yazses.system.diagnosis import should_notify
            from yazses.system.dormant import dormant_features

            for item in dormant_features(self._config):
                log.warning("%s", item.describe())
                with self._lock:
                    fresh = should_notify(
                        f"dormant-{item.slug}", time.time(), self._diagnosed_at
                    )
                if not fresh:
                    continue
                self._persist_shown_notices()
                actions = ondemand.toast_actions(item)

                def _on_action(key: str, item=item) -> None:
                    ondemand.handle_action(key, item)

                urgency, expire_ms = notify_mod.toast_policy(bool(actions))
                notify_mod.notify(
                    f"{item.name} is on but cannot run",
                    ondemand.toast_body(item), urgency=urgency, expire_ms=expire_ms,
                    actions=actions, on_action=_on_action if actions else None,
                )
        except Exception:  # noqa: BLE001 — startup must survive its own warnings
            log.debug("could not check enabled features' libraries", exc_info=True)

    def _stale_permissions(self) -> list[str]:
        """Grants given AFTER this daemon started, which its hotkey tap cannot see.

        Empty -- and free -- unless something was missing at start, so a healthy install
        never probes. Otherwise re-asks the OS from *this* process (the only place the
        answer is attributed to YazSes and not to the terminal `doctor` was typed into,
        #562), at most every 30 s because `status` is polled continuously.
        """
        from yazses.system import permission_alerts as pa

        if not any(v in (pa.DENIED, pa.UNKNOWN) for v in self._grants_at_start.values()):
            return []
        now = time.monotonic()
        if self._stale_checked_at and now - self._stale_checked_at < 30.0:
            return self._stale_cached
        self._stale_checked_at = now
        perms = getattr(self._platform, "permissions", None)
        methods = {key: method for key, method, _pane in pa.DAEMON_PROBES}
        current = {
            name: pa.probe_state(perms, methods[name]) for name in self._grants_at_start
        }
        self._stale_cached = pa.grants_given_since_start(self._grants_at_start, current)
        return self._stale_cached

    def _permission_view(self) -> dict[str, str] | None:
        """This process's answer for each macOS permission switch, for `status` (#562).

        None, and free, anywhere without Input Monitoring (Linux, Windows) and before
        start-up has probed. Asked again at most every 30 s because `status` is polled
        continuously. `doctor` and the menu bar read it: a permission check made in
        another process may be answered about a terminal instead of about YazSes.
        """
        if not self._grants_at_start:
            return None
        now = time.monotonic()
        if not self._permissions_cached or now - self._permissions_checked_at >= 30.0:
            from yazses.system import permission_alerts as pa

            self._permissions_cached = pa.daemon_view(
                getattr(self._platform, "permissions", None)
            )
            self._permissions_checked_at = now
        return dict(self._permissions_cached)

    def _shown_notices_path(self):
        from yazses.system import toast_memory

        return toast_memory.path_for(self._platform.paths.data_dir)

    def _load_shown_notices(self) -> None:
        """Seed the repeat-silence record from disk. Never raises."""
        try:
            from yazses.system import toast_memory

            with self._lock:
                self._diagnosed_at.update(toast_memory.load(self._shown_notices_path()))
        except Exception:  # noqa: BLE001
            log.debug("could not read the shown-notice record", exc_info=True)

    def _persist_shown_notices(self) -> None:
        """Record what has been shown so a restart does not repeat it. Never raises."""
        try:
            from yazses.system import toast_memory

            with self._lock:
                snapshot = dict(self._diagnosed_at)
            toast_memory.save(self._shown_notices_path(), snapshot)
        except Exception:  # noqa: BLE001
            log.debug("could not persist the shown-notice record", exc_info=True)

    def _warm_portal_session(self) -> None:
        """Negotiate the Wayland portal session now, not mid-sentence.

        The RemoteDesktop portal asks the user's permission once, and `Start`
        does not return until they answer. Left lazy, that question is asked by
        the *first hold-to-talk release* -- the one moment the user is watching
        the text field they just dictated into rather than hunting for a
        permission window. Worse, the portal logs "Failed to associate portal
        window with parent window" for our empty `parent_window`, so the dialog
        can be raised behind whatever is in front.

        Doing it at startup moves the question to login, where a dialog is
        expected. On a background thread because it blocks until answered, and
        the daemon must reach IDLE and be ready for the hotkey regardless.

        A refusal is not fatal: the next dictation negotiates again -- offering the
        saved approval if there is one -- on a short budget, and `LinuxInjector`
        falls back to clipboard paste if that fails too.

        YazSes explains itself *before* `warm()` opens that dialog. The desktop's
        own wording is "Remote Desktop" confirmed by "Share" -- the only Wayland
        API for synthetic input, but read cold by someone who installed an
        offline dictation tool it says the opposite of what is happening, and
        Cancel is the rational answer to it. The explanation is spoken only when
        a dialog is actually coming: with a restore token on disk that covers what
        is being requested the portal asks nothing, and a toast on every start
        would be pure noise. A token that does not cover the pointer is left out of
        the request, so then a dialog is coming and is explained.
        """
        injector = getattr(self, "_injector", None)
        backend = getattr(injector, "_primary", injector)
        warm = getattr(backend, "warm", None)
        if warm is None:
            return

        def _explain() -> None:
            """Say what the dialog is before it appears. Never raises."""
            try:
                from yazses.inject.portal import (
                    DEVICE_POINTER,
                    consent_explanation,
                    read_token,
                    token_devices,
                )
                from yazses.system.snap import in_strict_snap

                wants_pointer = bool(getattr(backend, "wants_pointer", False))
                saved = read_token()
                if saved and (not wants_pointer or token_devices(saved) & DEVICE_POINTER):
                    return
                # Follow the request, not the feature list: a pointer consumer registered
                # on the session (Head-Pointer on Wayland) puts POINTER in the very
                # SelectDevices this dialog answers, and the copy must say so.
                title, body = consent_explanation(
                    can_avoid=not in_strict_snap(),
                    wants_pointer=wants_pointer,
                )
                log.info("%s — %s", title, body.replace("\n", " "))
                from yazses.system.notify import notify

                notify(title, body)
            except Exception:  # noqa: BLE001 — an explanation must never block the ask
                log.debug("could not explain the portal consent dialog", exc_info=True)

        def _offer_instead() -> bool:
            """True when the portal is available but unconsented — offer, don't take.

            Taking it silently is what put a screen-sharing indicator in the top bar
            of every Wayland user who had no ydotoold, for the life of the daemon,
            without anyone agreeing to it. Dictation still works meanwhile: selection
            has already fallen through to the clipboard backend.
            """
            try:
                from yazses.inject import registry
                from yazses.system import notify as notify_mod
                from yazses.system.diagnosis import should_notify

                env = registry.Env.detect(
                    (self._config.injection.backend or "auto"),
                    consent=getattr(self._config.injection, "portal_consent", "ask"),
                )
                pending = registry.select(env).needs_consent
                if not pending:
                    return False

                with self._lock:
                    fresh = should_notify(
                        "portal-offer", time.time(), self._diagnosed_at
                    )
                if fresh:
                    self._persist_shown_notices()
                    title = "YazSes is typing through the clipboard"
                    body = (
                        "Typing directly needs either ydotoold (run `yazses setup`, "
                        "then log out) or permission for the desktop portal, which "
                        "shows a sharing indicator while active. Choose one in "
                        "Settings → Text injection."
                    )
                    log.warning("%s — %s", title, body)
                    urgency, expire_ms = notify_mod.toast_policy(False)
                    notify_mod.notify(title, body, urgency=urgency, expire_ms=expire_ms)
                return True
            except Exception:  # noqa: BLE001 — never block startup on an offer
                log.debug("could not evaluate the portal consent offer", exc_info=True)
                return False

        def _run() -> None:
            try:
                if _offer_instead():
                    return
                _explain()
                if warm():
                    log.info("Wayland portal session established.")
                    return
                from yazses.inject.portal import read_token, warmup_failure_notice

                title, body = warmup_failure_notice(
                    has_saved_token=bool(read_token()),
                    wants_pointer=bool(getattr(backend, "wants_pointer", False)),
                )
                log.warning("%s. %s", title, body)
                try:
                    from yazses.system.notify import notify

                    notify(title, body)
                except Exception:  # noqa: BLE001 — a toast must never matter here
                    pass
            except Exception:  # noqa: BLE001 — a startup thread must never crash
                log.debug("portal warm-up failed", exc_info=True)

        threading.Thread(target=_run, name="portal-warm", daemon=True).start()

    def _start_portal_idle_reaper(self) -> None:
        """Close the portal session while nobody is dictating. Never raises.

        The desktop shows its screen-sharing indicator for as long as a
        RemoteDesktop session is open, and nothing about dictation needs one open
        between bursts -- so held for the daemon's life, the indicator becomes a
        permanent fixture on an application that is offline by design. Dropping it
        when idle costs one portal round trip on the next burst, and no dialog,
        because the restore token is replayed.

        Dormant unless a portal session can exist and `portal_idle_release_s` is
        positive; `0` keeps the old always-open behaviour.
        """
        timeout_s = getattr(self._config.injection, "portal_idle_release_s", 0) or 0
        if timeout_s <= 0:
            return
        injector = getattr(self, "_injector", None)
        backend = getattr(injector, "_primary", injector)
        release = getattr(backend, "release_if_idle", None)
        if release is None:
            return

        def _reap() -> None:
            # Checked several times per timeout so the indicator clears promptly
            # after the last burst rather than up to a full period later.
            tick = max(1.0, timeout_s / 4)
            while not self._stop_event.wait(tick):
                try:
                    if release(timeout_s):
                        log.info(
                            "Portal session released after %ss idle; the desktop's "
                            "sharing indicator clears until the next dictation.",
                            timeout_s,
                        )
                except Exception:  # noqa: BLE001 — housekeeping outlives its errors
                    log.debug("portal idle reaper iteration failed", exc_info=True)

        threading.Thread(target=_reap, name="portal-idle-reaper", daemon=True).start()

    # ---- Runtime residency: `[stt] idle_unload_s` (ADR-029 §1) ---------------------

    def _with_idle_unload(self, engine: SttEngine) -> SttEngine:
        """Wrap *engine* so its model can be released after idle, when the user asked.

        ``[stt] idle_unload_s = 0`` (the default) returns *engine* itself: no wrapper,
        no thread, no lock on the decode path -- an existing install is unchanged. A
        positive value wraps it in `stt.resident.IdleUnloadEngine`, which reloads through
        the same `build_engine` call, so the language check and the output wrappers apply
        to the second load exactly as to the first.
        """
        from yazses.system.residency import keep_alive_seconds

        # Capped at a year: TOML can hold an integer too large for a float, and start-up
        # must not fail on it.
        seconds = int(keep_alive_seconds(getattr(self._config.stt, "idle_unload_s", 0)))
        if seconds <= 0:
            return engine
        from yazses.stt.resident import IdleUnloadEngine

        stt = self._config.stt
        log.info(
            "[stt] idle_unload_s = %d: the speech model is released after %d s without "
            "a decode and reloaded on the next press.", seconds, seconds,
        )
        wrapped = IdleUnloadEngine(
            lambda: build_engine(stt),
            seconds,
            engine=engine,
            on_loaded=self._on_stt_engine_loaded,
        )
        self._idle_unload_engine = wrapped
        return wrapped

    def _prime_speech_detector(self) -> None:
        """Load the speech-presence detector during start-up, not on the first burst.

        Only when the check is on and no mode at start-up exempts it, so a daemon that
        never runs the check never loads Silero. Never raises: a detector that cannot
        load fails open on every burst exactly as it would have without this.
        """
        acc = self._config.accessibility
        wm = self._config.whispermode
        if not speech_check_applies(
            enabled=acc.speech_presence_check,
            dysfluency_friendly=acc.dysfluency_friendly,
            sotto_voce=wm.enabled and wm.command_channel,
        ):
            return
        took = prime_detector(int(self._config.audio.sample_rate))
        if took is not None:
            log.debug("Speech-presence detector ready in %.0f ms.", took)

    def _start_stt_idle_unloader(self) -> None:
        """Run the idle-unload tick beside the portal reaper. Dormant at the default.

        `_idle_unload_engine` is set only by `_with_idle_unload`; with
        ``idle_unload_s = 0`` it stays None and no thread is started.
        """
        engine = self._idle_unload_engine
        if engine is None:
            return
        from yazses.system.residency import unload_tick_s

        tick = unload_tick_s(engine.idle_unload_s)

        def _loop() -> None:
            while not self._stop_event.wait(tick):
                try:
                    self._stt_idle_unload_tick()
                except Exception:  # noqa: BLE001 — housekeeping outlives its errors
                    log.debug("stt idle-unload tick failed", exc_info=True)

        threading.Thread(target=_loop, name="stt-idle-unload", daemon=True).start()

    def _stt_idle_unload_tick(self) -> bool:
        """Release the speech model if it is due and nothing is using it. True if released.

        The daemon state is checked under ``self._lock``, the same lock `_on_hold_start`
        takes to enter RECORDING, so a press cannot slip in between "idle" and the
        unload. `detach_if_idle` never blocks and refuses while any decode is counted in,
        so a decode outside the hold path (a meeting chunk, a spoken answer, a streaming
        window) is never cut short either. `ask_human` and Punch-In record while the
        state stays IDLE, so a side take counts as use: otherwise a long one would lose
        the model under the speaker and wait for a reload afterwards. The model is dropped after the lock is
        released: its native destructor is not instant, and a press must not wait on it.
        """
        engine = self._idle_unload_engine
        if engine is None:
            return False
        with self._lock:
            if not self._state.ready or self._state.state not in (
                TrayState.IDLE, TrayState.PAUSED,
            ):
                return False
            # Read without `_side_lock`, which is taken before `self._lock`, never
            # after. A take that starts just after this read prefetches the model.
            if self._side_take is not None:
                engine.touch()
                return False
            released = engine.detach_if_idle()
        if released is None:
            return False
        del released
        import gc

        gc.collect()
        idle = engine.released_after_s
        log.info(
            "Speech model released after %.0f s idle ([stt] idle_unload_s = %d); it "
            "reloads on the next press.",
            idle if idle is not None else engine.idle_unload_s,
            int(round(engine.idle_unload_s)),
        )
        return True

    def _latency_keep_alive_s(self) -> float:
        """``[residency] latency_keep_alive_s`` as safe seconds: 0.0 off, capped at a year.

        Total on purpose: the TOML can hold an integer no float can represent, and a
        startup that raised on it would take the daemon down even with ``[latency]`` off.
        """
        from yazses.system.residency import keep_alive_seconds

        return keep_alive_seconds(getattr(self._config.residency, "latency_keep_alive_s", 0))

    def _start_latency_pool_evictor(self) -> None:
        """Release idle governor models on a tick. Dormant at the default.

        Started only when ``[residency] latency_keep_alive_s`` is positive and the
        governor exists; at 0 no thread starts and the pool keeps every model.
        """
        from yazses.system.residency import MAX_KEEP_ALIVE_S, unload_tick_s

        keep_alive = self._latency_keep_alive_s()
        if keep_alive <= 0 or self._governor is None:
            return
        if keep_alive >= MAX_KEEP_ALIVE_S:
            log.warning(
                "[residency] latency_keep_alive_s = %r is longer than a year; using %d s.",
                self._config.residency.latency_keep_alive_s, int(MAX_KEEP_ALIVE_S),
            )

        tick = unload_tick_s(keep_alive)

        def _loop() -> None:
            while not self._stop_event.wait(tick):
                try:
                    self._latency_pool_evict_tick()
                except Exception:  # noqa: BLE001 — housekeeping outlives its errors
                    log.debug("latency pool evict tick failed", exc_info=True)

        threading.Thread(target=_loop, name="latency-pool-evict", daemon=True).start()

    def _latency_pool_evict_tick(self) -> list[tuple[str, int]]:
        """Drop the governor models idle past the keep-alive. Returns the evicted keys.

        The pool holds its own lock; nothing here takes ``self._lock``, so a press never
        waits on an eviction. The memory is returned by a ``gc.collect`` only when
        something actually went.
        """
        pool = self._governor
        if pool is None:
            return []
        evicted = pool.evict_idle()
        if not evicted:
            return []
        import gc

        gc.collect()
        log.info(
            "Latency governor released %s after at least %d s idle ([residency] "
            "latency_keep_alive_s); they reload when the CPU is busy again.",
            ", ".join(f"{model} (beam {beam})" for model, beam in evicted),
            int(self._latency_keep_alive_s()),
        )
        return [(str(model), int(beam)) for model, beam in evicted]

    def _latency_residency_payload(self) -> dict[str, object] | None:
        """The governor pool's residency for `status`, or None when there is no pool.

        None at ``latency_keep_alive_s = 0`` as well: the pool reports None then, so the
        reply shape matches `stt_residency` -- null when nothing is tracked.
        """
        pool = self._governor
        if pool is None:
            return None
        try:
            return pool.residency_snapshot()
        except Exception:  # noqa: BLE001 — a status reply must not fail on a status row
            log.debug("latency residency snapshot failed", exc_info=True)
            return None

    def _prefetch_stt_engine(self) -> None:
        """A recording began: restart the keep-alive, or start the reload if the model is out.

        Called for a hold, and for the two recordings that do not go through one
        (`ask_human`'s listener and Punch-In's re-speak), which leave the daemon IDLE.
        Capture never waits for this -- the recorder does not touch the engine -- so the
        reload overlaps the user speaking instead of following it. A no-op with the
        plain engine.
        """
        engine = self._idle_unload_engine
        if engine is None:
            return
        try:
            engine.prefetch()
        except Exception:  # noqa: BLE001 — a failed prefetch must not cost the burst
            log.debug("Speech-model prefetch failed", exc_info=True)

    def _stt_reload_pending(self) -> bool:
        """Whether this burst's decode will first wait for the speech model to load."""
        engine = self._idle_unload_engine
        if engine is None:
            return False
        return engine.is_loading or not engine.is_resident

    def _stt_residency_payload(self) -> dict[str, object] | None:
        """The engine's residency for `status`, or None when `[stt] idle_unload_s` is 0.

        None rather than ``{"loaded": True, ...}`` at the default: without the wrapper
        nothing tracks residency, and before `_build_pipeline` finishes there is no model
        at all, so a ``loaded: true`` would be the config repeated as a fact -- the shape
        that hid a failed Parakeet load (#644). It also leaves the reply, and `yazses
        status`, unchanged for every install that has not opted in.

        Called under ``self._lock``; `IdleUnloadEngine.residency_snapshot` only *tries*
        the engine lock, so a status poll never waits behind a decode or a reload.
        """
        engine = self._idle_unload_engine
        if engine is None:
            return None
        try:
            return engine.residency_snapshot()
        except Exception:  # noqa: BLE001 — a status reply must not fail on a status row
            log.debug("stt residency snapshot failed", exc_info=True)
            return None

    def _on_stt_engine_loaded(self) -> None:
        """A reload finished (or failed): leave the burst's "loading" state for transcribing.

        Called by `IdleUnloadEngine` with none of its own locks held. Only the LOADING a
        reload put up is touched -- `ready` is False during start-up, whose LOADING is
        `run()`'s to end.
        """
        with self._lock:
            if self._state.ready and self._state.state == TrayState.LOADING:
                self._state.state = TrayState.TRANSCRIBING

    def _start_update_watcher(self) -> None:
        """Start the opt-in "a newer YazSes is out" watcher.

        Dormant unless ``[general] update_check`` is on — it is the only outbound
        connection YazSes ever makes, so it is a choice, not a default.
        """
        if not getattr(self._config.general, "update_check", False):
            return
        threading.Thread(
            target=self._watch_for_updates, name="update-check", daemon=True
        ).start()
        log.info("Update check enabled; will look for a newer release periodically.")

    def _watch_for_updates(self) -> None:
        """Ask periodically whether a newer release exists; announce it once.

        Every failure is swallowed on purpose. A machine behind a firewall must
        keep dictating exactly as before — a blocked check is a no-op that retries
        at the next tick, never an error the user has to clear.
        """
        import time

        from yazses.system import update_notify
        from yazses.system.notify import notify
        from yazses.system.updater import check_update

        state_path = self._platform.paths.data_dir / update_notify.STATE_NAME
        interval_h = getattr(self._config.general, "update_check_interval_hours", 24)
        # Tick often enough to react to a laptop waking up mid-interval, but let
        # `should_check` decide what is actually due.
        tick_s = 900.0
        # A first check right at startup would race the model load and compete
        # with the user's first dictation, so the loop waits one tick first.
        while not self._stop_event.wait(tick_s):
            try:
                state = update_notify.read_state(state_path)
                now = time.time()
                if not update_notify.should_check(now, state.last_check, interval_h):
                    continue
                status = check_update(self._version())
                state.last_check = now
                if update_notify.should_notify(status, state.notified_version):
                    summary, body = update_notify.notification(status)
                    notify(summary, body)
                    state.notified_version = status.latest or ""
                    log.info("A newer YazSes is available: %s", status.latest)
                elif status.latest is None:
                    log.debug("Update check could not reach the source: %s", status.note)
                update_notify.write_state(state_path, state)
            except Exception:  # noqa: BLE001 — a background check must never escalate
                log.debug("Update check iteration failed", exc_info=True)

    def _version(self) -> str:
        """The running version, for the update check ("dev" in a source tree)."""
        from yazses import branding

        return branding.version()

    def shutdown(self) -> None:
        log.info("Shutting down.")
        # Stop the tray supervisor first, so it can't relaunch a tray on the way out.
        self._stop_event.set()
        # ADR-v2-148 shutdown order, from the first line that stops anything: the global
        # hands-free gate closes before any activation source below is stopped, so the face
        # switch's last frames before its loop exits cannot press into a closing daemon
        # (#417). `_shutdown` closes it again (idempotent) for the paths that never come here.
        if (emg := getattr(self, "_emg_hold", None)) is not None:
            emg.close()  # before the gate's shutdown, which reads as a pause
        safety = getattr(self, "_handsfree_safety", None)
        if safety is not None:
            try:
                safety.shutdown("daemon shutting down")
            except Exception:
                log.exception("Hands-free safety shutdown raised")
        if self._command_hotkey is not None:
            try:
                self._command_hotkey.stop()
            except Exception:
                log.exception("Command-hotkey stop raised")
        for source in self._extra_activations:
            try:
                source.stop()
            except Exception:
                log.exception("Activation-source stop raised")
        if self._hotkey is not None:
            try:
                self._hotkey.stop()
            except Exception:
                log.exception("Hotkey stop raised")
        # The rest happens in the finally block of run().

    # ---- Build phase -------------------------------------------------------

    def _build_engine_unless_stopped(self, stt: Any) -> SttEngine:
        """`build_engine` on a side thread, so that a stop does not wait for it.

        The first run downloads the model inside that call, for minutes, and nothing
        can interrupt it: the SIGTERM handler only sets an event, which the thread
        doing the load never got to look at. So this thread waits for the load *or*
        the stop. Raises `_LoadAbandoned` when the stop wins; whatever the load
        raises is raised here unchanged.
        """
        engines: list[SttEngine] = []
        errors: list[BaseException] = []
        done = threading.Event()

        def _load() -> None:
            try:
                engines.append(build_engine(stt))
            except BaseException as exc:  # noqa: BLE001 — re-raised by the waiter
                errors.append(exc)
            finally:
                done.set()

        threading.Thread(target=_load, daemon=True, name="stt-load").start()
        while not done.wait(_LOAD_POLL_S):
            # A load that is nearly over finishes normally, with an ordinary exit.
            if self._stop_event.is_set() and not done.wait(_LOAD_STOP_GRACE_S):
                self._load_abandoned = True
                raise _LoadAbandoned
        if errors:
            raise errors[0]
        return engines[0]

    def _exit_abandoning_load(self) -> None:
        """End the process while a model load is still running. Call after `_shutdown`.

        Returning is not enough: huggingface_hub downloads on a thread pool that the
        interpreter joins on the way out, so the process would stay for the rest of
        the download. Killing it is safe for the cache, because the hub links a file
        into the snapshot only once it is whole.
        """
        log.info("Exiting without waiting for the model load.")
        logging.shutdown()
        os._exit(0)  # 0: `Restart=on-failure` must not bring a stopped daemon back

    def _build_pipeline(self) -> None:
        cfg = self._config
        log.info("Loading STT engine %r (model %r)...", cfg.stt.engine, cfg.stt.model)
        self._announce_model_download(cfg)
        self._engine = self._with_idle_unload(self._build_engine_unless_stopped(cfg.stt))
        self._remember_engine_info()
        self._prime_speech_detector()

        # [injection] backend selects the Linux injector (type | ydotool |
        # clipboard | wtype | auto), and fallback_to_clipboard the runtime fallback.
        # Both are bridged through the env vars inject.auto.get_injector honours, so
        # no platform factory signature changes; non-Linux platforms ignore them.
        # The bridge lives in inject/auto.py because the three CLI commands whose job
        # is to *test the injector* have to apply the same one -- they did not, and
        # tested `auto` while the daemon used what the user configured.
        from yazses.inject.auto import apply_injection_config

        apply_injection_config(self._config.injection)
        self._injector = self._platform.injector_factory()
        log.info("Injection backend: %s", self._injection_backend_name())

        if cfg.latency.enabled:
            self._build_governor()

        if cfg.streaming.enabled:
            self._stream_engine = StreamingEngine(
                self._engine,
                cfg.streaming.partial_interval_ms,
            )
            log.info("Streaming STT enabled (partial every %d ms)", cfg.streaming.partial_interval_ms)

        if self._endpoint is not None:
            log.info("Endpoint anticipation enabled (pre-warm=%s)", cfg.endpoint.prewarm)

        self._recorder = AudioRecorder(
            cfg.audio.sample_rate,
            cfg.audio.max_record_seconds,
            on_chunk=self._on_audio_chunk,
            device=cfg.audio.device or None,
            on_cap=self._on_record_cap,
        )

        self._padding_buffer = PreSpeechRingBuffer(
            padding_ms=cfg.accessibility.pre_speech_padding_ms,
            sample_rate=cfg.audio.sample_rate,
        )

        # Watch the OS default input device so a silent switch (a plugged-in monitor /
        # headset stealing capture) is surfaced + auto-healed. Polls only while idle,
        # so PortAudio is never re-initialised mid-recording. Dormant when disabled.
        if cfg.audio.device_change_notify and cfg.audio.device_poll_interval_s > 0:
            from yazses.audio.devices import effective_default_input_name, reinit_portaudio

            def _poll_default() -> str | None:
                reinit_portaudio()  # refresh so hotplugged devices are visible
                # Not `current_default_input_name` directly: on ALSA/PipeWire that
                # answers `default`, a route rather than a microphone, so comparing
                # it over time compared `default` with `default` for ever and this
                # watcher could never fire on the setup most Linux users have. The
                # resolver reads through the alias with `wpctl` -- already used by
                # `audio status` and `doctor`, no new dependency -- and returns None
                # rather than the alias when it cannot, so a host without `wpctl`
                # stays quiet instead of oscillating between the two spellings.
                return effective_default_input_name()

            self._device_monitor = DeviceMonitor(
                poll_fn=_poll_default,
                # Asked right before every re-init: nothing records and no stream is open.
                is_idle=self._audio_idle,
                on_change=self._on_default_device_changed,
                interval_s=cfg.audio.device_poll_interval_s,
                # The hands-free level streams (Vocal Morse, the Mouth-Sound Switch, the
                # Vocal Joystick) stay open while the daemon is IDLE. Skipping every poll
                # while one was open left the watcher blind for the whole session whenever
                # `[morsevox]` was on; the monitor now closes them for a re-scan and lets
                # them reopen (`plan_device_poll`). Read at poll time: built further down.
                level_streams=self._level_stream_owners,
                recording=self._recording_in_flight,
                # Between re-scans, read the default without a re-init -- safe under an
                # open stream, and on PipeWire `wpctl` sees a switch PortAudio's start-up
                # device list cannot.
                peek_fn=effective_default_input_name,
                # How often the open streams are cycled for a full re-scan, and the longest
                # a user mid-gesture can hold that off. Shipped defaults 30 s / 600 s.
                rescan_every_s=cfg.audio.level_stream_rescan_s,
                max_defer_s=cfg.audio.level_stream_in_use_max_s,
            )

        # Say at start when password fields cannot be recognised, whichever detector
        # the settings below build.
        if cfg.fieldaware.enabled:
            self._check_fieldaware()

        # "No text target" guard: build the detector (AT-SPI focus tracker when available,
        # else best-effort xdotool). Dormant when [injection] target_guard == "off".
        if cfg.injection.target_guard != "off":
            from yazses.inject.target import AtspiFocusTracker, TargetDetector

            # Windows' answer to "will the window even take our input?" (UIPI); None
            # on platforms that cannot be blocked that way or cannot tell.
            block_probe = getattr(self._platform, "input_block_probe", None)
            self._input_block_probe = block_probe
            tracker = AtspiFocusTracker()
            if tracker.available() and tracker.start():
                self._target_detector = TargetDetector(atspi=tracker, block_probe=block_probe)
            else:
                # best-effort xdotool only
                self._target_detector = TargetDetector(block_probe=block_probe)
            log.info(
                "Text-target guard enabled (%s%s; action=%s).",
                "AT-SPI" if tracker.available() else "best-effort X11",
                " + elevated-window check" if block_probe is not None else "",
                cfg.injection.target_guard,
            )
        elif cfg.fieldaware.enabled:
            self._role_detector = self._build_role_detector()

        key_id = cfg.hotkey.key
        if key_id == "auto":
            key_id = self._platform.default_hotkey
        # `[hotkey] mode = "toggle"` (#869): the same key, as a press-on / press-off latch.
        self._toggle = self._build_toggle(cfg)
        if self._toggle is not None:
            on_key_down, on_key_up = self._on_toggle_press, self._on_toggle_release
        else:
            on_key_down, on_key_up = self._on_hold_start, self._on_hold_end
        self._hotkey = self._platform.hotkey_factory(
            key_id,
            cfg.hotkey.hold_threshold_ms,
            on_key_down,
            on_key_up,
        )

        # Optional dedicated command key: a second listener that forces command
        # mode while held. Ignored if unset or the same as the dictation key.
        self._command_hotkey = self._make_command_hotkey(cfg, key_id)
        if self._toggle is not None and cfg.autostop.enabled:
            # Both latch the recording open; two latches on one key would fight over every
            # release. Toggle is the explicit choice of how the key behaves, so it wins.
            log.info("[autostop] is not used while [hotkey] mode = \"toggle\": the second "
                     "press ends the recording instead of trailing silence.")
            self._autostop = None
        else:
            self._autostop = self._build_autostop(cfg)

        # ADR-v2-145: one camera owner per daemon, so gaze, the Head-Pointer and the
        # face switch cannot each open the webcam and meet "device already busy".
        # None while `[perception]` is off (the shipped default), and then every
        # camera feature keeps the path it has always had. Built *before* the gaze
        # targeter because gaze is the first consumer to take a lease (#396); building
        # it opens nothing, the first lease does. `shutdown` closes it.
        # Before any of them: a saved camera is found again by name or path, since its
        # index may have moved (#924). Nothing to do unless `[camera] device` is set.
        self._saved_camera = self._resolve_saved_camera(cfg)
        self._perception = self._build_perception_source(cfg)

        # Glance-Type look-to-pane (design/v2-cognitive-layer §3.3). Dormant unless
        # [gaze] enabled + route_dictation, with a calibration + X11 desktop + deps.
        #
        # Built before the activation sources so the modality router below can ask
        # whether gaze *actually* came up, rather than whether it was requested.
        self._gaze_targeter = self._build_gaze_targeter(cfg)

        # Implicit refinement of that calibration from clicks (#398). Opt-in twice over
        # (it holds the camera and listens for clicks) and dormant, with a logged
        # reason, wherever the platform has no click observer (Wayland, headless).
        self._gaze_refinement = self._build_gaze_refinement(cfg)

        # Head-Pointer (ADR-v2-052): a lease on the camera above, a pointer sink from the
        # platform, and the global stop state. Dormant -- no lease, no sink, no thread --
        # unless `[headpointer] enabled` *and* the shared source and a pointer backend exist.
        self._handsfree_safety = self._build_handsfree_safety(cfg)
        self._headpointer = self._build_headpointer(cfg)
        self._vocaljoystick = self._build_vocaljoystick(cfg)
        # The Mouth-Sound Switch is built further down, after the read-back voice: without
        # the overlay it announces each scan step through that voice (ADR-v2-097).
        # Vocal Morse (ADR-v2-105): None unless `[morsevox] enabled`; building opens no mic.
        self._morsevox = self._build_morsevox(cfg)
        # Gesture Chords (ADR-v2-043): face/head tokens from the same shared camera, resolved
        # by gesture/chords.py. Dormant unless `[gesture] enabled` *and* a chord is bound.
        self._gesture = self._build_gesture(cfg)
        # Voice Mouse Grid (ADR-v2-030): None unless `[mousegrid] enabled`; opens no sink.
        self._mousegrid = self._build_mousegrid(cfg)

        # ADR-v2-011 role arbitration. Must precede the activation sources, because
        # it decides what role EMG plays among them.
        self._modality_roles = self._resolve_modality_roles(cfg)

        # Voice window focus (#39). None on Wayland (which forbids cross-client
        # focus) and without xdotool; the spoken command then stays dictation.
        self._window_backend = self._build_window_backend(cfg)

        # Optional non-keyboard activation sources (EMG squeeze via [emg]).
        self._extra_activations = self._build_activation_sources(cfg)
        self._register_camera_consumers()
        # Tier 2 natural-language intent fallback (ADR: commands/slm_router.py).
        # None unless `[commands] slm_model_path` names a usable model.
        self._slm_router = self._build_slm_router(cfg)
        # Editor command profiles. After the text-target guard above, whose detector
        # is reused for the focused-app lookup on Linux (macOS and Windows use the
        # platform's own provider). None unless `[commands] editor_profiles`.
        self._command_profiles = self._build_command_profiles(cfg)

        # Opt-in self-improvement corpus (ADR-012). Dormant unless enabled.
        self._corpus = None
        if cfg.learning.enabled:
            from yazses.learning.capture import build_writer

            self._corpus = build_writer(self._platform.paths.data_dir, cfg.learning,
                                        cfg.meeting.participants_dir)
        if self._corpus is not None:
            # The file, not `cfg`: learning may be turned off without a restart.
            config_file = self._platform.paths.config_file
            self._corpus.still_enabled = lambda: load_config(config_file).learning.enabled

        # Code-switch routing (ADR-v2-008) is designed but NOT wired. The router in
        # `polyglot/router.py` decides from per-span language IDs, and no decode path
        # produces them: the `SttEngine` seam returns text only, and faster-whisper
        # reports one language per call. Until something does, nothing consults a
        # router, so the daemon must not build one and announce it as "active" -- it
        # says what really happens instead. Reads config only: `yazses.polyglot` stays
        # unimported, which is what keeps `polyglot` honestly in `_UNWIRED`.
        if cfg.polyglot.enabled:
            log.warning(POLYGLOT_NOT_WIRED_WARNING)

        # Opt-in post-dictation edit capture (signal b). Reads the editor line
        # back after a dictation; never logs keystrokes. Disabled unless a
        # reachable editor socket is configured.
        self._edit_watcher = None
        if self._corpus is not None and cfg.learning.capture_edits:
            from yazses.learning.edit_watch import EditWatcher, build_neovim_reader

            reader = build_neovim_reader(cfg.learning.editor_socket)
            if reader is not None:
                self._edit_watcher = EditWatcher(
                    reader,
                    self._corpus.update_correction_for,
                    delay_s=cfg.learning.edit_capture_delay_s,
                )
                log.info("Edit capture enabled (editor read-back).")

        # Opt-in offline LLM dictation cleanup (parity with Rust [cleanup]).
        # None unless [filters.disfluency] llm_enabled is set.
        self._cleaner = build_cleaner(cfg.filters.disfluency)

        # Read-Back Loop: offline TTS that speaks the transcript back (ADR-011).
        # None when [tts] disabled; NullTtsBackend when enabled-but-unavailable.
        self._tts = None
        if cfg.tts.enabled:
            from yazses.tts.factory import build_tts

            self._tts = build_tts(cfg.tts)
        if self._tts is not None:
            log.info(
                "Read-back TTS enabled (backend=%s, mode=%s)",
                self._tts.name, cfg.accessibility.read_back,
            )

        # Mouth-Sound Switch (ADR-v2-097): None unless `[mouthswitch] enabled`; opens no mic.
        # Built after the read-back voice above, which it may use to announce the scan.
        self._mouthswitch = self._build_mouthswitch(cfg)

        # Cocktail Filter / Voiceprint Mind: build the speaker embedder and load the
        # enrolled voiceprint when either feature is on (dormant/None otherwise).
        if cfg.cocktail.enabled or cfg.voiceprint.enabled or cfg.voiceguard.enabled:
            from yazses.voiceprint.factory import build_embedder, unavailable_message
            from yazses.voiceprint.store import load_voiceprint

            self._embedder = build_embedder(cfg.voiceprint)
            self._voiceprint = self._load_voiceprint_vector()
            if self._embedder is None:
                # Not always a missing library: Cocktail Filter on with `[voiceprint]`
                # off lands here too, and was told to install an extra it already had.
                log.warning(
                    "No speaker embedder, so Cocktail Filter and voiceprint features "
                    "stay dormant. %s",
                    unavailable_message(cfg.voiceprint, cfg),
                )
            elif self._voiceprint is None:
                log.warning("No enrolled voiceprint yet; run `yazses enroll-voice`.")
            _ = load_voiceprint  # referenced via the helper below
        # Voice Guard (ADR-v2-018): say at start, once, why an enabled guard cannot judge.
        if cfg.voiceguard.enabled:
            from yazses.voiceguard.admission import inactive_reason as voiceguard_inactive

            self._warn_feature_inert("voiceguard", voiceguard_inactive(
                cfg, embedder_ready=self._embedder is not None,
                enrolled=self._voiceprint is not None,
                unreadable=self._voiceprint is None and self._voiceprint_path().exists(),
            ))

    def _voiceprint_path(self):
        return self._platform.paths.data_dir / "voiceprint.enc"

    def _load_voiceprint_vector(self):
        """Load the enrolled speaker embedding vector, or None if not enrolled."""
        if not self._voiceprint_path().exists():
            return None
        try:
            from yazses.learning.crypto import Cipher, MissingKeyError, load_or_create_key
            from yazses.voiceprint.store import load_voiceprint

            try:
                key = load_or_create_key(self._platform.paths.data_dir)
            except MissingKeyError as exc:
                log.warning("The voiceprint cannot be read: %s", exc)
                return None
            cipher = Cipher(key)
            emb = load_voiceprint(self._voiceprint_path(), cipher)
            return emb.vector if emb is not None else None
        except Exception as exc:
            log.debug("Voiceprint load failed: %s", exc)
            return None

    def _load_meeting_participants(self):
        """Load enrolled meeting participants ({name: vector}); empty if none/no embedder."""
        if self._embedder is None:
            return {}
        try:
            from yazses.learning.crypto import Cipher, MissingKeyError, load_or_create_key
            from yazses.meeting.participants import load_participants

            try:
                key = load_or_create_key(
                    self._platform.paths.data_dir, self._config.meeting.participants_dir
                )
            except MissingKeyError as exc:
                log.warning("Enrolled participants cannot be read: %s", exc)
                return {}
            cipher = Cipher(key)
            return load_participants(self._config.meeting, cipher)
        except Exception as exc:
            log.debug("Participant load failed: %s", exc)
            return {}

    def _start_ipc_server(self) -> None:
        socket_path = self._platform.paths.ipc_socket
        server = self._platform.ipc_server_factory(socket_path)
        server.register("status", self._handle_status)
        # Staged dictation (#294): the deterministic commit path. Deliberately the
        # default one — a spoken commit can be produced by the mis-transcription
        # the buffer exists to catch.
        server.register("staged", self._handle_staged)
        # Send to (ADR-031): `yazses send-to <client>` without TEXT hands the staged
        # buffer or the last burst to a desktop AI client, pre-filled and never sent.
        server.register("send_to", self._handle_send_to)
        server.register("shutdown", self._handle_shutdown)
        server.register("inject", self._handle_inject)
        server.register("remote_start", self._handle_remote_start)
        server.register("remote_stop", self._handle_remote_stop)
        server.register("remote_status", self._handle_remote_status)
        server.register("enroll_start", self._handle_enroll_start)
        server.register("streaming_enable", self._handle_streaming_enable)
        server.register("streaming_disable", self._handle_streaming_disable)
        server.register("mark_last_wrong", self._handle_mark_last_wrong)
        server.register("punch_in", self._handle_punch_in)
        server.register("readback_speak", self._handle_readback_speak)
        server.register("recall", self._handle_recall)
        server.register("scratch", self._handle_scratch)
        server.register("meeting_start", self._handle_meeting_start)
        server.register("meeting_stop", self._handle_meeting_stop)
        server.register("meeting_status", self._handle_meeting_status)
        server.register("pin_mic", self._handle_pin_mic)
        server.register("recalibrate_mic", self._handle_recalibrate_mic)
        server.register("ask_human", self._handle_ask_human)
        server.register("headpointer", self._handle_headpointer)
        server.register("handsfree", self._handle_handsfree)
        server.register("facegesture", self._handle_facegesture)
        server.register("camera", self._handle_camera)
        server.register("gesture", self._handle_gesture)
        server.register("mousegrid", self._handle_mousegrid)
        server.serve_in_thread()
        self._ipc_server = server

    # ---- Pipeline callbacks -----------------------------------------------

    def _make_command_hotkey(self, cfg, dictation_key_id: str):
        """Build the dedicated command-key backend, or None when not configured.

        Returns None when ``[hotkey] command_key`` is empty or equal to the
        dictation key (a second listener on the same key would be redundant).
        """
        command_key = (cfg.hotkey.command_key or "").strip()
        if not command_key or command_key.lower() == dictation_key_id.lower():
            return None
        log.info("Command key enabled: hold %s for command mode.", command_key)
        return self._platform.hotkey_factory(
            command_key,
            cfg.hotkey.hold_threshold_ms,
            self._on_command_hold_start,
            self._on_command_hold_end,
        )

    def _resolve_modality_roles(self, cfg) -> dict[str, str]:
        """Resolve ``role -> modality`` from what is actually available (#136).

        ADR-v2-011's router has been pure policy with no caller since July: the
        `modality` slug sat in `_UNWIRED` because enabling it wrote a config key
        nothing read. This is the read.

        "Available" means configured-and-constructible, not merely enabled, so
        the map describes the machine in front of the user: `voice` and
        `keyboard` are always present, `emg` only with a device port, `gaze`
        only when the targeter actually built (calibration + X11 + deps). An
        empty map means the feature is off, and every caller treats that as
        "behave exactly as before".
        """
        if not cfg.modality.enabled:
            return {}
        from yazses.modality.router import ModalityPolicy, resolve_roles

        available = ["voice", "keyboard"]
        if (cfg.emg.device_port or "").strip():
            available.append("emg")
        # Biosignal switches (ADR-v2-152): a muscle squeeze is the same kind of input as an
        # `[emg]` band and takes its `command` role in the preset; `biosignal` is listed too
        # so the available set says what is plugged in (a preset gives it no role of its own).
        bio = getattr(cfg, "biosignal", None)
        if bio is not None and bio.enabled and (bio.source or "").strip():
            available.append("biosignal")
            if bio.emg and "emg" not in available:
                available.append("emg")
        if getattr(self, "_gaze_targeter", None) is not None:
            available.append("gaze")
        policy = ModalityPolicy.from_preset(cfg.modality.preset, cfg.modality.priority)
        roles = resolve_roles(available, policy)
        log.info("Modality roles (%s): %s", cfg.modality.preset,
                 ", ".join(f"{r}->{m}" for r, m in sorted(roles.items())) or "none")
        return roles

    def _build_activation_sources(self, cfg) -> list:
        """Build the non-keyboard activation sources ([emg] squeeze, [facegesture] face).

        The EMG backends are constructed only when ``[emg] device_port`` (or
        ``ble_address``) is set. ``mode = "command"`` (the default there) drives the
        command-key callbacks — a squeeze speaks a command; ``full_text`` drives
        plain hold-to-talk dictation. A missing pyserial makes the backend's run()
        a logged no-op, and any init failure is caught, so this can never break
        startup. The webcam face-gesture switch joins the same list through
        :meth:`_build_face_gesture_source`, so every non-keyboard source is started
        and stopped by one caller rather than each growing its own.
        """
        sources: list = self._build_face_gesture_source(cfg)
        # Biosignal switches ([biosignal], ADR-v2-152): joins the same list, so it is started
        # and stopped by the same caller. An empty list, and no import, unless enabled.
        sources.extend(self._build_biosignal_source(cfg))
        port = (cfg.emg.device_port or "").strip()
        address = (cfg.emg.ble_address or "").strip()
        if not port and not address:
            return sources

        # The modality router, when enabled, is what decides whether EMG owns
        # commands — that is the arbitration ADR-v2-011 describes, and the
        # runtime read that takes `modality` out of _UNWIRED. With it off,
        # `[emg] mode` alone decides, exactly as before.
        mode = cfg.emg.mode
        roles = getattr(self, "_modality_roles", {})
        if roles:
            mode = "command" if roles.get("command") == "emg" else "full_text"
            if mode != cfg.emg.mode:
                log.info("Modality router set EMG to %s mode (config said %s).",
                         mode, cfg.emg.mode)
        # Chosen explicitly, and an unrecognised value logged rather than absorbed.
        # `mode` used to pick command mode on an exact "command" and let *everything
        # else* fall through to dictation -- so `mode = "commmand"` silently typed the
        # transcript of every squeeze into the focused window instead of running a
        # command, and the line below reported it as `(commmand mode)`, echoing the
        # typo back as if it were a mode that exists. `configcheck` now repairs the
        # value before it reaches here (`_ENUMS["emg.mode"]`); this stays because a
        # daemon that is handed a config from somewhere else must still not pick the
        # opposite of what was asked in silence.
        if mode not in ("command", "full_text"):
            log.warning("[emg] mode = %r is not a mode; using 'command'. "
                        "Valid values: command | full_text.", mode)
            mode = "command"
        from yazses.handsfree.switchhold import SwitchHold

        hold = SwitchHold(
            paused=self._switches_paused,
            watch=lambda: self._handsfree_safety is not None,
        )
        if mode == "command":
            start, end = self._on_emg_command_hold_start, self._on_emg_command_hold_end
        else:
            start, end = self._on_emg_hold_start, self._on_emg_hold_end

        if port:
            try:
                from yazses.platform.emg.backend import EMGBackend

                sources.append(EMGBackend(port, cfg.emg.baud_rate, start, end))
                self._emg_hold = hold
                log.info("EMG activation source enabled on %s (%s mode).", port, mode)
            except Exception:
                log.warning("EMG activation source init failed; continuing without.",
                            exc_info=True)

        # `[emg] ble_address` was a documented, `doctor`-reported setting that
        # nothing read: this factory looked only at `device_port`, so an armband
        # paired over Bluetooth was configured, reported OK, and never connected.
        # BLEEMGBackend duck-types the same HotkeyBackend and takes the same two
        # callbacks, so it is the same wiring with a different transport.
        if address:
            try:
                from yazses.platform.emg.ble_backend import BLEEMGBackend

                sources.append(BLEEMGBackend(address, start, end))
                self._emg_hold = hold
                log.info("EMG BLE activation source enabled for %s (%s mode).",
                         address, mode)
            except Exception:
                log.warning("EMG BLE activation source init failed; continuing "
                            "without.", exc_info=True)

        # Both transports configured is allowed rather than silently resolved:
        # they are two physical devices, and picking one for the user would be a
        # guess. Say so, because a stray squeeze from a forgotten second armband
        # is otherwise very hard to attribute.
        if port and address:
            log.warning("Both [emg] device_port and ble_address are set — running "
                        "BOTH activation sources. Clear one if that is not intended.")
        return sources

    def _build_biosignal_source(self, cfg) -> list:
        """The EEG/EMG/EOG switch runner as an activation source, or an empty list.

        Built only when ``[biosignal] enabled`` *and* ``source`` names something to read; the
        biosignal package is not imported otherwise, so a default daemon is unchanged. A
        squeeze drives the same hold-to-talk / hold-to-command callbacks as ``[emg]`` (which
        one is ``[biosignal] mode_map``'s choice per squeeze strength); a double blink or jaw
        clench becomes an intent *label* that goes through the activation confirmation
        policy and the ordinary command grammar. Nothing opens until the daemon starts the
        source on its thread, and any failure here is logged and costs only this source.
        """
        bio = getattr(cfg, "biosignal", None)
        if bio is None or not bio.enabled:
            return []
        if not (bio.source or "").strip():
            log.warning("[biosignal] enabled but no source is set; biosignal stays off. "
                        "Set [biosignal] source (see `yazses biosignal doctor`).")
            return []
        try:
            import inspect

            from yazses.biosignal.cli_impl import BiosignalActivationSource, ledger_path
            from yazses.biosignal.runner import RunnerCallbacks, build_runner_from_config

            self._biosignal_lock = threading.Lock()
            self._biosignal_mode = ""
            self._biosignal_latched = False
            self._biosignal_gate_armed = False
            self._biosignal_accounting_paused = False
            data_dir = self._platform.paths.data_dir
            # The runner keeps (and periodically saves) its own activation ledger when this
            # build of it accepts a path; an older one does not, and then the adapter below
            # reaches into its pipeline at exit, as it always did.
            extra: dict[str, Any] = {}
            accepted = inspect.signature(build_runner_from_config).parameters
            persists = "ledger_path" in accepted
            if persists:
                extra["ledger_path"] = ledger_path(data_dir)
                if "autosave_seconds" in accepted:
                    extra["autosave_seconds"] = float(bio.ledger_autosave_seconds)
            # Tunables a build of the runner may take by name (the runner also reads them
            # from `[biosignal]` itself when it does not): pass what it accepts, never a
            # keyword it would reject, so an older runner still builds.
            for kwarg, value in (("watchdog_seconds", bio.watchdog_seconds),
                                 ("min_event_confidence", bio.min_event_confidence),
                                 ("calibration_max_age_days", bio.calibration_max_age_days)):
                if kwarg in accepted:
                    extra[kwarg] = float(value)
            runner = build_runner_from_config(cfg, RunnerCallbacks(
                on_mode_start=self._biosignal_mode_start,
                on_mode_end=self._biosignal_mode_end,
                on_intent=self._biosignal_intent,
                # Jaw movement while you speak is not a clench: tell the detector.
                speech_active=self._biosignal_speech_guard() if bio.speech_guard else None,
            ), **extra)
            if runner is None:
                return []
            self._biosignal_runner = runner
            # Count the session's activations twice and the false-positive record is wrong:
            # the adapter only persists when the runner does not.
            public = (callable(getattr(runner, "note_cancelled", None))
                      and bool(getattr(runner, "persists_ledger", False)))
            inner: Any = runner if public else BiosignalActivationSource(runner, data_dir)
            source = _BiosignalGuarded(inner, self._biosignal_check_gate)
            self._biosignal = source
            log.info("Biosignal activation source enabled (%s).", bio.source)
            return [source]
        except Exception:
            log.warning("Biosignal activation source init failed; continuing without.",
                        exc_info=True)
            return []

    def _biosignal_speaking(self) -> bool:
        """Is the user speaking right now? Cheap and thread-safe: one attribute read.

        The same field the tray reads, taken without the daemon lock for the reason the
        Morse ``busy`` probe gives -- `status` holds that lock while it asks the runner for
        its state, so waiting on it from the runner's thread could deadlock.
        """
        return self._state.state in _BIOSIGNAL_SPEAKING_STATES

    def _biosignal_speech_guard(self) -> Callable[[], bool]:
        """``speech_active`` for the detectors: speaking now, or only just stopped.

        The hangover (SpeechGuard's default) covers the jaw's last movements after the
        final word, which a bare state read misses once the turn flips to TRANSCRIBING.
        Without the module it is the bare state read.
        """
        try:
            from yazses.biosignal.speechguard import SpeechGuard

            return SpeechGuard([self._biosignal_speaking])
        except Exception:
            log.debug("biosignal speech guard unavailable; using the plain state", exc_info=True)
            return self._biosignal_speaking

    def _biosignal_heartbeat(self, gate) -> None:
        """Tell the global hands-free gate the source is alive, while blocks are arriving.

        A source that stops delivering ages out of the gate like a camera that goes blind
        (ADR-v2-148) and stays disarmed until Resume. The first sample also registers the
        source, which is deliberate: it is only ever asked about once it has delivered, so
        a headset that never connects cannot hold the global state at "not ready" for ever.
        A source with no intent labels is hold-only and may re-arm itself after a *stale*
        disarm (never after a pause or fault), exactly as the face switch's holds may.

        A runner blocked in one of our own callbacks counts as alive. It transcribes a squeeze's
        turn on its own thread, so no block is read meanwhile, and a source with intent labels
        would otherwise go stale and stay dead until the next `yazses handsfree resume`, after
        every long transcription. It cannot act while blocked, and when the callback returns
        the age counts again, so a device that really died goes stale then. Only sampling is
        affected: a pause or a fault still holds.
        """
        runner = self._biosignal_runner
        if runner is None:
            return
        try:
            age = runner.status().get("last_block_age_s")
        except Exception:
            return
        if self._biosignal_callbacks <= 0 and (age is None or age > _BIOSIGNAL_FRESH_S):
            return
        gate.sample(_BIOSIGNAL_SAFETY_SOURCE)
        # Called from the watcher thread, the runner's thread (via the gate check) and the
        # IPC thread (resume): the arm flag is a check-then-set, so decide who arms under
        # the lock. The gate call itself stays outside it (the gate has its own lock).
        lock = self._biosignal_lock
        with lock if lock is not None else contextlib.nullcontext():
            first = not self._biosignal_gate_armed
            self._biosignal_gate_armed = True
        if first and not tuple(getattr(runner, "vocabulary", ()) or ()):
            gate.allow_auto_rearm(_BIOSIGNAL_SAFETY_SOURCE, _BIOSIGNAL_REARM_AFTER_MS)

    @contextlib.contextmanager
    def _biosignal_runner_busy(self):
        """Mark a slow daemon callback running on the runner's thread (see the heartbeat)."""
        lock = self._biosignal_lock
        with lock if lock is not None else contextlib.nullcontext():
            self._biosignal_callbacks += 1
        try:
            yield
        finally:
            with lock if lock is not None else contextlib.nullcontext():
                self._biosignal_callbacks -= 1

    def _biosignal_check_gate(self) -> bool:
        """May the biosignal source act? False while the global hands-free state forbids it.

        True without `[handsfree_safety]`: no gate means the global state is not in play, and
        a switch must not be disabled by a state that does not exist. With it, a squeeze held
        across a pause is released here, so the microphone closes with the pause. Fails
        closed: a gate that raises is a refusal. Also the watcher's tick.
        """
        gate = self._handsfree_safety
        if gate is None:
            return True
        try:
            self._biosignal_heartbeat(gate)
            if not self._biosignal_gate_armed:
                return False
            allowed = bool(gate.gate(_BIOSIGNAL_SAFETY_SOURCE).allowed)
        except Exception:
            log.debug("biosignal: hands-free gate poll failed", exc_info=True)
            allowed = False
        if not allowed:
            self._biosignal_release_held()
        # Paused time must not accrue as exposure (it would dilute the false-positive rate
        # and the report): follow the gate, on the transition only.
        self._biosignal_set_accounting(paused=not allowed)
        return allowed

    def _biosignal_set_accounting(self, *, paused: bool) -> None:
        """Pause or resume the runner's exposure clock when the gate's verdict changes.

        Tolerant of a runner without ``pause_accounting``/``resume_accounting`` (an older
        build): then there is nothing to tell. The flag flips under the lock so the watcher
        and a caller on another thread cannot both send the same transition; the runner call
        itself is made outside it.
        """
        lock = self._biosignal_lock
        if lock is None:
            return
        with lock:
            if self._biosignal_accounting_paused == paused:
                return
            self._biosignal_accounting_paused = paused
        try:
            fn = getattr(self._biosignal_runner,
                         "pause_accounting" if paused else "resume_accounting", None)
            if callable(fn):
                fn()
        except Exception:
            log.debug("biosignal accounting %s failed", "pause" if paused else "resume",
                      exc_info=True)

    def _biosignal_release_held(self) -> None:
        """End a squeeze-started turn now (a pause arrived mid-hold) and latch until relaxed."""
        lock = self._biosignal_lock
        if lock is None:
            return
        with lock:
            held, self._biosignal_mode = self._biosignal_mode, ""
            if held:
                self._biosignal_latched = True
                self._biosignal_ending, self._biosignal_late = self._biosignal_turn, False
            turn = self._biosignal_turn
            deferred = bool(held) and self._biosignal_starting
            if deferred:
                self._biosignal_end_deferred = True
        if held and not deferred:
            log.info("Biosignal: hands-free pause during a held squeeze; releasing it.")
            self._biosignal_pause_end(turn)

    def _biosignal_pause_end(self, turn: int) -> None:
        """End the turn a pause cut short; retry if it fails after the squeeze was let go.

        A failure with the squeeze still held leaves the retry to `_biosignal_mode_end`.
        """
        lock = self._biosignal_lock
        assert lock is not None
        while True:
            try:
                with self._biosignal_runner_busy(), self._keyless_hold("biosignal"):
                    self._on_hold_end()
            except BaseException:
                with lock:
                    # A newer turn owns the state now: this end is not repeated over it.
                    current = self._biosignal_turn == turn
                    retry = current and self._biosignal_late
                    if current:
                        self._biosignal_late, self._biosignal_retrying = False, retry
                        if not retry:
                            self._biosignal_ending = None
                            self._biosignal_end_failed = self._biosignal_latched
                if not retry:
                    raise
                log.warning("Biosignal: ending the turn failed after its release; retrying.",
                            exc_info=True)
                continue
            with lock:
                if self._biosignal_turn == turn:
                    self._biosignal_ending = None
                    self._biosignal_late = self._biosignal_retrying = False
            return

    def _biosignal_note_cancelled(self) -> None:
        """A spoken undo just ran: count the switch's latest activation as a mistake."""
        try:
            fn = getattr(self._biosignal_runner, "note_cancelled", None)
            if not callable(fn):
                fn = getattr(self._biosignal, "note_cancelled", None)  # older runner
            if callable(fn):
                fn()
        except Exception:
            log.debug("biosignal note_cancelled failed", exc_info=True)

    def _biosignal_release_governor(self) -> None:
        """An explicit Resume also releases the false-positive guard's suspension, if any."""
        try:
            fn = getattr(self._biosignal_runner, "governor_release", None)
            if callable(fn):
                fn()
        except Exception:
            log.debug("biosignal governor_release failed", exc_info=True)

    def _biosignal_policy(self) -> tuple[float, float]:
        """The (confirm threshold, reject floor) a biosignal intent is judged against.

        ``[activation] confirm_threshold`` and ``reject_floor`` while ``[activation]`` is on
        and they make sense together; otherwise the built-in defaults, so an install that
        never opted in behaves as before.
        """
        from yazses.activation.confirm import DEFAULT_CONFIRM_THRESHOLD, DEFAULT_REJECT_FLOOR

        act = getattr(self._config, "activation", None)
        if act is not None and act.enabled:
            threshold, floor = float(act.confirm_threshold), float(act.reject_floor)
            if 0.0 <= floor <= threshold <= 1.0:
                return threshold, floor
            log.warning("[activation] reject_floor %s / confirm_threshold %s are not "
                        "0 <= floor <= threshold <= 1; using %s / %s for biosignal intents.",
                        floor, threshold, DEFAULT_REJECT_FLOOR, DEFAULT_CONFIRM_THRESHOLD)
        return DEFAULT_CONFIRM_THRESHOLD, DEFAULT_REJECT_FLOOR

    def _biosignal_mode_start(self, mode: str) -> None:
        """A squeeze began (or changed strength): start the dictation the map names.

        ``mode`` is ``command`` or ``full_text``; anything else is refused with a warning
        rather than absorbed into the other branch (the failure `[emg] mode` once had). A
        squeeze that gets harder while held upgrades the running turn to a command in place;
        one that gets lighter keeps the command, so a wobble never splits a turn in two.
        Refused while the global hands-free state is paused, and the squeeze is then latched
        out until it is let go, so a Resume mid-squeeze does not start a turn from it.
        """
        mode = (mode or "").strip().lower()
        if mode not in ("command", "full_text"):
            log.warning("[biosignal] mode_map names %r, which is not a mode; squeeze ignored. "
                        "Valid values: command | full_text.", mode)
            return
        lock = self._biosignal_lock
        assert lock is not None
        if not self._biosignal_check_gate():
            with lock:
                self._biosignal_latched = True
            log.info("Biosignal squeeze ignored: hands-free input is paused.")
            return
        with lock:
            if self._biosignal_retrying:
                self._biosignal_latched = True  # ignored until the signal relaxes
            if self._biosignal_latched:
                return
            held = self._biosignal_mode
            if held:
                if (mode == "command" and held != "command"
                        and not self._hold_owner().was_refused("biosignal")):
                    self._biosignal_mode = "command"
                    self._command_mode = True
                return
            self._biosignal_mode = mode
            self._biosignal_turn += 1
            turn = self._biosignal_turn
            self._biosignal_ending, self._biosignal_late = None, False
            self._biosignal_end_failed = False
            self._biosignal_starting = True
            self._biosignal_end_deferred = False
        # Race: from here the watcher (gate pause) or `_biosignal_mode_end` may clear
        # `_biosignal_mode` before the start below has run. An end then would be a no-op and
        # the start would open a turn nobody owns (a microphone left open); an end that
        # overlapped the start would race a second one over the same recording. So an end
        # arriving during the start only leaves a note, and this thread ends the turn once,
        # after the start has returned.
        try:
            # Busy, like the end: the start may wait for a capped take still being
            # transcribed (#1020), and a runner blocked here must not age out of the gate.
            with self._biosignal_runner_busy(), self._keyless_hold("biosignal"):
                if mode == "command":
                    self._on_command_hold_start(0)
                else:
                    self._on_hold_start(0)
        finally:
            with lock:
                self._biosignal_starting = False
                deferred, self._biosignal_end_deferred = self._biosignal_end_deferred, False
                paused = self._biosignal_ending == turn
            if deferred and paused:
                self._biosignal_pause_end(turn)
            elif deferred:
                with self._biosignal_runner_busy(), self._keyless_hold("biosignal"):
                    self._on_hold_end()
        # A pause that landed between the gate check above and the start: do not wait for
        # the next watcher tick (up to 100 ms) to close the microphone.
        self._biosignal_check_gate()

    def _biosignal_mode_end(self) -> None:
        """The squeeze ended (released, or the runner's watchdog gave up on the device)."""
        lock = self._biosignal_lock
        if lock is None:
            return
        with lock:
            held, self._biosignal_mode = self._biosignal_mode, ""
            self._biosignal_latched = False
            failed, self._biosignal_end_failed = self._biosignal_end_failed, False
            if not (held or failed) and self._biosignal_ending is not None:
                self._biosignal_late = True  # the pause's end is still running
            deferred = bool(held) and self._biosignal_starting
            if deferred:
                self._biosignal_end_deferred = True
        if (held or failed) and not deferred:
            with self._biosignal_runner_busy(), self._keyless_hold("biosignal"):
                self._on_hold_end()  # consumes `_command_mode` when the turn was a command

    def _biosignal_intent(self, intent) -> None:
        """A blink/clench label: validate, classify, gate on confidence x consequence, act.

        The path a Gesture Chord's or a Mouth-Sound Switch's command takes. Fails closed: a
        decision that needs a confirmation is refused (no prompt UI here yet), so a low-
        confidence press does nothing rather than something. Ignored while a dictation turn
        is being recorded, when a blink is part of speaking, and while hands-free input is
        paused. The thresholds are ``[activation]``'s (see :meth:`_biosignal_policy`).
        """
        source = self._biosignal
        if source is None or self._state.state is TrayState.RECORDING:
            return
        if not self._biosignal_check_gate():
            log.info("Biosignal intent %r ignored: hands-free input is paused.", intent.label)
            return
        try:
            from yazses.activation.pipeline import handle_intent

            threshold, floor = self._biosignal_policy()
            with self._biosignal_runner_busy():
                outcome = handle_intent(
                    intent, source.vocabulary,
                    classify=self._gesture_classify, dispatch=self._gesture_dispatch,
                    threshold=threshold, floor=floor,
                )
            log.info("Biosignal intent %r -> %s", intent.label,
                     "done" if outcome.executed else "not run")
        except Exception:
            log.warning("Biosignal intent %r raised; ignored.", intent.label, exc_info=True)

    def _build_face_gesture_source(self, cfg) -> list:
        """The webcam face-gesture switch, or an empty list (#102).

        The third activation source through the ADR-v2-129 seam, after the command
        key and EMG, and the only one that needs no hardware the laptop does not
        already have. `[facegesture] mode` picks which pair of callbacks a held
        gesture drives, exactly as `[emg] mode` does — `full_text` is the default
        here rather than `command`, because a face gesture is the *replacement* for
        the hotkey for someone who cannot press one, where a squeeze is usually a
        second input alongside a keyboard.

        Built only when `[facegesture] enabled`; a missing opencv/mediapipe makes
        the backend's run() a logged no-op, and any init failure is caught, so this
        can never break startup.
        """
        if not getattr(cfg, "facegesture", None) or not cfg.facegesture.enabled:
            return []

        mode = (cfg.facegesture.mode or "").strip().lower()
        if mode not in ("command", "full_text"):
            log.warning("[facegesture] mode = %r is not a mode; using 'full_text'. "
                        "Valid values: command | full_text.", mode)
            mode = "full_text"
        # Switch flavours (#1020): a face holds no keyboard key, so a hold capped at
        # max_record_seconds is typed at once rather than on a release that may never come.
        if mode == "command":
            start, end = self._on_switch_command_hold_start, self._on_switch_command_hold_end
        else:
            start, end = self._on_switch_hold_start, self._on_switch_hold_end

        try:
            from yazses.facegesture.backend import FaceGestureBackend
            from yazses.facegesture.switches import SwitchAction

            baselines = None
            levels = None
            if cfg.facegesture.use_baseline or cfg.facegesture.use_active_levels:
                # Read only when asked for: an install that never opted in touches no file.
                from yazses.facegesture.calibration import baseline_path, load_baselines

                baselines = load_baselines(baseline_path(self._platform.paths.data_dir))
            if cfg.facegesture.use_active_levels:
                from yazses.facegesture.levels import levels_path, load_levels

                levels = load_levels(levels_path(self._platform.paths.data_dir))
            # The abstract actions this daemon actually implements, for the switch mapper
            # (ADR-v2-147). `start`/`end` above are the legacy single-gesture binding; both
            # hold flavours are offered so `[[facegesture.switches]]` can use either whatever
            # `mode` says. select / confirm / cancel are wired below to the Head-Pointer's
            # click and to the pending-confirmation slot (facegesture/actions.py).
            from yazses.facegesture.actions import SwitchOutcomeLog

            self._switch_outcomes = SwitchOutcomeLog()
            actions = {
                "hold_to_talk": SwitchAction(
                    press=lambda: self._on_switch_hold_start(0),
                    release=lambda: self._on_switch_hold_end(),
                ),
                "hold_to_command": SwitchAction(
                    press=lambda: self._on_switch_command_hold_start(0),
                    release=lambda: self._on_switch_command_hold_end(),
                ),
            }
            actions["select"] = SwitchAction(press=self._switch_select)
            actions["confirm"] = SwitchAction(press=self._switch_confirm)
            actions["cancel"] = SwitchAction(press=self._switch_cancel)
            # The global hands-free pause/kill state (ADR-v2-148), built by
            # `_build_handsfree_safety` only while `[handsfree_safety]` is on. Absent means
            # "no gate", never "a gate that is closed": a face switch must not be disabled by a
            # state that does not exist. When present, a gesture can pause it, and is
            # suppressed by it.
            safety = getattr(self, "_handsfree_safety", None)
            # `pause_pointer` does the most it can in every configuration: with the global
            # gate it pauses every source; with the gate off it pauses a running Head-Pointer
            # alone, as a chord's `pause_pointer` (gesture/runtime.py) does; with neither it
            # runs `handsfree pause`, which then stops this face switch itself, gaze and the
            # microphone inputs (#1017). So it is always wired: the face switch it is bound on
            # is always something to pause. `handsfree/panel.py` `wired_switch_actions` says
            # the same.
            pointer = getattr(self, "_headpointer", None)
            if safety is not None:
                actions["pause_pointer"] = SwitchAction(
                    press=lambda: safety.pause("face switch")
                )
            elif pointer is not None and bool(getattr(pointer, "active", False)):
                actions["pause_pointer"] = SwitchAction(
                    press=lambda: self._switch_pause_pointer(pointer)
                )
            else:
                actions["pause_pointer"] = SwitchAction(press=self._switch_pause_all)
            # ADR-v2-145: lease the shared camera when sharing is correct (a source exists
            # and both sections name the same device); otherwise exactly the own-capture
            # path the backend has always run. Taking the lease opens nothing -- the
            # backend's run() starts it, so a built-but-never-started source stays dark.
            from yazses.facegesture.shared import shared_source_for_facegesture

            perception = getattr(self, "_perception", None)
            choice = shared_source_for_facegesture(cfg.facegesture, cfg.perception, perception)
            if perception is not None and choice.source is None:
                log.info("Face-gesture switch keeps its own camera -- %s.", choice.reason)
            lease = None
            failure_reason = None
            if choice.source is not None and perception is not None:
                shared = perception
                lease = shared.consumer("facegesture")
                failure_reason = lambda: shared.status().failure_reason  # noqa: E731
            source = FaceGestureBackend(
                cfg.facegesture, start, end,
                baselines=baselines, levels=levels, actions=actions, safety=safety,
                on_freeze=self._switch_freeze,
                perception=lease, failure_reason=failure_reason,
            )
            if safety is not None:
                from yazses.facegesture.switches import (
                    REARM_AFTER_MS,
                    SAFETY_SOURCE,
                    rearms_on_face_return,
                )

                if rearms_on_face_return(source.bound_actions):
                    # Hold-only: looking away and back must not leave dictation disarmed
                    # (ADR-v2-148 amendment, handsfree/safety.py). Pause still needs Resume.
                    safety.allow_auto_rearm(SAFETY_SOURCE, REARM_AFTER_MS)
            self._switch_bound = frozenset(source.bound_actions)
            self._face_on_shared_source = lease is not None
        except Exception:
            log.warning("Face-gesture activation source init failed; continuing "
                        "without.", exc_info=True)
            return []
        log.info("Face-gesture activation source enabled (%s, %s mode).",
                 cfg.facegesture.gesture, mode)
        return [source]

    # ---- Face-switch select / confirm / cancel (facegesture/actions.py) --------------
    #
    # Thin glue only: the decisions (may it click? is anything pending? is it too soon?) are
    # in the pure module and tested there. These supply the two effects it is handed -- the
    # Head-Pointer's click and the pending-confirmation slot -- and record what happened so
    # `yazses facegesture status` can say why a gesture did nothing. They run on the camera
    # thread and must never raise into it.

    def _record_switch_outcome(self, outcome) -> None:
        log.info("Face switch %s", outcome.line)
        outcomes = self._switch_outcomes
        if outcomes is not None:
            outcomes.record(outcome)

    def _switch_select(self) -> None:
        """``select``: one left click at the current pointer, if the Head-Pointer allows it."""
        from yazses.facegesture.actions import SWITCH_CLUTCH_SOURCE, perform_select

        runtime = self._headpointer
        limiter = self._switch_limiter()

        def commit_click(policy):
            if runtime is None:
                from yazses.headpointer.controller import ClickResult

                return ClickResult(False, "the Head-Pointer is not available")
            return runtime.commit_click(policy, own_clutches=(SWITCH_CLUTCH_SOURCE,))

        self._record_switch_outcome(perform_select(commit_click, limiter))

    @staticmethod
    def _switch_pause_pointer(pointer) -> None:
        """``pause_pointer`` with the global stop off: pause the Head-Pointer only.

        The reply names the scope in the log, so nobody reads "paused" as "every hands-free
        input stopped" -- the face switch itself keeps running (the same distinction
        `handsfree pause` draws). Resumed by `yazses headpointer resume` or `handsfree resume`.
        """
        reply = pointer.command("pause")
        if reply.get("ok"):
            log.info("Face switch pause_pointer: paused the Head-Pointer only "
                     "(the global stop is off).")
        else:
            log.info("Face switch pause_pointer: the Head-Pointer did not pause (%s).",
                     reply.get("reason") or "no reason given")

    def _switch_pause_all(self) -> None:
        """``pause_pointer`` with the global stop off and no running Head-Pointer (#1017).

        Runs ``handsfree pause``, which stops this face switch too, with gaze and the
        microphone inputs; ``handsfree resume`` (Settings → Hands-free, the CLI) undoes it.
        On a thread of its own: the press arrives on the camera thread, and the pause waits
        for that thread to let go of the camera. Never raises into the camera thread.
        """

        def _pause() -> None:
            try:
                reply = self._handle_handsfree(Request("handsfree", {"action": "pause"}))
            except Exception:
                log.exception("Face switch pause_pointer: the pause raised")
                return
            if reply.get("ok"):
                scope = reply.get("scope")
                log.info("Face switch pause_pointer: paused %s (the global stop is off).",
                         ", ".join(str(s) for s in scope) if isinstance(scope, list) else "")
            else:
                log.info("Face switch pause_pointer: did not pause (%s).",
                         reply.get("reason") or "no reason given")

        threading.Thread(target=_pause, name="switch-pause", daemon=True).start()

    def _switch_limiter(self):
        limiter = getattr(self, "_switch_select_limiter", None)
        if limiter is None:
            from yazses.facegesture.actions import SelectLimiter

            limiter = self._switch_select_limiter = SelectLimiter()
        return limiter

    def _switch_freeze(self, frozen: bool) -> None:
        """Hold the Head-Pointer still while a commit gesture is down (ADR-v2-147)."""
        from yazses.facegesture.actions import SWITCH_CLUTCH_SOURCE

        runtime = self._headpointer
        if runtime is not None and runtime.active:
            runtime.command("clutch", {"source": SWITCH_CLUTCH_SOURCE, "active": bool(frozen)})

    def _switch_confirm(self) -> None:
        from yazses.facegesture.actions import resolve_confirmation

        self._record_switch_outcome(
            resolve_confirmation("confirm", self._cmdsafety, self._switch_release_held)
        )

    def _switch_cancel(self) -> None:
        from yazses.facegesture.actions import resolve_confirmation

        def dropped() -> None:
            message = self._held_cancelled_message()
            self._cmdsafety_intent = None
            self._notify_cmdsafety(message)

        self._record_switch_outcome(
            resolve_confirmation(
                "cancel", self._cmdsafety, lambda _held: None, on_cancel=dropped
            )
        )

    def _switch_release_held(self, held: object) -> None:
        """Do with a switch-confirmed held item what the spoken "confirm" does with it."""
        text = str(held)
        dictated = text == getattr(self, "_cmdsafety_dictated", None)
        self._cmdsafety_dictated = None
        if (
            dictated
            and self._config.staged.enabled
            and getattr(self, "_cmdsafety_intent", None) is None
        ):
            # Staged mode: dictation types only on a commit, confirmed or not. The
            # commit asks the target and password-field checks.
            event: dict = {}
            self._stage_or_commit(text, event, confirmed=True)
            if event.get("staged_action") == "stage":
                self._notify_staged("Confirmed and staged; commit to type it.")
            return
        self._notify_cmdsafety(self._held_confirmed_message())
        if self._cmdsafety_dispatch_held():
            return  # a held COMMAND: re-dispatched with its Return
        self._recheck_input_block()  # the window may have changed since it was held
        with self._lock:
            target_ok = self._state.target_ok
        if (
            self._config.injection.target_guard != "off"
            and target_ok is False
            and self._handle_no_target(text)
        ):
            return
        if self._config.fieldaware.enabled:
            # No hold preceded this: ask which field is focused now, not at the last one.
            role = self._current_field_role() if self._field_detector() else None
            shaped = self._fieldaware_shape(text, {}, role)
            if shaped is None:
                return
            text = shaped
        if dictated:
            text = self._as_suggestion(text, {})
        self._forget_typed_text()
        self._active_injector().inject(text)
        if dictated:
            self._record_typed(text)

    def _contour_gesture(self, audio, sample_rate: int, transcript: str | None,
                         event: dict) -> bool:
        """Pitch-Contour Gestures (ADR-v2-103): True when a hummed burst ran its command.

        False, with nothing imported or touched, while `[contour]` is off -- the caller then
        carries on exactly as before -- and for any burst that is not a recognised hum.
        ``transcript`` is None only before decoding, after a positive "no speech" finding
        (see `contour/wiring.py`). Never raises: a failure means the burst is treated as before.
        """
        if not self._config.contour.enabled:
            return False
        try:
            from yazses.contour.wiring import run_hum_gesture, scratch_last_burst
            from yazses.facegesture.actions import resolve_confirmation

            # The voice stop word outranks every handler (ADR-v2-148), even if the user
            # chose a hum spelling for it.
            phrase = self._config.handsfree_safety.stop_phrase
            if transcript and phrase:
                from yazses.handsfree.stopword import matches

                if matches(transcript, phrase):
                    return False

            def dropped() -> None:
                message = self._held_cancelled_message()
                self._cmdsafety_intent = None
                self._notify_cmdsafety(message)

            def undo() -> str:
                if not self._config.revise.enabled:
                    return "not applied: [revise] is off"
                if self._fieldaware_refuses({}, self._current_field_role()):
                    return "not applied: the focused field does not take dictation"
                last = self._ledger.last_text()
                try:
                    outcome = scratch_last_burst(self._ledger, self._active_injector(),
                                                 target_ok=self._state.target_ok)
                except PartialEraseError as exc:
                    return self._erase_uncertain(exc)
                if self._state.target_ok is not False and last:
                    self._sendto_last_burst = ""  # retracted: not for "send to"
                    if self._timeline is not None:
                        self._timeline.replace_last(last, "")
                return outcome

            def said(outcome) -> str:
                return f"{outcome.result} ({outcome.reason})" if outcome.reason else outcome.result

            ran = run_hum_gesture(audio, sample_rate, transcript, {
                "confirm": lambda: said(resolve_confirmation(
                    "confirm", self._cmdsafety, self._switch_release_held)),
                "cancel": lambda: said(resolve_confirmation(
                    "cancel", self._cmdsafety, lambda _held: None, on_cancel=dropped)),
                "undo": undo,
            })
        except Exception:
            log.debug("Contour gesture check failed; treating the burst as before.",
                      exc_info=True)
            return False
        if ran is None:
            return False
        command, outcome = ran
        event["intent_type"] = "contour"
        event["contour_command"] = command
        # The outcome names what happened, never what was said (ADR-011).
        log.info("Contour hum %s: %s.", command, outcome)
        return True

    def _facegesture_payload(self) -> dict[str, object] | None:
        """`facegesture` IPC status: which switch actions are bound and what each last did."""
        outcomes = self._switch_outcomes
        if outcomes is None:
            return None
        return {"actions": outcomes.snapshot(self._switch_bound)}

    def _handle_facegesture(self, request: Request) -> dict[str, object]:
        """IPC: `status` for the face switch's select / confirm / cancel outcomes."""
        action = str(request.params.get("action", "status"))
        if action != "status":
            return {"ok": False, "reason": f"unknown action {action!r}"}
        try:
            payload = self._facegesture_payload()
        except Exception as exc:  # pragma: no cover - defensive
            log.exception("facegesture status raised")
            return {"ok": False, "reason": f"failed: {type(exc).__name__}"}
        if payload is None:
            config = getattr(self, "_config", None)
            if bool(getattr(getattr(config, "facegesture", None), "enabled", False)):
                # Enabled and not built is a different fact from off: telling a user whose
                # switch is already on to enable it sent them in a circle. The daemon built
                # nothing -- a missing dependency or no camera -- and `doctor` names which.
                reason = (
                    "`[facegesture]` is on, but the daemon did not construct the face switch "
                    "at start-up (a missing dependency or no camera) -- run `yazses doctor`"
                )
            else:
                reason = "the face switch is not running (`yazses features enable facegesture`)"
            return {"ok": True, "active": False, "reason": reason}
        return {"ok": True, "active": True, **payload}

    # ---- Camera on/off switch (perception/switch.py, #922 / #924) --------------------

    @property
    def _camera_switch(self) -> CameraSwitch:
        if self._camera_switch_obj is None:
            from yazses.perception.switch import CameraSwitch

            self._camera_switch_obj = CameraSwitch()
        return self._camera_switch_obj

    @_camera_switch.setter
    def _camera_switch(self, value: CameraSwitch) -> None:
        self._camera_switch_obj = value

    def _camera_enumerator(self) -> Any:
        if self._camera_enumerator_fn is None:
            from yazses.perception.devices import default_enumerator

            self._camera_enumerator_fn = default_enumerator()
        return self._camera_enumerator_fn()

    def _camera_listing(self) -> Any:
        """The cameras listed without opening any, or None where that cannot be done."""
        fn = getattr(self, "_camera_listing_fn", None)
        if fn is None:
            from yazses.perception.devices import list_without_opening

            fn = list_without_opening
        return fn()

    def _resolve_saved_camera(self, cfg) -> SavedCamera | None:
        """Point the camera features at the saved camera, wherever it is now (#924).

        None, with nothing imported or read, unless `[camera] device` is set and a camera
        feature is on. Never opens a camera and never raises: dictation does not need one.
        """
        try:
            if not cfg.camera.device.strip() or not (
                cfg.gaze.enabled or cfg.facegesture.enabled or cfg.perception.enabled
                or cfg.headpointer.enabled or cfg.gesture.enabled
            ):
                return None
            from yazses.perception.saved import use_saved_camera

            saved = use_saved_camera(cfg, self._camera_listing)
            if saved is None:
                return None
            if saved.note():
                log.warning("%s", saved.note())
            elif not saved.found:
                log.info("The saved camera cannot be looked up on this system without "
                         "opening cameras; using camera index %d.", saved.index)
            elif saved.index != saved.configured_index:
                log.info("The saved camera %r is now camera index %d (saved as %d).",
                         saved.name, saved.index, saved.configured_index)
            return saved
        except Exception:
            log.warning("The saved camera could not be looked up; the configured camera "
                        "index applies.", exc_info=True)
            return None

    def _register_camera_consumers(self) -> None:
        """Tell the camera switch who owns a device. Never raises; dictation is not in here."""
        try:
            perception = getattr(self, "_perception", None)
            saved = getattr(self, "_saved_camera", None)
            owned = (
                perception is not None or getattr(self, "_gaze_targeter", None) is not None
                or any(hasattr(src, "pause_camera") for src in self._extra_activations)
            )
            if not owned and saved is None and not getattr(
                self, "_gaze_camera_start_note", ""
            ):
                return  # no camera owner: nothing to switch, nothing to import
            from yazses.perception.devices import default_enumerator  # noqa: F401
            from yazses.perception.source import SourceState
            from yazses.perception.switch import CameraConsumer

            switch = self._camera_switch
            shared_index: list[int] = []
            if perception is not None:
                shared_index.append(self._config.perception.camera_index)
                self._shared_camera_index = shared_index  # follows `camera use`

                def _set_shared_index(index: int, src=perception) -> None:
                    src.set_camera_index(index)
                    shared_index[0] = index

                def _shared_holders(src=perception) -> tuple[str, ...]:
                    status = src.status()
                    if src.suspended or status.state not in (
                        SourceState.RUNNING, SourceState.STARTING
                    ):
                        return ()
                    return tuple(status.consumers)

                def _shared_failure(src=perception) -> str:
                    return "" if src.suspended else str(src.status().failure_reason)

                switch.register(CameraConsumer(
                    name="shared camera",
                    pause=perception.suspend,
                    resume=perception.resume,
                    holders=_shared_holders,
                    failure=_shared_failure,
                    set_index=_set_shared_index,
                    camera_index=lambda: shared_index[0],
                ))
            owners: list[tuple[str, Any]] = [
                ("facegesture", src) for src in self._extra_activations
                if hasattr(src, "pause_camera")
            ]
            if getattr(self, "_gaze_targeter", None) is not None:
                owners.append(("gaze", self._gaze_targeter))
            def _own_holders(name: str, owner: Any) -> Callable[[], tuple[str, ...]]:
                return lambda: (name,) if owner.camera_held else ()

            def _own_failure(owner: Any) -> Callable[[], str]:
                return lambda: str(owner.camera_failure)

            def _own_index(owner: Any) -> Callable[[], int | None]:
                return lambda: getattr(owner, "camera_index", None)

            for name, owner in owners:
                consumer = CameraConsumer(
                    name=name,
                    pause=owner.pause_camera,
                    resume=owner.resume_camera,
                    holders=_own_holders(name, owner),
                    failure=_own_failure(owner),
                    set_index=getattr(owner, "set_camera_index", None),
                    camera_index=_own_index(owner),
                )
                switch.register(consumer)
                # An owner that reopens by itself (the face switch's idle probe, #922)
                # gets the camera looked up first, like every other reopen.
                probes = getattr(owner, "set_before_probe", None)
                if probes is not None:
                    probes(functools.partial(switch.prepare_probe, consumer))
            if owners:
                # `camera status` says why `camera on` leaves an input closed (#1017).
                switch.add_note(functools.partial(_handsfree_camera_note, switch))
            self._describe_cameras(switch, saved)
            if owned:
                self._start_cover_watch(switch, perception, shared_index)
        except Exception:
            log.warning("Camera switch registration failed; `yazses camera` will report "
                        "nothing to switch.", exc_info=True)

    def _describe_cameras(self, switch: CameraSwitch, saved: SavedCamera | None) -> None:
        """Put what `camera status` and the tray should say about the cameras (#924)."""
        if saved is not None and (saved.found or saved.note()):
            switch.describe_start(
                {"index": saved.index, "name": saved.name,
                 "saved" if saved.found else "fallback": True},
                saved.note(),
            )
        if saved is not None and saved.problem != "unchecked":
            self._wanted_camera = ("", True)
        switch.add_note(lambda: getattr(self, "_camera_missing_note", ""))
        binding = getattr(self, "_gaze_camera", None)
        if binding is not None:
            switch.add_note(binding.note)
        start_note = getattr(self, "_gaze_camera_start_note", "")
        if start_note:
            switch.add_note(lambda: start_note)
        switch.set_before_open(
            self._camera_before_open,
            probe=functools.partial(self._camera_before_open, probe=True),
        )

    def _camera_before_open(
        self, current: int | None, may_move: bool, *, probe: bool = False
    ) -> tuple[int, dict[str, object] | None] | None:
        """Re-establish which camera is which before any owner (re)opens one (#924).

        The switch calls this inside its transition on ``on``, the tray's Retry, the reopen
        after ``use``, an uncover and, with *probe*, before the face switch's idle probe
        (#922). It reads the listing that opens nothing; follows the wanted camera (saved,
        or chosen with ``use``) to its index now; and re-selects the gaze camera, so the
        calibration is judged against the camera about to be opened, not the one that was
        there when the daemon started. Without a listing (macOS, Windows, the BSDs) nothing
        moves and the index decides, as before. A probe comes every few seconds, so it does
        not repeat a warning or renew the gaze token while nothing differs.
        """
        binding = getattr(self, "_gaze_camera", None)
        wanted = getattr(self, "_wanted_camera", None)
        if binding is None and wanted is None:
            return None  # nothing tied to a camera: read nothing
        from yazses.gaze.camera_binding import camera_ref
        from yazses.perception.saved import camera_key

        try:
            devices = self._camera_listing()
        except Exception:
            log.debug("camera listing failed before a reopen", exc_info=True)
            devices = None
        index = binding.index if binding is not None else current
        if index is None:
            return None
        moved: tuple[int, dict[str, object] | None] | None = None
        if may_move and wanted is not None and devices is not None:
            listed = list(devices)
            key, is_saved = wanted
            if key:
                found = next((d for d in listed if camera_key(d, listed) == key), None)
            else:
                found = self._find_saved_camera(listed)
            if found is not None:
                self._camera_missing_note = ""
                if found.index != index:
                    log.info("Camera %r is now camera index %d (was %d); following it.",
                             found.name, found.index, index)
                    index = found.index
                active: dict[str, object] = {"index": index, "name": found.name}
                if is_saved:
                    active["saved"] = True
                moved = (index, active)
            else:
                here = next((d for d in listed if d.index == index), None)
                which = "saved" if is_saved else "chosen"
                using = f"camera index {index}" + (f" ({here.name})" if here else "")
                note = (
                    f"The {which} camera is not connected; {using} is set instead. "
                    "See: yazses camera list"
                )
                repeated = probe and note == getattr(self, "_camera_missing_note", "")
                self._camera_missing_note = note
                log.log(logging.DEBUG if repeated else logging.WARNING, "%s", note)
                active = {"index": index, "name": "" if here is None else here.name}
                if is_saved:
                    active["fallback"] = True
                moved = (index, active)
        if binding is not None:
            self._select_gaze_camera(binding, camera_ref(index, devices), only_changes=probe)
            targeter = getattr(self, "_gaze_targeter", None)
            if targeter is not None and not binding.matches():
                # A handle on a pulled camera reports nothing until it is read; dropping it
                # here lets this reopen say whether there is a camera at all.
                targeter.release_unmatched_camera()
        return moved

    def _find_saved_camera(self, listed: list[Any]) -> Any:
        """`[camera] device` in *listed*, or None when it is missing or ambiguous."""
        from yazses.perception.saved import resolve_saved_camera

        saved = resolve_saved_camera(self._config, lambda: listed)
        if saved is None or not saved.found:
            return None
        return saved.device_at(saved.index)

    @staticmethod
    def _select_gaze_camera(
        binding: CameraBinding, live: CameraRef, *, only_changes: bool = False
    ) -> None:
        was = binding.matches()
        if not binding.select(live, only_changes=only_changes):
            if not was:
                return  # already paused and said so
            log.warning(
                "Look-to-pane paused: the live camera is another camera than the one gaze "
                "was calibrated on. Dictation stays on the focused window until you "
                "switch back; the stored calibration is not changed."
            )
        elif not was:
            log.info("Look-to-pane resumed: back on the calibrated camera.")

    def _camera_identity(self, index: int) -> str | None:
        """Who is listed at camera *index* now, opening nothing; None where not told (#924)."""
        from yazses.gaze.camera_binding import listed_camera

        return listed_camera(index, self._camera_listing).key

    def _start_cover_watch(
        self, switch: CameraSwitch, perception: Any, shared_index: list[int]
    ) -> None:
        """Watch for a covered camera (#923). Off unless `[camera] cover_detection`."""
        config = getattr(self, "_config", None)
        if config is None or not config.camera.cover_detection:
            return
        try:
            from yazses.perception.camera import probe_camera_cover
            from yazses.perception.coverwatch import CoverWatch

            privacy_signal = None
            factory = getattr(self._platform, "camera_cover_factory", None)
            if factory is not None:
                privacy_signal = factory().covered
            switch.set_identity(self._camera_identity)  # a cover stays with its camera
            watch = CoverWatch(switch, probe=probe_camera_cover, signal=privacy_signal)
            if perception is not None:
                perception.set_frame_observer(
                    lambda frame: watch.observe(shared_index[0], frame)
                )
            for source in self._extra_activations:
                observe_with = getattr(source, "set_frame_observer", None)
                if observe_with is not None:
                    observe_with(watch.observe)
            # Gaze on its own capture reads once per hold; the shared source is above.
            observe_with = getattr(
                getattr(self, "_gaze_targeter", None), "set_frame_observer", None
            )
            if observe_with is not None:
                observe_with(watch.observe_sparse, watch.discard_sparse)
            watch.start()
            self._cover_watch = watch
            log.info("Covered-camera detection is on.")
        except Exception:
            log.warning("Covered-camera detection could not start; camera features run "
                        "without it.", exc_info=True)

    def _camera_status_payload(self) -> dict[str, object] | None:
        """The camera switch as a status block, or None -- a status read never fails on it."""
        if self._camera_switch_obj is None:
            return None
        try:
            return self._camera_switch.status().as_payload()
        except Exception:  # pragma: no cover - defensive
            log.debug("camera status unavailable", exc_info=True)
            return None

    def _handle_camera(self, request: Request) -> dict[str, object]:
        """IPC: `status` / `on` / `off` / `list` / `use` for every camera feature at once."""
        action = str(request.params.get("action", "status"))
        if action not in ("status", "on", "off", "list", "use"):
            return {"ok": False, "reason": f"unknown action {action!r}"}
        try:
            from yazses.perception.devices import resolve_camera

            switch = self._camera_switch
            if action == "list":
                devices = self._camera_enumerator()
                return {"ok": True, "devices": [dev.as_payload() for dev in devices],
                        **switch.status().as_payload()}
            if action == "use":
                target = str(request.params.get("target", ""))
                devices = self._camera_enumerator()
                found = resolve_camera(devices, target)
                if found.device is None:
                    return {"ok": False, "reason": found.message(), "problem": found.problem,
                            "devices": [dev.as_payload() for dev in found.candidates]}
                from yazses.gaze.camera_binding import camera_ref

                binding = getattr(self, "_gaze_camera", None)
                live = camera_ref(found.device.index, devices)
                saved = getattr(self, "_saved_camera", None)
                saved_key = None
                if saved is not None and saved.found:
                    saved_key = camera_ref(saved.index, saved.devices).key

                def on_swap() -> None:
                    # The chosen camera is the one followed from now on (#924).
                    if live.key is not None and live.key == saved_key:
                        self._wanted_camera = ("", True)
                    else:
                        self._wanted_camera = None if live.key is None else (live.key, False)
                    self._camera_missing_note = ""
                    if binding is not None:
                        self._select_gaze_camera(binding, live)

                switch.use_camera(found.device.index, found.device.name, on_swap)
                return {"ok": True, **switch.status().as_payload()}
            if action == "on":
                switch.set(True)
            elif action == "off":
                switch.set(False)
            return {"ok": True, **switch.status().as_payload()}
        except Exception as exc:  # pragma: no cover - defensive
            log.exception("camera %s raised", action)
            return {"ok": False, "reason": f"failed: {type(exc).__name__}"}

    def _build_slm_router(self, cfg):
        """Tier 2 SLM intent router, or None (#164).

        `commands/grammar.py::classify` has taken an `slm_router` parameter since
        v0.4.0 and no caller ever passed one, so `[commands] slm_model_path` and
        `slm_confidence_threshold` were documented settings that did nothing —
        Tier 2 could not run however they were set. `yazses tune` even wrote
        `few_shots.toml` for it, which nothing then read.

        Off unless a model path is configured, and `SLMRouter` disables itself
        when the file is absent or llama-cpp-python is not installed, so an
        unreachable model degrades to Tier-1-only rather than failing a burst.
        Constructed once here rather than per utterance: loading a GGUF on the
        hot path would add seconds to the first command after every hold.
        """
        # Plain attribute reads, not getattr(): `CommandsConfig` guarantees both
        # fields and `configcheck` fills them, so the defensive form buys nothing —
        # and `scripts/config_status.py` finds a key's readers by walking the AST for
        # attribute access, so a getattr with a string literal reads as *unread* and
        # leaves the key marked "⚠️ inert" in the generated reference.
        path = (cfg.commands.slm_model_path or "").strip()
        if not path:
            return None
        try:
            from yazses.commands.slm_router import SLMRouter
            from yazses.learning.analysis import load_few_shots

            # Few-shot lines mined by `yazses tune` from the local corpus. Best
            # effort: a missing or malformed file must not cost the user Tier 2.
            def _examples() -> list[str]:
                try:
                    return load_few_shots(self._platform.paths.data_dir / "few_shots.toml")
                except Exception:
                    log.debug("few_shots.toml unreadable; continuing without", exc_info=True)
                    return []

            examples = _examples()
            router = SLMRouter(
                path,
                threshold=cfg.commands.slm_confidence_threshold,
                extra_examples=examples,
            )
            if not getattr(router, "_enabled", False):
                # SLMRouter reports its own reason at debug level and then answers
                # None forever. Say so once at info, because a configured model
                # that silently never runs is the state this whole change exists
                # to end.
                log.info("Tier 2 SLM router configured (%s) but inactive — the "
                         "model file or llama-cpp-python is missing.", path)
                return None
            # Read again per inference, so a deleted file stops being used at once.
            router.examples_loader = _examples
            log.info("Tier 2 SLM intent router active (%s, %d tuned examples).",
                     path, len(examples))
            return router
        except Exception:
            log.warning("SLM router init failed; continuing with Tier 1 only.",
                        exc_info=True)
            return None

    def _build_command_profiles(self, cfg: Config) -> ProfileRegistry | None:
        """Editor command profiles (`commands/profiles.py`), or None -- the default.

        `load_profiles` existed with a test and no caller, and `dispatch.py` carried a
        comment pointing at it, so `[commands] profile` was a documented setting that
        changed no key a command sent. Off unless `[commands] editor_profiles`, so a
        default install dispatches exactly as it always has.

        With `profile = "auto"` the choice follows the focused application, read at
        dispatch time through `_focused_app_class` -- the platform's provider on macOS
        and Windows, the text-target guard's detector on Linux
        (`_build_focused_app_source`). A pinned profile needs no lookup and builds none.
        """
        # A plain attribute read, for `scripts/config_status.py` (see `_build_slm_router`).
        if not cfg.commands.editor_profiles:
            return None
        try:
            from yazses.commands.profiles import load_profiles

            registry = load_profiles(cfg.commands, self._primary_modifier())
        except Exception:
            log.warning("Editor command profiles init failed; commands keep the "
                        "default keys.", exc_info=True)
            return None
        for problem in registry.problems:
            log.warning("config.toml: %s", problem)
        if registry.needs_focused_app:
            self._focused_app_class = self._build_focused_app_source()
            log.info("Editor command profiles on (following the focused application).")
        else:
            log.info("Editor command profiles on (pinned to %r).", registry.pinned)
        return registry

    def _build_role_detector(self) -> TargetDetector | None:
        """What `[fieldaware]` reads the field role from when the target guard is off.

        None, with a warning, when there is no AT-SPI: only it reports a field's role.
        """
        try:
            from yazses.inject.target import AtspiFocusTracker, TargetDetector

            shared = self._profile_detector
            if shared is not None and getattr(shared, "_atspi", None) is not None:
                return shared  # one AT-SPI listener is enough
            tracker = AtspiFocusTracker()
            if tracker.available() and tracker.start():
                return TargetDetector(atspi=tracker)
        except Exception:
            log.debug("field-role detector init failed", exc_info=True)
        self._warn_fieldaware_inert("the focused field cannot be read without AT-SPI")
        return None

    def _check_fieldaware(self) -> None:
        """Warn when `[fieldaware]` is on but no field role can be read on this machine."""
        try:
            from yazses.inject.target import field_role_blocker

            reason = field_role_blocker()
        except Exception:
            log.debug("field-role check failed", exc_info=True)
            return
        if reason:
            self._warn_fieldaware_inert(reason)

    def _warn_fieldaware_inert(self, reason: str) -> None:
        """Log once, with no desktop notification, that passwords are not refused."""
        if getattr(self, "_fieldaware_warned", False):
            return
        self._fieldaware_warned = True
        log.warning("[fieldaware] is inactive: %s, so password fields are NOT refused.", reason)

    def _field_detector(self) -> TargetDetector | None:
        """Whichever detector can report the focused field's role, or None."""
        return (getattr(self, "_target_detector", None)
                or getattr(self, "_role_detector", None))

    def _build_focused_app_source(self) -> Callable[[], str] | None:
        """A callable returning the focused application's identifier, or None.

        The platform's own provider first (`Platform.focused_app_factory`): macOS
        answers the frontmost app's bundle id, Windows the foreground window's process
        image name. Linux and the BSDs have none, and there the text-target guard's
        detector (AT-SPI, else X11 xdotool) is reused when the guard built one. With
        `[injection] target_guard = "off"` there is none, so one is built here for the
        profile lookup alone -- kept apart from `_target_detector`, whose presence is
        what switches the guard on.

        Where nothing can answer (a Wayland session without AT-SPI, a Mac without the
        AppKit bridge) the callable answers "" and `_command_keymap` falls back to the
        default keys and says why, once. No platform check here: the bundle declares
        its provider, and the detector's own probes decide, as they do for the guard.
        """
        provided = self._platform_focused_app_source()
        if provided is not None:
            return provided
        detector = self._field_detector()
        if detector is None:
            try:
                from yazses.inject.target import AtspiFocusTracker, TargetDetector

                tracker = AtspiFocusTracker()
                if tracker.available() and tracker.start():
                    detector = TargetDetector(atspi=tracker)
                else:
                    detector = TargetDetector()
            except Exception:
                log.debug("focused-application detector init failed", exc_info=True)
                return None
            self._profile_detector = detector
        return detector.get_app_class

    def _platform_focused_app_source(self) -> Callable[[], str] | None:
        """``app_id`` of the platform's `FocusedAppProvider`, or None when it has none.

        Read through ``getattr`` for the same stand-in-platform reason as
        `_primary_modifier`. A factory that raises (macOS without AppKit) is logged with
        its reason and treated as absent, so the caller falls back to the detector.
        """
        platform = getattr(self, "_platform", None)
        factory = getattr(platform, "focused_app_factory", None)
        if factory is None:
            reason = getattr(platform, "focused_app_unavailable_reason", None)
            if isinstance(reason, str) and reason:
                log.info("Editor command profiles: %s", reason)
            return None
        try:
            provider = factory()
        except Exception as exc:
            log.info("Editor command profiles: %s", exc)
            log.debug("focused-application provider init failed", exc_info=True)
            return None
        app_id = getattr(provider, "app_id", None)
        return app_id if callable(app_id) else None

    def _primary_modifier(self) -> str:
        """This OS's shortcut modifier (`Platform.primary_modifier`): Cmd on macOS.

        Read through ``getattr`` because a test may hand the daemon a stand-in platform
        built before the field existed (or none, on a ``Daemon.__new__`` rig); that is a
        Ctrl platform, as every non-Mac is.
        """
        platform = getattr(self, "_platform", None)
        value = getattr(platform, "primary_modifier", PRIMARY_MODIFIER_CTRL)
        return value if isinstance(value, str) else PRIMARY_MODIFIER_CTRL

    def _command_keymap(self, event: dict | None = None) -> Keymap | None:
        """The focused editor's key overrides for one command, or None for the defaults.

        None whenever `[commands] editor_profiles` is off -- `_command_profiles` is then
        never built -- so `cmd_dispatch` sends exactly the keys it always has. Read at
        dispatch time, not at hold-start: the window that receives the keys is the one
        focused now, and command mode skips the hold-start target probe anyway.
        """
        registry = self._command_profiles
        if registry is None:
            return None
        app_class = ""
        if registry.needs_focused_app:
            source = self._focused_app_class
            if source is not None:
                try:
                    app = source()
                except Exception:
                    log.debug("focused-application lookup failed", exc_info=True)
                    app = ""
                # Only a string is an answer; anything else (None, a stand-in) is "no app".
                app_class = app if isinstance(app, str) else ""
        choice = registry.choose(app_class)
        if event is not None:
            event["command_profile"] = choice.name
        if choice.reason == "no_app" and not self._command_profile_blind_logged:
            from yazses.commands.profiles import NO_FOCUSED_APP_REASON

            self._command_profile_blind_logged = True
            log.info(NO_FOCUSED_APP_REASON)
        return choice.keymap

    def _build_gaze_targeter(self, cfg):
        """Build the look-to-pane targeter, or None when any piece is missing.

        Requires ``[gaze] enabled`` + (``route_dictation`` or ``deixis``), a
        saved calibration, an X11 desktop backend (xdotool), and the gaze deps.
        Any absent → None, so dictation simply stays on the focused window.

        Also requires the calibration to still *apply here* (ADR-v2-149). A map
        fitted on a different monitor arrangement still returns plausible screen
        coordinates, so it would misroute silently; a stale one is refused by name
        instead. A calibration written before contexts existed cannot be checked
        and keeps working — refusing it would delete a working setup.
        """
        if not (cfg.gaze.enabled and (cfg.gaze.route_dictation or cfg.gaze.deixis)):
            return None
        try:
            from yazses.gaze.camera_binding import (
                CameraBinding,
                CameraRef,
                camera_ref,
                judge_calibration_camera,
            )
            from yazses.gaze.desktop import build_desktop, unavailable_reason
            from yazses.gaze.display import build_topology_provider, current_context
            from yazses.gaze.factory import build_gaze
            from yazses.gaze.shared import shared_source_for_gaze
            from yazses.gaze.store import calibration_state, load_calibration_record
            from yazses.gaze.targeter import GazeTargeter
            from yazses.gaze.topology import SessionTopologyGuard, Validity

            desktop = build_desktop()
            if desktop is None:
                # The planner's sentence, not a generic "no backend": on Wayland the reason is
                # a property of the session (#418), and a user told only "no X11 backend"
                # goes looking for a package that does not exist.
                log.warning("Gaze routing enabled but cannot run here: %s; dormant.",
                            unavailable_reason())
                return None
            provider = build_topology_provider()
            # The camera half of the context (#924): the index, or with a saved camera
            # the physical camera, so a different one reads as not matching.
            record = load_calibration_record(self._platform.paths.data_dir)
            bound = None if record is None else record.context
            stored_camera = "" if bound is None else bound.camera_id
            saved = getattr(self, "_saved_camera", None)
            judged = judge_calibration_camera(
                cfg.gaze.camera_index, saved=saved, stored=stored_camera,
                data_dir=self._platform.paths.data_dir, listing=self._camera_listing,
            )
            camera_id = judged.camera_id
            context = current_context(camera_id=camera_id, provider=provider)
            calibration, check = calibration_state(self._platform.paths.data_dir, context)
            # Another camera's map is refused even when the screen layout cannot be read,
            # which the context check reports as merely unverified (#924).
            if judged.refusal:
                self._gaze_camera_start_note = judged.refusal
                log.warning(
                    "Gaze calibration belongs to another camera than the one in use, or "
                    "its camera cannot be known. Look-to-pane dormant until `yazses gaze "
                    "calibrate` runs on this camera or the calibrated one is back; the "
                    "calibration is kept."
                )
                return None
            if calibration is None:
                if check.stale:  # a file exists and is damaged (#415): say that, not "never"
                    log.warning("Gaze routing enabled but %s; dormant.", check.reason)
                else:
                    log.warning("Gaze routing enabled but not calibrated; run `yazses gaze calibrate`.")
                return None
            if check.validity is Validity.STALE:
                log.warning(
                    "Gaze calibration is stale — %s. Look-to-pane dormant until "
                    "`yazses gaze calibrate` runs again.",
                    check.reason,
                )
                return None
            if check.validity is Validity.UNVERIFIED:
                log.info("Gaze calibration could not be verified — %s.", check.reason)
            # Share the camera only when sharing is correct (same device, MediaPipe
            # backend, a source exists); otherwise exactly the pre-#396 backend.
            choice = shared_source_for_gaze(cfg.gaze, cfg.perception, self._perception)
            if self._perception is not None and choice.source is None:
                log.info("Gaze keeps its own camera — %s.", choice.reason)
            backend = build_gaze(cfg.gaze, perception=choice.source)
            if backend is None:
                log.warning("Gaze routing enabled but gaze deps unavailable; dormant.")
                return None
            self._gaze_on_shared_source = choice.source is not None
            # A backend with its own capture must not be a camera's second owner. The
            # shared-source backend has no capture and takes no check.
            owner_check = getattr(backend, "set_camera_owner_check", None)
            if owner_check is not None:
                owner_check(self._gaze_camera_owner)
            guard = None
            if provider is not None:
                guard = SessionTopologyGuard(
                    context,
                    lambda: current_context(camera_id=camera_id, provider=provider),
                )
            # `camera use` can move gaze to another camera while running; the guard above
            # watches the screens, this watches the camera (#924).
            index = cfg.gaze.camera_index
            listing_failed = False
            try:
                listed = self._camera_listing()
            except Exception:
                log.debug("camera listing failed; gaze camera known by index", exc_info=True)
                listed, listing_failed = None, True
            live = camera_ref(index, listed)
            if judged.waiting:
                # The calibrated camera is not there yet: bound to it, paused until it is.
                self._gaze_camera = CameraBinding(
                    CameraRef(index, stored_camera), listing=self._camera_listing
                )
                self._gaze_camera.select(live)
                log.warning("%s", judged.note)
            else:
                # With no camera listed to hold an index-only calibration to, the first
                # one that appears at the index is it.
                self._gaze_camera = CameraBinding(
                    live, listing=self._camera_listing,
                    adopt=live.key is None and (listing_failed or listed is not None),
                )
                if judged.note:  # trusted by index only: say so for as long as it is
                    self._gaze_camera_start_note = judged.note
                    log.warning("%s", judged.note)
            log.info("Glance-Type look-to-pane routing active.")
            # Refinement may only improve a calibration that is verified against this
            # desktop (ADR-v2-149): UNVERIFIED is "cannot tell", not "fine".
            from yazses.gaze.refine_runtime import GuardedContext, context_fingerprint

            self._gaze_calibration_facts = (
                check.validity is Validity.VALID and guard is not None,
                record.source if record is not None else "explicit",
                GuardedContext(guard) if guard is not None else None,
            )
            if provider is not None:
                self._gaze_context_fingerprint = context_fingerprint(
                    lambda: current_context(camera_id=camera_id, provider=provider),
                    accepted=context,
                    clock=time.monotonic,
                )
            return GazeTargeter(
                backend, calibration, desktop, cfg.gaze.confidence_min, topology_guard=guard,
                camera=self._gaze_camera,
            )
        except Exception:
            log.debug("Gaze targeter init failed; skipping", exc_info=True)
            return None

    def _gaze_camera_owner(self, index: int) -> str:
        """The other camera features that own camera *index*, in words, or ``""``.

        Asked at each use rather than at build time: the other features are built after
        gaze, and `camera use` moves every owner to one index while running.
        """
        face_shares = getattr(self, "_face_on_shared_source", False)
        leasing = [
            name for name, running in (
                ("the Head-Pointer", getattr(self._headpointer, "active", False)),
                ("Gesture Chords", getattr(self._gesture, "active", False)),
                ("the face switch", face_shares),
            ) if running
        ]
        moved = getattr(self, "_shared_camera_index", None)
        shared_index = moved[0] if moved else self._config.perception.camera_index
        owners = leasing if shared_index == index else []
        if not face_shares and any(
            hasattr(src, "pause_camera") and getattr(src, "camera_index", None) == index
            for src in getattr(self, "_extra_activations", ())
        ):
            owners.append("the face switch")
        return " and ".join(owners)

    def _build_gaze_refinement(self, cfg):
        """Start implicit gaze calibration, or None with the reason logged (#398).

        Dormant is the shipped state and is silent. *Enabled but unable to run* is the
        case worth a line: nothing else would ever tell the user that the feature they
        turned on is doing nothing, or why. Every precondition lives in
        :func:`yazses.gaze.refine_runtime.build_refinement_runtime`, which opens nothing
        until all of them hold.
        """
        if not cfg.gaze_refine.enabled:
            return None
        try:
            from yazses.gaze.refine_runtime import build_refinement_runtime

            verified, source, context_valid = self._gaze_calibration_facts
            runtime, reason = build_refinement_runtime(
                cfg.gaze_refine,
                targeter=self._gaze_targeter,
                perception=self._perception,
                gaze_on_shared_source=self._gaze_on_shared_source,
                observer_factory=getattr(self._platform, "click_observer_factory", None),
                # #607: why there is no factory, when the platform knows ("no global click
                # stream" on Wayland), so the dormant line names the session, not a backend.
                observer_unavailable_reason=getattr(
                    self._platform, "click_observer_unavailable_reason", None
                ),
                data_dir=self._platform.paths.data_dir,
                calibration_verified=verified,
                context_valid=context_valid,
                source=source,
                fps=cfg.perception.fps,
                clock=time.monotonic,  # the clock the shared source stamps samples with
                fingerprint=getattr(self, "_gaze_context_fingerprint", None),
                camera=getattr(self, "_gaze_camera", None),
            )
        except Exception as exc:
            log.debug("Implicit gaze calibration init failed; skipping", exc_info=True)
            self._gaze_refinement_reason = (
                f"refinement could not be set up ({type(exc).__name__}; see the daemon log)"
            )
            return None
        self._gaze_refinement_reason = reason
        if runtime is None:
            log.warning("Implicit gaze calibration is enabled but dormant: %s.", reason)
        else:
            log.info("Implicit gaze calibration active (opt-in; clicks refine the map).")
        return runtime

    def _gaze_refine_payload(self) -> dict[str, object] | None:
        """The ``gaze_refine`` block of `status` (#607), or None while the feature is off."""
        try:
            from yazses.gaze.refine_runtime import refinement_status_payload

            return refinement_status_payload(
                enabled=bool(self._config.gaze_refine.enabled),
                runtime=self._gaze_refinement,
                reason=self._gaze_refinement_reason,
            )
        except Exception:  # noqa: BLE001 - a status field must never fail `status`
            log.debug("gaze_refine status payload failed", exc_info=True)
            return None

    def _build_perception_source(self, cfg):
        """The daemon's single shared camera owner, or None when it is dormant.

        ADR-v2-145 puts one source behind every camera feature and this is where it
        is owned, because "one owner per daemon" has to be true of an object with a
        daemon-long lifetime rather than of a convention. Consumers do not get it
        directly: each takes a lease, the first lease opens the camera once and the
        last release closes it (src/yazses/perception/source.py).

        None is the answer on a default install, and it is not a failure: the factory
        returns None while neither `[perception]` nor a feature that only ever uses
        the shared source (the Head-Pointer) is on, which leaves every camera feature
        on the path it has always had. With it on, the OpenCV capture and the
        MediaPipe processor are handed over as *factories*: building the source opens
        nothing and imports neither library, and the first lease -- Glance-Type gaze,
        on its first sample (#396), or the Head-Pointer (#404) -- is what opens the
        camera, once. Wrapped because a source that cannot be built must cost a log
        line, never a daemon that will not start.
        """
        try:
            from yazses.perception import (
                build_perception_source,
                mediapipe_processor_factory,
                opencv_capture_factory,
            )

            # The Head-Pointer has no camera path of its own -- it only ever leases this
            # source -- so enabling it implies the source. Reading that here, instead of
            # having `features enable` write a second key, keeps one switch for the user
            # and lets `disable` undo `enable` exactly.
            section = cfg.perception
            if (cfg.headpointer.enabled or cfg.gesture.enabled) and not section.enabled:
                section = dataclasses.replace(section, enabled=True)

            # Both factories are lazy: building the source imports no OpenCV and no
            # MediaPipe and opens no device -- the first consumer's lease does.
            return build_perception_source(
                section,
                capture_factory=opencv_capture_factory,
                # One model asset, one override: the gaze section's `model_path` was
                # the setting before the source existed, the face-switch one is next.
                processor_factory=mediapipe_processor_factory(
                    model_path=cfg.gaze.model_path or cfg.facegesture.model_path
                ),
            )
        except Exception:
            log.debug("Shared camera perception init failed; skipping", exc_info=True)
            return None

    def _build_handsfree_safety(self, cfg):
        """The global ACTIVE/PAUSED/FAULTED gate, or None while `[handsfree_safety]` is off.

        None is the shipped answer and means the hands-free state is not in play at all, so
        a camera feature behaves exactly as it did before the section existed.
        """
        try:
            from yazses.handsfree.safety import gate_from_config
            from yazses.headpointer.controller import SOURCE_NAME

            sources: list[str] = []
            if cfg.headpointer.enabled:
                # Registered only when the pointer can actually run, for the reason given for
                # chords below: a source that never samples holds the global state at PAUSED
                # for ever and makes every `handsfree resume` report it as "not ready".
                sources.append(SOURCE_NAME)
            if cfg.gesture.enabled and cfg.gesture.chords:
                # Registered only when chords can actually run: a registered source that
                # never samples would hold the global state at PAUSED for ever.
                from yazses.gesture.runtime import SOURCE_NAME as GESTURE_SOURCE

                sources.append(GESTURE_SOURCE)
            return gate_from_config(cfg, sources)
        except Exception:
            log.debug("Hands-free safety gate init failed; skipping", exc_info=True)
            return None

    def _build_headpointer(self, cfg):
        """The Head-Pointer runtime (ADR-v2-052, #404). Never raises; never opens a camera.

        Always returns a runtime so `yazses headpointer status` can say *why* the pointer
        is not moving: off, no shared camera source, or no pointer backend. Only an enabled
        feature with both present has a runner, and even then the camera is leased by
        `_start_headpointer`, not here.
        """
        from yazses.headpointer.runtime import HeadPointerRuntime

        if not cfg.headpointer.enabled:
            return HeadPointerRuntime()
        try:
            from yazses.headpointer.runtime import build_headpointer

            return build_headpointer(
                cfg.headpointer,
                perception=self._perception,
                pointer_factory=self._platform.pointer_factory,
                safety=self._handsfree_safety,
                fps=cfg.perception.fps,
                # A click must never arrive unannounced: dwell-click is only allowed when
                # the overlay that draws the progress ring will actually be on screen.
                dwell_feedback_available=(
                    should_launch_overlay(cfg, os.environ) and overlay_dependency_available()
                ),
            )
        except Exception as exc:
            log.warning("Head-Pointer init failed; it stays off", exc_info=True)
            return HeadPointerRuntime(reason=f"init failed: {type(exc).__name__}")

    def _side_mic_busy(self) -> bool:
        """A spoken question or a Punch-In re-speak has the speaker and the microphone.

        The tray state stays IDLE through an `ask_human` exchange, so the hands-free
        listeners would otherwise take the spoken question and the user's answer as
        pointer, switch or Morse input. Takes no daemon lock (see `_build_morsevox`).
        """
        turn = getattr(self, "_side_mic_turn", None)
        return turn is not None and turn.locked()

    def _build_vocaljoystick(self, cfg):
        """Vocal Joystick (ADR-v2-095), or None while `[vocaljoystick]` is off (the default).

        Building opens no microphone: `handsfree resume` opens it and every pause closes it
        (`_handle_handsfree`). Never raises.
        """
        if not cfg.vocaljoystick.enabled:
            return None
        try:
            from yazses.vocaljoystick.runtime import build_vocaljoystick, notify_vocaljoystick_fault

            sr = cfg.audio.sample_rate
            return build_vocaljoystick(
                cfg.vocaljoystick,
                pointer_factory=self._platform.pointer_factory,
                recorder_factory=lambda on_chunk: AudioRecorder(
                    sample_rate=sr, max_seconds=0, on_chunk=on_chunk, accumulate=False,
                    device=self._config.audio.device or None,
                ),
                sample_rate=sr,
                # Never steer while dictation records, transcribes or types.
                busy=lambda: self._state.state is not TrayState.IDLE
                or self._side_mic_busy(),
                # Read-only: a gate pause (face switch, chord) closes the mic. Never a source.
                stop_requested=None if (gate := self._handsfree_safety) is None
                else lambda: gate.status().user_paused,
                on_fault=notify_vocaljoystick_fault,  # the cursor never stops silently
                # A held vowel defers a device re-scan only while audio is this fresh.
                engaged_fresh_s=cfg.audio.level_stream_fresh_s,
            )
        except Exception:
            log.warning("Vocal Joystick init failed; it stays off", exc_info=True)
            return None

    def _build_mouthswitch(self, cfg):
        """Mouth-Sound Switch Access (ADR-v2-097), or None while `[mouthswitch]` is off.

        Imported only when enabled, so a default daemon never loads `yazses.mouthswitch`.
        Building opens no microphone: `handsfree resume` opens it and every pause closes it
        (`_handle_handsfree`), exactly as for the Vocal Joystick. A selected item runs through
        the activation policy and the ordinary command grammar and dispatcher -- the path a
        Gesture Chord's command takes -- or one call on the platform's pointer sink. Never
        raises.
        """
        if not cfg.mouthswitch.enabled:
            return None
        try:
            from yazses.activation.intent import ActivationIntent
            from yazses.activation.pipeline import handle_intent
            from yazses.mouthswitch.runtime import (
                SOURCE_NAME,
                build_mouthswitch,
                notify_mouthswitch_fault,
            )

            def run_command(phrase: str) -> object:
                # Confidence 1.0: a detected click is deterministic. Whether it was *meant*
                # is what the detector's guards and the one-select-per-click rule answer.
                return handle_intent(
                    ActivationIntent(label=phrase, confidence=1.0, source=SOURCE_NAME),
                    (phrase,),
                    classify=self._gesture_classify,
                    dispatch=self._gesture_dispatch,
                )

            sr = cfg.audio.sample_rate
            highlight = should_launch_overlay(cfg, os.environ) and overlay_dependency_available()
            return build_mouthswitch(
                cfg.mouthswitch,
                pointer_factory=self._platform.pointer_factory,
                recorder_factory=lambda on_chunk: AudioRecorder(
                    sample_rate=sr, max_seconds=0, on_chunk=on_chunk, accumulate=False,
                    device=self._config.audio.device or None,
                ),
                run_command=run_command,
                classify=self._gesture_classify,
                # A select must never land on an item nobody can see or hear: no overlay
                # and no announcement, no switch.
                highlight_available=highlight,
                announcer=None if highlight else self._mouthswitch_announcer(cfg),
                sample_rate=sr,
                # Never listen for a switch while dictation records, transcribes or types.
                busy=lambda: self._state.state is not TrayState.IDLE
                or self._side_mic_busy(),
                # Read-only: a gate pause (face switch, chord) closes the mic. Never a source.
                stop_requested=None if (gate := self._handsfree_safety) is None
                else lambda: gate.status().user_paused,
                on_fault=notify_mouthswitch_fault,  # the switch never stops silently
                # A running scan defers a device re-scan only while audio is this fresh.
                engaged_fresh_s=cfg.audio.level_stream_fresh_s,
            )
        except Exception:
            log.warning("Mouth-Sound Switch init failed; it stays off", exc_info=True)
            return None

    def _mouthswitch_announcer(self, cfg):
        """The scan's audible stand-in for the overlay, or None when nothing can sound.

        Two existing outputs, each used only when the user already turned it on: the earcon
        player (`[earcon]`) for a cue at every step, and the read-back voice (`[tts]`) for
        the item's name. A voice that degraded to the silent null backend does not count:
        a name nobody hears is no announcement. With read-back off (`self._tts` is None)
        and `[mouthswitch] speak_names` on, the names come from a voice built for the
        switch alone (`_mouthswitch_voice`); read-back itself stays off. Never raises.
        """
        try:
            from yazses.mouthswitch.announce import (
                ScanAnnouncer,
                cue_duration_s,
                speech_duration_s,
            )

            earcon = self._earcon
            cue: Callable[[str], None] | None = earcon.play if earcon.enabled else None
            speak: Callable[[str], None] | None = None
            cancel: Callable[[], None] | None = None
            begin: Callable[[], None] | None = None
            tts = self._tts
            if tts is None and cfg.mouthswitch.speak_names:
                tts = self._mouthswitch_voice(cfg)
            if tts is not None and tts.name != "null":
                speak, cancel = tts.speak, tts.cancel
                begin = getattr(tts, "begin", None)
            if cue is None and speak is None:
                return None
            speed = cfg.tts.speed
            return ScanAnnouncer(
                cue=cue, speak=speak, cancel=cancel, begin=begin,
                duration_s=lambda text: speech_duration_s(text, speed),
                # The tick is voiced too: a cue-only step waits for it to end.
                cue_s=cue_duration_s() if cue is not None else 0.0,
            )
        except Exception:
            log.warning("Mouth-Sound Switch announcer init failed", exc_info=True)
            return None

    def _mouthswitch_voice(self, cfg):
        """A voice for the switch's item names alone (`[mouthswitch] speak_names`), or None.

        Reached only with the overlay unavailable and read-back off. Built lazily, here and
        only here, through the factory read-back uses, from a copy of `[tts]` with
        `enabled` on -- `self._tts` stays None, so dictation is never read back. Never
        downloads the voice model (`switch_voice`). Without a voice the scan is announced
        with earcons only, and one log line says why. Never raises.
        """
        try:
            from yazses.mouthswitch.announce import SWITCH_VOICE_PURPOSE, switch_voice
            from yazses.tts.factory import build_tts

            voice, why = switch_voice(
                cfg.tts,
                build=lambda tts_cfg: build_tts(tts_cfg, purpose=SWITCH_VOICE_PURPOSE),
                files_present=lambda: self._tts_model_on_disk(cfg.tts),
            )
        except Exception as exc:
            voice, why = None, f"the offline voice could not be built ({type(exc).__name__})"
        if voice is None and why:
            log.warning("[mouthswitch] speak_names: %s. Scan steps are announced with "
                        "earcons only, if [earcon] is on.", why)
        return voice

    @staticmethod
    def _tts_model_on_disk(tts_cfg) -> bool:
        """Whether the voice files `[tts]` resolves to are already local. No network.

        Mirrors `KokoroTtsBackend._resolve_models`: a configured path wins, else the shared
        cache. An engine other than Kokoro has no model of ours to fetch, so the factory
        alone decides whether it can speak.
        """
        engine = str(getattr(tts_cfg, "engine", "kokoro") or "kokoro")
        if engine != "kokoro":
            return True
        from pathlib import Path

        model = str(getattr(tts_cfg, "model_path", "") or "")
        voices = str(getattr(tts_cfg, "voices_path", "") or "")
        if not (model and voices):
            from yazses.tts.download import model_paths

            default_model, default_voices = model_paths()
            model = model or str(default_model)
            voices = voices or str(default_voices)
        return Path(model).exists() and Path(voices).exists()

    def _build_morsevox(self, cfg):
        """Vocal Morse (ADR-v2-105), or None while `[morsevox]` is off (the default).

        Building opens no microphone; `_start_morsevox` does, and only when the long-hum
        entry is on. The import sits behind the ``enabled`` check, so a default start loads
        nothing from ``yazses.morsevox``. Never raises.
        """
        if not cfg.morsevox.enabled:
            return None
        try:
            from yazses.morsevox.runtime import build_morse_runner

            sr = cfg.audio.sample_rate
            gate = self._handsfree_safety
            runner, notes = build_morse_runner(
                cfg.morsevox,
                # The same level metric and threshold as the dictation VAD gate.
                threshold=cfg.accessibility.vad_threshold,
                recorder_factory=lambda on_chunk: AudioRecorder(
                    sample_rate=sr, max_seconds=0, on_chunk=on_chunk, accumulate=False,
                    device=self._config.audio.device or None,
                ),
                inject=self._morse_inject,
                # Read without the daemon lock: `status` holds that lock while it asks the
                # runner for its state, so taking it here could deadlock.
                busy=lambda: self._state.state not in _MORSE_QUIET_STATES
                or self._side_mic_busy(),
                # Read-only, as the Vocal Joystick does: a gate pause ends Morse mode.
                stop_requested=None if gate is None else lambda: gate.status().user_paused,
                on_change=self._on_morse_mode,
                on_level=self._on_morse_level,
                # Morse mode defers a device re-scan only while audio is this fresh.
                engaged_fresh_s=cfg.audio.level_stream_fresh_s,
            )
        except Exception:
            log.warning("Vocal Morse init failed; it stays off", exc_info=True)
            return None
        for note in notes:
            log.warning("[morsevox] %s.", note)
        if runner is None:
            log.warning("[morsevox] is enabled but inactive.")
            return None
        if runner.listens_for_hum:
            log.info("Vocal Morse enabled: hum steadily for %.1f s, or say \"morse mode\", "
                     "to start; %.1f s of silence ends it.",
                     runner.config.entry_hum_ms / 1000.0, runner.config.exit_silence_ms / 1000.0)
        else:
            log.info("Vocal Morse enabled: say \"morse mode\" to start; %.1f s of silence "
                     "ends it.", runner.config.exit_silence_ms / 1000.0)
        return runner

    def _start_morsevox(self) -> None:
        """Open the level stream that listens for the entry hum, if the hum entry is on."""
        runner = self._morsevox
        if runner is None:
            return
        try:
            ok, reason = runner.start()
        except Exception:
            log.exception("Vocal Morse start raised")
            return
        if not ok:
            log.warning("Vocal Morse is enabled but not listening: %s", reason)

    def _try_morse_mode(self, text: str, event: dict) -> bool:
        """Enter Morse mode when the WHOLE utterance is "morse mode". True = consumed.

        Whole-utterance equality (`morsevox/mode.is_enter_phrase`, the stop word's rule), so
        dictation that merely contains the words is typed. Consumed whether or not the mode
        could start: a control phrase is never typed into the user's document.
        """
        runner = self._morsevox
        if runner is None:
            return False
        try:
            from yazses.morsevox.mode import is_enter_phrase

            if not is_enter_phrase(text):
                return False
        except Exception:
            log.debug("Morse-mode phrase check failed; treating as dictation.", exc_info=True)
            return False
        event["intent_type"] = "morse_mode"
        event["intent_action"] = "enter"
        # An instruction, not dictation (outcomes.py), as the voice stop word is.
        event["command_mode"] = True
        try:
            ok, reason = runner.enter_by_command()
        except Exception:
            log.exception("Vocal Morse: entering by command raised")
            ok, reason = False, "it failed; see the daemon log"
        if not ok:
            log.info("Vocal Morse: heard the command but did not start: %s", reason)
            self._earcon.play("error")
            try:
                from yazses.system.notify import notify

                notify("YazSes — Vocal Morse", f"Heard \"morse mode\" but did not start: {reason}.")
            except Exception:  # pragma: no cover - feedback is never load-bearing
                log.debug("Vocal Morse feedback failed", exc_info=True)
        return True

    def _morse_inject(self, text: str) -> None:
        """Type decoded Morse through the normal injector. Runs on the Morse worker thread."""
        if self._morse_refused and self._focused_field_refuses():
            return
        self._morse_refused = self._fieldaware_refuses({}, self._current_field_role())
        if self._morse_refused:
            return
        # INFO: metadata only; DEBUG: the characters (ADR-011, as for dictation).
        log.info("Vocal Morse: typing %d char(s).", len(text))
        log.debug("Vocal Morse typing: %r", text)
        self._forget_typed_text()
        self._active_injector().inject(text)

    def _on_morse_level(self, level: float) -> None:
        """Publish the Morse stream's level so the overlay's rings follow the hums."""
        with self._lock:
            if self._state.state in _MORSE_QUIET_STATES:
                self._state.audio_level = level

    def _on_morse_mode(self, active: bool, reason: str) -> None:
        """Morse mode began or ended: say so by earcon and notification. Never raises."""
        log.info("Vocal Morse mode %s (%s).", "on" if active else "off", reason)
        self._morse_refused = False
        if not active:
            with self._lock:
                if self._state.state in _MORSE_QUIET_STATES:
                    self._state.audio_level = 0.0
        if active:
            body = ("Morse mode on: short hum = dot, long hum = dash. Stay silent, or send "
                    "SK (...-.-), to leave it.")
        else:
            body = {
                "silence": "Morse mode off (silence).",
                "prosign": "Morse mode off (SK, end of work).",
                "dictation": "Morse mode off: dictation started.",
                "paused": "Morse mode off: hands-free input paused.",
                "no_release": "Morse mode off: the sound never stopped, so there was "
                              "nothing to decode.",
            }.get(reason, "Morse mode off.")
        try:
            self._earcon.play("recording_start" if active else "recording_stop")
            from yazses.system.notify import notify

            notify("YazSes — Vocal Morse", body)
        except Exception:  # pragma: no cover - feedback is never load-bearing
            log.debug("Vocal Morse feedback failed", exc_info=True)

    def _start_headpointer(self) -> None:
        """Take the camera lease and start polling, if there is anything to start."""
        runtime = self._headpointer
        if runtime is None or not runtime.active:
            if runtime is not None and runtime.reason:
                log.warning("Head-Pointer is enabled but not running: %s", runtime.reason)
            return
        try:
            runtime.start()
            log.info("Head-Pointer running (move your head to move the pointer).")
        except Exception:
            log.exception("Head-Pointer start raised")

    def _handle_headpointer(self, request: Request) -> dict[str, object]:
        """IPC: `status | recenter | pause | resume | clutch | dwell` for the Head-Pointer."""
        runtime = self._headpointer
        action = str(request.params.get("action", "status"))
        if runtime is None:
            return {"ok": False, "reason": "Head-Pointer is not available in this daemon"}
        try:
            return runtime.command(action, dict(request.params))
        except Exception as exc:
            log.exception("Head-Pointer command %r raised", action)
            return {"ok": False, "reason": f"failed: {type(exc).__name__}"}

    def _build_mousegrid(self, cfg):
        """The Voice Mouse Grid runtime (ADR-v2-030), or None while `[mousegrid]` is off.

        Imported only when enabled, so a default daemon never loads `yazses.mousegrid`.
        The pointer sink is built by the runtime when a grid is first opened, not here.
        """
        if not cfg.mousegrid.enabled:
            return None
        try:
            from yazses.mousegrid.runtime import build_mousegrid

            return build_mousegrid(
                cfg.mousegrid,
                pointer_factory=self._platform.pointer_factory,
                safety=self._handsfree_safety,
                unavailable_reason=getattr(
                    self._platform, "absolute_pointer_unavailable_reason", None
                ) or "",
            )
        except Exception:
            log.warning("Voice Mouse Grid could not be built; it stays off.", exc_info=True)
            return None

    def _handle_mousegrid(self, request: Request) -> dict[str, object]:
        """IPC: `status | open | say | cancel | screen` for the Voice Mouse Grid."""
        runtime = self._mousegrid
        if runtime is None:
            return {"ok": False, "enabled": False, "reason": "[mousegrid] is not enabled"}
        action = str(request.params.get("action", "status"))
        try:
            return runtime.command(action, dict(request.params))
        except Exception as exc:
            log.exception("Mouse grid command %r raised", action)
            return {"ok": False, "reason": f"failed: {type(exc).__name__}"}

    def _build_gesture(self, cfg):
        """The Gesture Chords runtime (ADR-v2-043, #408). Never raises; never opens a camera.

        Always returns a runtime so `yazses gesture status` can say *why* nothing happens:
        off, no chord bound, or no shared camera source. Only an enabled feature with a
        chord and the source has a runner, and the camera is leased by `_start_gesture`.
        """
        from yazses.gesture.runtime import GestureRuntime

        if not cfg.gesture.enabled:
            return GestureRuntime()
        try:
            from yazses.gesture.runtime import build_gesture, command_runner

            return build_gesture(
                cfg.gesture,
                facegesture=cfg.facegesture,
                perception=self._perception,
                headpointer=self._headpointer,
                safety=self._handsfree_safety,
                # A command a chord asks for goes through the activation policy: reversible
                # ones run, the rest need a confirmation prompt, and none is wired for
                # chords, so they are refused (fail closed).
                run_command=command_runner(self._gesture_classify, self._gesture_dispatch),
                fps=cfg.perception.fps,
            )
        except Exception as exc:
            log.warning("Gesture Chords init failed; they stay off", exc_info=True)
            return GestureRuntime(reason=f"init failed: {type(exc).__name__}")

    def _spoken_language(self, decoder: object, task: str | None) -> str:
        """The language of the text just decoded; "" when nothing says."""
        if task == "translate":
            return "en"  # the output is English whatever was spoken
        # Lazy: the package is outside the daemon's start-up module budget.
        from yazses.language.capability import normalise_language

        configured = normalise_language(self._config.stt.language)
        if configured:
            return configured
        detected = getattr(decoder, "last_language", "")
        return detected if isinstance(detected, str) else ""

    def _is_control_phrase(self, text: str) -> bool:
        """True when the whole utterance is a command to revise or to staged mode."""
        if self._config.revise.enabled and parse_revise(text):
            return True
        return self._config.staged.enabled and staged_classify(
            text, spoken_commands=self._config.staged.spoken_commit
        ) is not StagedAction.STAGE

    def _forget_typed_text(self, action: str = "") -> None:
        """Drop the "scratch that" and undo history before keys that make it stale.

        Both press as many backspaces as YazSes typed, counted from the caret. Once a
        command has edited the text or moved the caret, those backspaces would delete
        something else, possibly the user's own typing. Every action counts as editing
        unless it is listed in `_KEEPS_TYPED_TEXT`.
        """
        if action in _KEEPS_TYPED_TEXT:
            return
        if action in _RETRACTS_TYPED_TEXT:
            self._sendto_last_burst = ""
        ledger = getattr(self, "_ledger", None)
        if ledger is not None:
            ledger.clear()
        timeline = getattr(self, "_timeline", None)
        if timeline is not None:
            timeline.clear()

    def _gesture_classify(self, phrase: str):
        """A chord's command phrase through the ordinary grammar (no macros, no SLM)."""
        return classify(phrase, self._config.commands.profile,
                        language=self._command_language)

    def _gesture_dispatch(self, intent) -> None:
        from yazses.gesture.runtime import no_echo_injector

        # A failing command must not fall back to typing its own name (see no_echo_injector).
        injector = self._fieldaware_guard(
            intent, self._active_injector(), {}, self._current_field_role())
        if injector is None:
            return
        self._forget_typed_text(intent.action)
        cmd_dispatch(intent, no_echo_injector(injector, intent.raw_text),
                     keymap=self._command_keymap(),
                     primary_modifier=self._primary_modifier())

    def _start_gesture(self) -> None:
        """Take the camera lease and start polling, if there is anything to start."""
        runtime = self._gesture
        if runtime is None or not runtime.active:
            if runtime is not None and runtime.reason:
                log.warning("Gesture Chords is enabled but not running: %s", runtime.reason)
            return
        try:
            runtime.start()
            log.info("Gesture Chords running (%d chord(s) bound).",
                     len(runtime.runner.engine.bindings))
        except Exception:
            log.exception("Gesture Chords start raised")

    def _handle_gesture(self, request: Request) -> dict[str, object]:
        """IPC: `status | pause | resume` for Gesture Chords."""
        runtime = self._gesture
        action = str(request.params.get("action", "status"))
        if runtime is None:
            return {"ok": False, "reason": "Gesture Chords is not available in this daemon"}
        if action == "pause":
            # Now the user's own pause as well: `handsfree resume` must not lift it.
            self._handsfree_paused_gesture = False
        try:
            return runtime.command(action, dict(request.params))
        except Exception as exc:
            log.exception("Gesture Chords command %r raised", action)
            return {"ok": False, "reason": f"failed: {type(exc).__name__}"}

    def _build_autostop(self, cfg):
        """The tap-to-latch turn for ``[autostop]``, or None while the feature is off.

        The import sits behind the ``enabled`` check on purpose: a default start loads
        nothing from ``yazses.endpoint`` (tests/test_default_start_stays_light.py).
        """
        if not cfg.autostop.enabled:
            if cfg.hesitation.enabled:
                # [hesitation] only extends a hands-free turn: build_monitor logs why it is inert.
                from yazses.hesitation.handsfree import build_monitor

                build_monitor(cfg.hesitation, cfg.autostop, cfg.audio.sample_rate)
            return None
        from yazses.endpoint.autostop import AutoStopTurn

        # ADR-v2-101: [hesitation] only lengthens this turn's silence timeout after a
        # filled pause. Imported only when enabled; None keeps the plain threshold.
        if cfg.hesitation.enabled:
            from yazses.hesitation.handsfree import build_monitor

            self._hesitation = build_monitor(cfg.hesitation, cfg.autostop, cfg.audio.sample_rate)
        judge = self._hesitation.decision if self._hesitation is not None else None

        if cfg.autostop.mode != "silence":
            log.info("[autostop] mode = %r: the semantic end-of-turn model is not shipped; "
                     "using the silence timeout.", cfg.autostop.mode)
        log.info("Hands-free auto-stop enabled: tap the hotkey once, then speak.")
        return AutoStopTurn(cfg.autostop, tap_ms=cfg.hotkey.hold_threshold_ms, endpoint=judge)

    def _autostop_defer_end(self) -> bool:
        """True when this key release was a tap that latched the turn open (nothing ends)."""
        turn = self._autostop
        if turn is None or not turn.release(time.monotonic()):
            return False
        if turn.latched and self._hold_start_failed:
            # The press never became a recording: the microphone failed to open in
            # `_on_hold_start`, which already told the user. Latching here would swallow
            # this release, so the end handler's cleanup never ran -- the streaming
            # decode loop kept spinning, the GNOME modifier stayed held and, for the
            # command key, `_command_mode` survived into the user's next ordinary
            # dictation and turned it into an (unmatched) command. Let it end normally;
            # `_on_hold_end` already treats a release with no burst as a stray.
            turn.cancel()
            return False
        threading.Thread(
            target=self._autostop_watch, daemon=True, name="autostop-watch"
        ).start()
        return True

    def _autostop_watch(self) -> None:
        """Poll the live mic level until the latched turn ends, then end it like a release."""
        turn = self._autostop
        if turn is None:
            return
        threshold = self._config.accessibility.vad_threshold
        while turn.latched:
            time.sleep(0.05)
            with self._lock:
                recording = self._state.state == TrayState.RECORDING
                level = self._state.audio_level
            if self._stop_event.is_set():
                turn.cancel()  # shutting down: a take still open is not typed
                return
            if not recording:
                turn.cancel()  # the recording ended another way (mic lost, paused, shutdown)
                return
            if turn.tick(time.monotonic(), level >= threshold):
                with self._as_hold_source("daemon"):
                    self._on_hold_end()
                return

    def _build_toggle(self, cfg) -> ToggleTurn | None:
        """The toggle latch for `[hotkey] mode = "toggle"` (#869), or None for hold-to-talk.

        The import sits behind the mode check, so a default start loads nothing new.
        """
        raw = getattr(cfg.hotkey, "mode", "hold")
        if isinstance(raw, str) and raw.strip().lower() in ("", "hold"):
            return None
        from yazses.hotkeys.toggle import MODES, ToggleTurn, normalise_mode, toggle_key_note

        if normalise_mode(raw) != "toggle":
            log.warning("[hotkey] mode = %r is not one of %s; using hold-to-talk.",
                        raw, ", ".join(repr(m) for m in MODES))
            return None
        turn = ToggleTurn(max_seconds=cfg.audio.max_record_seconds)
        key = cfg.hotkey.key
        if key == "auto":
            key = self._platform.default_hotkey
        note = toggle_key_note(raw, key, cfg.hotkey.hold_threshold_ms)
        if note:
            log.warning("[hotkey] %s.", note)
        if turn.max_seconds:
            log.info("Toggle dictation: press the hotkey to start, press it again to stop "
                     "(a recording left running ends after %d s).", int(turn.max_seconds))
        else:
            log.info("Toggle dictation: press the hotkey to start, press it again to stop "
                     "(max_record_seconds = 0: no time limit).")
        return turn

    def _toggle_state(self) -> tuple[bool, bool]:
        """(recording, busy) for a toggle-mode press, read under the lock."""
        with self._lock:
            state = self._state.state
        return state == TrayState.RECORDING, state in _TOGGLE_BUSY_STATES

    def _on_toggle_press(self, leaked: int) -> None:
        """Dictation key down in toggle mode: start a recording, or end the latched one."""
        from yazses.hotkeys.toggle import Press

        turn = self._toggle
        if turn is None:  # pragma: no cover - only wired while toggle mode is on
            self._on_hold_start(leaked)
            return
        recording, busy = self._toggle_state()
        action = turn.press(time.monotonic(), recording=recording, busy=busy)
        if action is Press.STOP:
            log.info("Toggle dictation: second press, stopping.")
            self._on_hold_end()
            return
        if action is Press.IGNORE:
            log.info("Toggle dictation: press ignored (%s).",
                     "still transcribing the last one" if busy else "a recording is already open")
            if leaked > 0 and self._injector is not None:
                # A character hotkey typed something before the press was recognised.
                try:
                    self._injector.inject_backspaces(leaked)
                except Exception as exc:
                    log.warning("Failed to clean %d leaked char(s): %s", leaked, exc)
            return
        self._on_hold_start(leaked)
        if self._hold_start_failed or self._hold_owner().was_refused(self._hold_source()):
            turn.cancel()  # the microphone did not open: nothing is latched
            return
        self._toggle_gen += 1
        threading.Thread(
            target=self._toggle_watch, args=(turn, self._toggle_gen),
            daemon=True, name="toggle-watch",
        ).start()

    def _on_toggle_release(self) -> None:
        """Dictation key up in toggle mode: never starts or ends anything."""
        turn = self._toggle
        if turn is not None:
            turn.release(time.monotonic())

    def _toggle_watch(self, turn: ToggleTurn, gen: int) -> None:
        """Watch a latched toggle recording: end it at the cap, drop it if it ended elsewhere."""
        # Wait on the daemon's stop event, not time.sleep: the watcher ends with the daemon
        # instead of polling forever, and it never spins if something replaces time.sleep.
        while turn.latched and gen == self._toggle_gen:
            if self._stop_event.wait(_TOGGLE_POLL_S):
                return
            if gen != self._toggle_gen or not turn.latched:
                return
            recording, _busy = self._toggle_state()
            if not recording:
                turn.cancel()  # the recording ended another way (mic lost, shutdown)
                return
            if turn.expired(time.monotonic()):
                log.warning("Toggle dictation: the recording reached max_record_seconds "
                            "(%d s) and was stopped.", int(turn.max_seconds))
                with self._as_hold_source("daemon"):
                    self._on_hold_end()
                return

    @contextlib.contextmanager
    def _keyless_hold(self, source: str = "switch") -> Iterator[None]:
        """Mark the hold handlers called inside as a face switch's or biosignal's (#1020)."""
        local = self._keyless_local
        previous = getattr(local, "on", False), getattr(local, "source", None)
        local.on, local.source = True, source
        try:
            yield
        finally:
            local.on, local.source = previous

    def _is_keyless_hold(self) -> bool:
        return bool(getattr(self._keyless_local, "on", False))

    def _start_side_recording(self) -> object | None:
        """Open the shared recorder for a take that is not a hold (ask_human, Punch-In).

        Returns a token for `_stop_side_recording`, or None when the recorder is taken:
        a hold in progress, a capped clip waiting for its key-up, or another such take.
        A capped clip whose key-up is taken as lost is discarded, and said so.
        """
        assert self._recorder is not None
        with self._side_lock:
            with self._lock:
                busy = (
                    self._state.state == TrayState.RECORDING
                    or self._awaiting_capped_key_up()
                    or self._hold_closing
                    or self._side_take is not None
                )
                dropped = not busy and self._capped_clip
                if dropped:
                    self._capped_clip = False
                    self._capped_command_mode = False
            if busy:
                return None
            self._recorder.start()
            token = self._side_take = object()
        if dropped:
            log.warning("A dictation stopped at max_record_seconds was never released, so "
                        "it was not typed; it is discarded as a new recording starts.")
            self._notify_mic(
                "🎤 Dictation discarded",
                "A dictation stopped at max_record_seconds was never released, so it was "
                "not typed. It has been discarded so that the microphone can be used again.",
                actions=False,
            )
        return token

    def _awaiting_capped_key_up(self) -> bool:
        """True while a take the cap kept (#1020) still holds off other sources."""
        return self._capped_clip and time.monotonic() - self._capped_at < _CAPPED_KEY_UP_WAIT_S

    def _stop_side_recording(self, token: object) -> np.ndarray | None:
        """Stop the take ``token`` opened; None if a hold has taken the recorder since.

        Empty when the input device was lost part-way, as a dictation is discarded then:
        the first half of an answer or a correction can say the opposite of the whole.
        """
        assert self._recorder is not None
        with self._side_lock:
            if self._side_take is not token:
                return None  # the clip in the recorder is the user's dictation now
            self._side_take = None
            audio = self._recorder.stop()
            if getattr(self._recorder, "stream_interrupted", False) is not True:
                return audio
        # Outside the lock: a new hold waits on it, and a toast can be slow.
        log.warning("Input device lost while recording an answer or a re-speak; "
                    "discarding it.")
        self._notify_mic(
            "🎤 Microphone disconnected",
            "The input device stopped delivering audio while you were speaking, so that "
            "answer or correction was discarded. Check that it is connected, or choose "
            "another with: yazses audio use <name>",
            actions=False,
        )
        self._earcon.play("error")
        return audio[:0]

    @contextlib.contextmanager
    def _as_hold_source(self, source: str) -> Iterator[None]:
        """Name who is calling the hold handlers, unless an outer caller already has."""
        local = self._keyless_local
        previous = getattr(local, "source", None)
        local.source = previous or source
        try:
            yield
        finally:
            local.source = previous

    def _hold_source(self) -> str:
        return getattr(self._keyless_local, "source", None) or "key"

    def _hold_owner(self) -> HoldOwner:
        owner = self._hold_owner_state
        if owner is None:
            from yazses.handsfree.holdowner import HoldOwner

            with self._lock:
                if self._hold_owner_state is None:
                    self._hold_owner_state = HoldOwner()
                owner = self._hold_owner_state
        return owner

    def _claim_hold(self, leaked: int) -> bool:
        """Take the hold for the calling source; False while another source holds it."""
        from yazses.handsfree.holdowner import KEY_SOURCES

        source = self._hold_source()
        owner = self._hold_owner()
        autostop = self._autostop
        with self._lock:
            holder = owner.claim(
                source,
                # A take the cap kept (#1020) is still its source's hold: the state reads
                # IDLE, but another source's recording would discard it.
                recording=self._state.state == TrayState.RECORDING
                or self._awaiting_capped_key_up(),
                latched=autostop is not None and autostop.latched,
            )
        if holder is None:
            return True
        log.info("Press from %s ignored: a recording started by %s is open.", source, holder)
        # A character hotkey typed something first. Never under another key that is down:
        # its modifier would turn the backspace into a word delete.
        if leaked > 0 and self._injector is not None and holder not in KEY_SOURCES:
            try:
                self._injector.inject_backspaces(leaked)
            except Exception as exc:
                log.warning("Failed to clean %d leaked char(s): %s", leaked, exc)
        return False

    def _on_switch_hold_start(self, leaked: int = 0, source: str = "face") -> None:
        """Hold-start from a face switch: no keyboard key is down."""
        with self._keyless_hold(source):
            self._on_hold_start(leaked)

    def _on_switch_hold_end(self, source: str = "face") -> None:
        with self._keyless_hold(source):
            self._on_hold_end()

    def _on_switch_command_hold_start(
        self, leaked: int = 0, source: str = "face-command"
    ) -> None:
        with self._keyless_hold(source):
            self._on_command_hold_start(leaked)

    def _on_switch_command_hold_end(self, source: str = "face-command") -> None:
        with self._keyless_hold(source):
            self._on_command_hold_end()

    def _switches_paused(self) -> bool:
        """Has `handsfree pause` stopped the `[emg]` switch (ADR-v2-148)?"""
        if self._handsfree_safety is None:
            return self._handsfree_switches_paused
        return self._handsfree_paused()

    def _on_emg_hold_start(self, leaked: int = 0) -> None:
        """Hold-start from an `[emg]` device: refused while paused, and no key is down."""
        self._emg_start(lambda: self._on_switch_hold_start(leaked, "emg"),
                        lambda: self._on_switch_hold_end("emg"))

    def _on_emg_command_hold_start(self, leaked: int = 0) -> None:
        self._emg_start(lambda: self._on_switch_command_hold_start(leaked, "emg"),
                        lambda: self._on_switch_command_hold_end("emg"))

    def _emg_start(self, begin: Callable[[], None], end: Callable[[], None]) -> None:
        hold = self._emg_hold
        if hold is not None and not hold.start(begin, end):
            log.info("EMG squeeze ignored: hands-free input is paused.")

    def _on_emg_hold_end(self) -> None:
        # A release with nothing held (refused, or already ended by a pause) does nothing,
        # so it can never end a recording the keyboard started.
        if self._emg_hold is not None:
            self._emg_hold.release()

    def _on_emg_command_hold_end(self) -> None:
        self._on_emg_hold_end()

    def _on_command_hold_start(self, leaked: int) -> None:
        """Hold-start for the dedicated command key — arm force-command mode."""
        if self._toggle is not None and self._toggle.latched:
            # A toggle dictation is open: this hold would turn it into a command and its
            # release would end it. The dictation key ends it; this press does nothing.
            self._command_press_ignored = True
            log.info("Command key ignored: a toggle dictation is open; press the "
                     "dictation key to stop it.")
            return
        # A biosignal squeeze ignored above ends through `_on_hold_end`, never consuming
        # the flag: left set, it would swallow this press's release.
        self._command_press_ignored = False
        with self._as_hold_source("command-key"):
            if not self._claim_hold(leaked):
                return  # before `_command_mode`: the open hold stays what it was
            self._command_mode = True
            self._on_hold_start(leaked)

    def _on_command_hold_end(self) -> None:
        """Hold-end for the command key. `_on_hold_end` consumes _command_mode."""
        if self._command_press_ignored:
            self._command_press_ignored = False
            return
        with self._as_hold_source("command-key"):
            self._on_hold_end()

    def _on_hold_start(self, leaked: int) -> None:
        # A face switch or biosignal hold, not a key (#1020): see `_keyless_hold`.
        keyless = self._is_keyless_hold()
        stopping = getattr(self, "_stop_event", None)
        if stopping is not None and stopping.is_set() is True:
            return  # shutting down: a new recording could never be typed
        if not self._claim_hold(leaked):
            return
        # Bursts stay ordered: a capped burst still being transcribed on its own thread
        # finishes before this one opens the microphone.
        self._join_cap_thread()
        if self._autostop is not None and self._autostop.press(time.monotonic()):
            self._hold_owner().opened()
            return  # a second tap while latched: its release ends the turn
        self._hold_start_failed = False
        if self._hesitation is not None:
            self._hesitation.reset()  # ADR-v2-101: each turn's filled-pause verdict starts empty
        if self._predict is not None:
            # ADR-v2-016: a completion still being generated for the previous burst is
            # stale now. An offered one survives -- this burst may be its "accept".
            self._predict.begin_burst()
        # Barge-in: a new hold during read-back cancels TTS playback immediately
        # so the user's speech is never recorded over the spoken transcript. The
        # sequence is bumped first and under the lock, so a read-back that has been
        # requested but whose worker has not run yet is cancelled too -- that is the
        # common case, not the exotic one, because a user dictating a second
        # sentence re-holds the key before the worker is ever scheduled.
        proofback = getattr(self, "_proofback", None)
        if self._tts is not None:
            with self._lock:
                self._readback_seq += 1
                reading = self._state.state == TrayState.READBACK
            # Interruptible Proofreading (ADR-v2-108): read the clock BEFORE the cancel,
            # so the word identified is the one playing when the key went down.
            if proofback is not None:
                self._proofback_barge_in(proofback, reading)
            try:
                self._tts.cancel()
            except Exception:
                pass  # best effort: a failed cancel must not break the hold
        elif proofback is not None:
            proofback.disarm()
        with self._lock:
            self._state.state = TrayState.RECORDING
            self._hold_owner().opened()
            self._hold_seq += 1
            self._cap_seq = self._hold_seq
            self._hold_keyless = keyless
            # A new press means the key or switch of a capped hold came up, even if
            # its release never reached us: that release must not swallow this one.
            self._hold_capped = False
            dropped, self._capped_clip = self._capped_clip, False
            self._hold_closing = False  # this hold reads RECORDING instead
            self._capped_command_mode = False
        # After the state reads RECORDING, so no new side take can open in between:
        # this hold now owns the recorder, and a running side take must not stop it.
        with self._side_lock:
            self._side_take = None
        if dropped:
            # The key-up of a capped keyboard hold never arrived. Its clip is not typed
            # now: the key that is down at this moment would turn the text into
            # shortcuts. `recorder.start()` below discards it.
            log.warning("A dictation stopped at max_record_seconds was never released, so "
                        "it was not typed; it is discarded as a new recording starts.")
        log.info("Recording started (cleaning up %d leaked char(s))", leaked)
        # The eyes-free counterpart of the tray turning green. Non-blocking.
        self._earcon.play("recording_start")

        # "No text target" guard: detect (off the hot path, so recording onset isn't
        # delayed) whether the focused element accepts text. Drives the yellow tray state
        # and lets _on_hold_end save to the clipboard instead of typing into the wrong place.
        self._detect_target_async()

        # Screen-Grounded Dictation (ADR-v2-051): read the focused window's labels on a
        # background thread now, so its terms are ready to prime this burst's decode.
        # Off by default; never blocks recording onset.
        if self._config.screengrounded.enabled:
            self._begin_screen_terms()

        # Glance-Type: focus the looked-at window now (while the user is looking
        # at their target) so this burst's injection lands there. Best-effort.
        # With only deixis on (route_dictation off), snapshot the decision
        # without focusing so "close this" still knows the looked-at window.
        if self._gaze_targeter is not None:
            if self._handsfree_paused():
                # `handsfree pause` with the global stop on: no sample, no focus change, and
                # no earlier hold's target left for a deixis command to act on.
                self._gaze_targeter.forget()
            else:
                try:
                    self._gaze_targeter.retarget(
                        activate=self._config.gaze.route_dictation
                    )
                except Exception as exc:
                    log.warning("Gaze retarget failed: %s", exc)
                if getattr(self._gaze_targeter, "last_activated", False) is True:
                    self._forget_typed_text()
        if leaked > 0 and self._injector is not None:
            try:
                self._injector.inject_backspaces(leaked)
            except Exception as exc:
                log.warning("Failed to clean %d leaked char(s): %s", leaked, exc)

        stream_live = (
            self._stream_engine is not None
            and self._config.streaming.enabled
            and not self._command_mode  # commands never stream-type live
        )
        if stream_live and self._config.staged.enabled:
            # Staged mode promises nothing is typed before a commit, and a partial is
            # typed text: taking it back afterwards is too late for a terminal. The
            # burst takes the batch path, so no partial is produced at all.
            stream_live = False
            self._warn_feature_inert(
                "streaming",
                "[staged] holds text until you commit it, so no live partials are typed",
            )
        if stream_live:
            assert self._stream_engine is not None
            self._stream_engine.start()
            # Seed with pre-speech padding so voice onset isn't lost
            if self._padding_buffer is not None:
                padding = self._padding_buffer.get()
                if padding.size > 0:
                    self._stream_engine.push(padding)
            self._stream_injector = StreamingInjector(
                self._active_injector(), may_erase=self._may_erase_partials)
            self._poll_stop = threading.Event()
            stop = self._poll_stop
            self._poll_thread = threading.Thread(
                target=self._partial_poll_loop,
                args=(stop,),
                daemon=True,
                name="partial-poll",
            )
            self._streaming_active = True
            self._poll_thread.start()
            if self._config.redaction.enabled and self._config.redaction.mode == "mask":
                self._warn_feature_inert(
                    "streaming",
                    "[redaction] masks the finished text, and a live partial would show a "
                    "secret before it could be masked, so text is typed on release",
                )

        if self._recorder is not None:
            try:
                self._recorder.start()
            except Exception as exc:
                log.error("Microphone unavailable: %s", exc)
                self._hold_start_failed = True
                self._streaming_active = False
                if self._poll_stop is not None:
                    self._poll_stop.set()
                # Tear down what this handler started above rather than rely on a
                # release to do it: the decode loop re-decodes its buffer once per
                # interval until told to stop, and the injector belongs to a burst
                # that will never commit (a stray release returns before taking it).
                if self._stream_engine is not None:
                    self._stream_engine.request_stop()
                if self._stream_injector is not None:
                    self._stream_injector.cancel()
                    self._stream_injector = None
                with self._lock:
                    self._state.last_error = f"Microphone unavailable: {exc}"
                    self._state.state = self._resting_state()
                # The user is holding the key right now and nothing is happening.
                # Before this, that produced a log line and a blue idle badge.
                from yazses.system.diagnosis import CAPTURE

                self._report_failure(exc, CAPTURE)
                return

        # `[stt] idle_unload_s` (ADR-029): after the recorder is already running, so
        # capture never waits on it. Restarts the model's keep-alive, or -- if an idle
        # unload released it -- starts the reload in the background while the user
        # speaks. A no-op on a default install.
        self._prefetch_stt_engine()

    # Evdev/ydotool keycodes for the hold-to-talk hotkeys (Linux input-event-codes;
    # ydotool uses the same numbers). Mirrors platform/linux/hotkey.py's keymap.
    _HOTKEY_KEYCODES = {
        "space": 57, "right_ctrl": 97, "left_ctrl": 29, "right_alt": 100,
        "left_alt": 56, "right_meta": 126, "left_meta": 125,
        "right_shift": 54, "left_shift": 42,
    }

    def _hotkey_release_codes(self) -> set:
        """The evdev keycodes to synth-release on hold-end: the dictation hotkey
        plus the command key (if configured), resolved from names. Pure."""
        names = {
            (self._config.hotkey.key or "").strip(),
            (self._config.hotkey.command_key or "").strip(),
        }
        default = getattr(self._platform, "default_hotkey", "right_alt")
        codes = set()
        for name in names:
            if name in ("", "auto"):
                name = default
            code = self._HOTKEY_KEYCODES.get(name)
            if code is not None:
                codes.add(code)
        return codes

    def _release_hotkey_modifier(self) -> None:
        """Synthesise a key-up for the hold-to-talk key(s) so the compositor's
        view matches reality.

        yazses reads the physical input device, so it reliably knows the hold
        ended — but GNOME Wayland's mutter intermittently drops the *same* key-up
        for modifier events, leaving right_alt logically held: the next Space
        becomes Alt+Space (the window menu whose first item is 'Take Screenshot')
        and typed letters mangle through the AltGr layer. Sending a synthetic
        key-up via ydotool forces mutter to release it. Runs on every hold-end
        (dictation OR silent discard). Best-effort: Linux-only, never raises.

        Only spawns ydotool when ydotoold's socket is actually present. Without a
        running ydotoold the ``ydotool`` client ``abort()``s (SIGABRT), which the
        desktop's crash reporter (Apport) surfaces as a "ydotool has stopped
        unexpectedly" dialog on every hold-end. This synthetic key-up is a GNOME
        Wayland/mutter workaround anyway — X11 delivers the real key-up itself, so
        skipping it there (where there is no ydotoold) is both safe and correct.
        """
        import os as _os
        import sys as _sys

        if _sys.platform != "linux":
            return
        # Don't fire real key events (or spawn ydotool) inside the test suite.
        if _os.environ.get("PYTEST_CURRENT_TEST"):
            return
        try:
            codes = self._hotkey_release_codes()
            if not codes:
                return
            # ydotool aborts (→ Apport crash dialog) when ydotoold isn't running;
            # only invoke it when its socket exists (i.e. it will actually work).
            from yazses.inject.auto import ydotool_ready

            if not ydotool_ready():
                return
            from yazses.inject.ydotool import release_keycodes

            release_keycodes(codes, timeout=3)
        except Exception:  # pragma: no cover - best-effort, environment dependent
            log.debug("hotkey-modifier release (best-effort) failed", exc_info=True)

    def _release_hotkey_modifier_overlapped(self) -> None:
        """Run `_release_hotkey_modifier` alongside the decode instead of before it.

        On a ydotool session the release is a process spawn plus ydotool's 12 ms key
        delay per key-up, and it used to sit in series in front of transcription on
        every burst. Nothing in the non-streaming pipeline sends a keystroke before the
        decode has produced text, so the release can run while the decode does, as
        long as every keystroke waits for it: `_await_hotkey_release` is called from
        `_active_injector` (which every post-hold-end injection path goes through),
        right after the decode, and when `_on_hold_end` returns. The ordering the
        release exists for -- key-up *before* any typed text -- is therefore kept.

        With streaming partials on screen it stays synchronous: an early return
        cancels them with backspaces through a `StreamingInjector` that does not go
        through `_active_injector`, and those must not race a held Alt.
        """
        if getattr(self, "_stream_injector", None) is not None:
            self._release_hotkey_modifier()
            return
        thread = threading.Thread(
            target=self._release_hotkey_modifier, name="hotkey-release", daemon=True
        )
        self._hotkey_release_thread = thread
        thread.start()

    def _await_hotkey_release(self) -> None:
        """Block until the hold-end hotkey release (if one is running) has finished.

        Bounded: `release_keycodes` has its own 3 s timeout, which is no longer than the
        synchronous call this replaced could already take.
        """
        thread = getattr(self, "_hotkey_release_thread", None)
        if thread is None or thread is threading.current_thread():
            return
        thread.join()
        if getattr(self, "_hotkey_release_thread", None) is thread:
            self._hotkey_release_thread = None

    def _on_record_cap(self) -> None:
        """The dictation recording reached `max_record_seconds` (#1020). Stream thread.

        Called once per recording by the recorder's audio callback, which must not block
        and must not stop its own stream, so the hold is ended on a thread of its own.
        The burst number is read here, not on that thread, so a cap can only ever end
        the burst it belongs to; None means a release has already taken it.
        """
        seq = self._cap_seq
        if seq is None:
            return
        thread = threading.Thread(
            target=self._end_capped_hold, args=(seq,), daemon=True, name="record-cap",
        )
        self._cap_thread = thread
        thread.start()

    def _join_cap_thread(self) -> None:
        """Wait for a running `_end_capped_hold`, unless this is that thread."""
        thread = self._cap_thread
        if thread is not None and thread is not threading.current_thread():
            thread.join()

    def _bursts_in_flight(self) -> InFlight:
        # Created on first use, so a partly built daemon has one too. `setdefault` is
        # atomic: two threads ending their first bursts cannot each keep their own.
        return self.__dict__.setdefault("_bursts", InFlight())

    @_in_flight
    def _end_capped_hold(self, seq: int) -> None:
        """End a hold-to-talk recording that reached `max_record_seconds` (#1020).

        The recorder used to keep the microphone open and drop every sample past the cap
        until the hold ended, which a stuck key or a face resting past its release
        threshold might never do. Now the microphone closes here, in every case.

        * A keyboard hold keeps its clip: the key is still down, and text typed under a
          held Right Ctrl or Right Alt becomes shortcuts, so the key-up transcribes and
          types it on the listener thread, as every release does.
        * A face-switch or biosignal hold holds no key, and a tap-latched hands-free turn
          has already been released: those are transcribed and typed now, through the
          release path, and a switch's own later release is a no-op.
        * A latched toggle recording is left to its cap watcher (`_toggle_watch`), which
          ends it at the same age; toggle behaviour is unchanged.
        """
        toggle = self._toggle
        if toggle is not None and toggle.latched:
            return
        autostop = self._autostop
        with self._lock:
            if seq != self._cap_seq or self._state.state != TrayState.RECORDING:
                return  # that burst already ended (released, paused, shut down)
            self._cap_seq = None
            tapped = autostop is not None and autostop.latched
            if autostop is not None:
                autostop.cancel()  # under the lock: its watcher must not also end the turn
            at_once = self._hold_keyless or tapped
            if at_once:
                self._hold_capped = self._hold_keyless
            else:
                self._capped_clip = True
                self._capped_at = time.monotonic()
                self._capped_command_mode, self._command_mode = self._command_mode, False
                self._state.state = self._resting_state()
        cap_s = int(self._config.audio.max_record_seconds)
        if at_once:
            log.warning("Hold-to-talk: the recording reached max_record_seconds (%d s) and "
                        "was stopped; transcribing it now.", cap_s)
            self._on_hold_end(from_cap=True)
            return
        log.warning("Hold-to-talk: the recording reached max_record_seconds (%d s); the "
                    "microphone is closed and the text is typed when the key is released.",
                    cap_s)
        # The live partials stop with the microphone; the key-up commits what they typed.
        self._streaming_active = False
        if self._poll_stop is not None:
            self._poll_stop.set()
        if self._stream_engine is not None:
            self._stream_engine.request_stop()
        if self._recorder is not None:
            self._recorder.close_stream()
        self._earcon.play("recording_stop")

    def _take_capped_release(self) -> bool:
        """True, once, for the switch release of a hold the cap already ended (#1020)."""
        with self._lock:
            capped, self._hold_capped = self._hold_capped, False
        return capped

    @_in_flight
    def _on_hold_end(self, *, from_cap: bool = False) -> None:
        # `from_cap`: called by `_end_capped_hold` (#1020), not by a key or switch release.
        # A face switch's or biosignal's release, not a key's: see `_keyless_hold`.
        keyless = self._is_keyless_hold()
        capped_clip = False
        if not from_cap and self._hold_source() != "daemon":
            owner = self._hold_owner()
            with self._lock:
                foreign = owner.drop_release(
                    self._hold_source(),
                    recording=self._state.state == TrayState.RECORDING,
                )
            if foreign:
                log.info("Release from %s ignored: it did not start this recording.",
                         self._hold_source())
                return
        if not from_cap:
            if keyless:
                if self._take_capped_release():
                    # `_end_capped_hold` already stopped and transcribed this hold.
                    log.info("Hold released after max_record_seconds ended it; nothing to do.")
                    return
                if self._capped_clip:
                    # A keyboard take waits for its own key-up; typing it on this release
                    # could put it under a key that is still held.
                    log.info("Switch released while a dictation stopped at "
                             "max_record_seconds waits for its key-up; nothing to do.")
                    return
            else:
                with self._lock:
                    capped_clip, self._capped_clip = self._capped_clip, False
                    if capped_clip:
                        self._hold_closing = True  # the kept clip is still in the recorder
                if capped_clip:
                    self._join_cap_thread()  # it may still be closing the stream
                    self._command_mode = self._capped_command_mode
                    self._capped_command_mode = False
        if (
            not from_cap and not capped_clip
            and self._autostop is not None and self._autostop_defer_end()
        ):
            return  # a tap: keep recording until the speaker stops
        # A release can arrive with no burst in progress: a hands-free switch delivers it even
        # when the safety gate refused the press (facegesture/switches.py), and a microphone
        # that failed to open leaves the state IDLE. The hot-path cleanup below still runs --
        # it releases a held modifier -- but transcription must not: the recorder once handed
        # back the previous clip and the last dictation was typed again, three times in a row.
        late_switch = False
        with self._lock:
            in_burst = self._state.state == TrayState.RECORDING
            self._cap_seq = None  # a cap still pending for this burst must not end it too
            if not from_cap:
                # The cap may have taken this burst after the checks above and before this
                # lock (inside `_autostop_defer_end`, say). Take its result here, under the
                # same lock the cap takes the burst under, so nothing slips between them.
                if keyless:
                    late_switch = self._hold_capped or self._capped_clip
                    self._hold_capped = False
                elif not capped_clip and self._capped_clip:
                    capped_clip, self._capped_clip = True, False
                    self._hold_closing = True
                    self._command_mode = self._capped_command_mode
                    self._capped_command_mode = False
        if late_switch:
            # The cap is transcribing this hold itself (or a keyboard take waits for its
            # key-up): this release has nothing left to do.
            log.info("Hold released as max_record_seconds ended it; nothing to do.")
            return
        if capped_clip:
            self._join_cap_thread()  # it may still be closing the stream
            in_burst = True  # the clip the cap kept; its earcon played at the cap
            log.info("Key released after max_record_seconds; transcribing the kept take...")
        elif in_burst:
            self._earcon.play("recording_stop")
            log.info("Recording stopped, transcribing...")
        else:
            log.info("Hold released with no recording in progress; nothing to transcribe.")

        # Force the compositor to release the hold-to-talk key NOW, before the
        # (slow) transcription, and regardless of whether this burst ends in an
        # injection or a silent discard. Fixes stuck right_alt → Alt+Space window
        # menu / screenshots on GNOME Wayland. Best-effort; never breaks dictation.
        # Overlapped with the decode; every keystroke below waits for it to finish.
        self._release_hotkey_modifier_overlapped()

        # Consume the dedicated-command-key flag for this burst (reset for next).
        command_mode = self._command_mode
        self._command_mode = False

        # Stop streaming poll before touching the injector state
        self._streaming_active = False
        if self._poll_stop is not None:
            self._poll_stop.set()
        if self._poll_thread is not None:
            # Deliberately short, and deliberately not relied upon. The thread can
            # be inside an injection subprocess whose own timeout is far longer
            # than any join we would want on the hold-release hot path, so this
            # join *will* sometimes return with the thread still alive. Ordering
            # is guaranteed by StreamingInjector's lock and seal instead: a late
            # partial is dropped rather than typed after the final text.
            self._poll_thread.join(timeout=1.0)
            self._poll_thread = None
        # Stop the engine's decode loop too. Only commit() used to end it, so any
        # burst that returned early below (silent discard, cocktail gate, no
        # recorder) left the loop re-decoding its frozen buffer once per interval
        # forever — one leaked Whisper decode per second, per discarded burst,
        # surviving until the process exited. Non-blocking so hold-release stays
        # on the hot path; commit() still joins before the final decode.
        if self._stream_engine is not None:
            self._stream_engine.request_stop()

        if self._recorder is None or self._engine is None or self._injector is None:
            with self._lock:
                self._hold_closing = False
            self._await_hotkey_release()
            return
        if not in_burst and (
            self._side_take is not None or not getattr(self._recorder, "has_clip", True)
        ):
            # The unpaired release: no burst, nothing captured -- or what the recorder
            # holds is an `ask_human` / Punch-In take, which must not be typed. Not a
            # silent clip either -- counting it as one would feed the adaptive VAD a 0.0
            # and the silent streak a miss. (A recorder that cannot say whether it holds
            # a clip is treated as before.)
            self._await_hotkey_release()
            return
        with self._lock:
            # `[stt] idle_unload_s` (ADR-029): when the model is still coming back from
            # an idle unload, the first words will be late, and the tray says why rather
            # than sitting on "transcribing". `_on_stt_engine_loaded` turns it back into
            # TRANSCRIBING when the load ends, success or failure. Always False on a
            # default install.
            self._state.state = (
                TrayState.LOADING if self._stt_reload_pending() else TrayState.TRANSCRIBING
            )
            # Until `recorder.stop()` below, a side take would restart the recorder
            # and discard this clip.
            self._hold_closing = True

        stream_injector = self._stream_injector
        self._stream_injector = None

        # Interruptible Proofreading (ADR-v2-108): a target armed by this burst's
        # barge-in applies to this burst and no other. Taken here, so a burst that
        # turns out to be a command, a discard or a gated utterance consumes it too.
        _proofback = getattr(self, "_proofback", None)
        proof_target = _proofback.take_armed() if _proofback is not None else None

        # Learning corpus event accumulated across the pipeline; written once in
        # the finally block when capture is enabled. None-safe and never blocking.
        event: dict = {"ts": time.time(), "model": self._config.stt.model}
        clip: np.ndarray | None = None
        sample_rate = self._config.audio.sample_rate
        # Set by the pipeline's `except` handler. Declared here because the `finally`
        # reads it on every burst, including the ones that never raise.
        pipeline_failed = False
        # Set when an injection failed at a point where some of the text may already be
        # on screen (a paced burst that typed its first clauses, or a streaming commit).
        # Only the wording of the "not typed" notice depends on it.
        inject_maybe_partial = False
        # Dictation that is being shaped and has not reached the window yet.
        # `event["injected"]` is already True by then, so it cannot say this.
        unsent_dictation = False
        # Staged bursts a spoken commit took out of the buffer that have not reached
        # the window (or the clipboard) yet. The `finally` puts them back.
        undelivered_chunks: list[str] = []

        try:
            try:
                audio = self._recorder.stop()
            finally:
                with self._lock:
                    self._hold_closing = False

            # Modifier hotkeys start recording on key-down, so voice onset is
            # already in `audio`. (The old code pushed this recording into the
            # ring buffer and then prepended that same tail to its own front,
            # which corrupted the start rather than recovering onset.)
            padded = audio

            clip = padded
            event["audio_secs"] = padded.size / sample_rate
            event["level"] = float(np.abs(padded).mean()) if padded.size else 0.0

            # The input device vanished while the key was held (unplugged, or the OS
            # reassigned it). What is left is a truncated or empty buffer whose low level
            # says nothing about the room, so it is neither a "silent" take nor a lesson
            # for the adaptive VAD and the auto-retune: both would be taught that the
            # room is quiet and lower a threshold the user set on purpose. A recorder that
            # cannot say (older doubles, other backends) is treated as before.
            if getattr(self._recorder, "stream_interrupted", False) is True:
                event["discard_reason"] = "device_lost"
                device = getattr(self._recorder, "current_device_name", None)
                log.warning(
                    "Input device lost while recording (%s) -- discarding this take; it "
                    "says nothing about the room's noise level.",
                    device or "unknown device",
                )
                self._notify_mic(
                    "🎤 Microphone disconnected",
                    (f"'{device}'" if device else "The input device")
                    + " stopped delivering audio while you were speaking, so that "
                    "dictation was discarded. Check that it is connected, or choose "
                    "another with: yazses audio use <name>",
                    actions=False,
                )
                self._earcon.play("error")
                if stream_injector is not None:
                    stream_injector.cancel()
                return

            # The stream stayed open and delivered nothing. There is no level to compare
            # with the gate, so it is not "silent": retuning could not help and the
            # adaptive VAD must not learn from it. It still counts toward the streak, so
            # auto-heal can move capture back to the last device that worked.
            if getattr(self._recorder, "stream_stalled", False) is True:
                event["discard_reason"] = "stream_stalled"
                device = getattr(self._recorder, "current_device_name", None)
                log.warning(
                    "Microphone stream stalled (%s): no audio samples arrived -- "
                    "discarding this take.",
                    device or "unknown device",
                )
                healed_to = self._note_silent_discard(toast=False)
                if self._config.audio.silent_streak_notify:
                    remedy = (
                        f"Capture was switched back to '{healed_to}'."
                        if healed_to
                        else "Reconnect it, or choose another with: yazses audio use <name>"
                    )
                    self._notify_mic(
                        "🎤 Microphone delivered no audio",
                        (f"'{device}'" if device else "The input device")
                        + " opened but its stream stalled, so nothing was recorded. "
                        + remedy,
                        actions=False,
                    )
                self._earcon.play("error")
                if stream_injector is not None:
                    stream_injector.cancel()
                return

            # VAD. Accessibility Continuum — Whisper/Low-Effort Mode lowers the VAD
            # threshold so quiet speech isn't gated as silence (ADR-v2-012). Guarded
            # so it can never break the gate; off by default → base threshold.
            acc = self._config.accessibility
            try:
                from dataclasses import replace

                from yazses.continuum.whisper_mode import effective_vad_threshold
                eff = effective_vad_threshold(acc.vad_threshold, self._config.continuum)
                if eff != acc.vad_threshold:
                    acc = replace(acc, vad_threshold=eff)
            except Exception:
                acc = self._config.accessibility
            # Acoustic Context Profiles (ADR-v2-039): in a room whose floor sits close to the
            # gate, hold a flat-noise burst to a slightly higher gate. In-memory only (the
            # configured threshold and config.toml are untouched); the gate stays within
            # [configured, 1.5 x configured] and 2 x the burst's own floor; a burst with
            # speech-like dynamics keeps the configured gate. Off by default, imported only
            # when on. Skipped when Whisper Mode has lowered the gate: that user asked for
            # quiet speech to pass, and the two must not fight. A failure means the gate
            # the user configured, never a crash.
            configured_gate = acc.vad_threshold
            if (
                self._config.acoustic_profiles.enabled
                and configured_gate == self._config.accessibility.vad_threshold
            ):
                try:
                    from dataclasses import replace

                    if self._acoustic is None:
                        from yazses.acoustic.gate import AcousticGate

                        self._acoustic = AcousticGate(self._config.acoustic_profiles.min_stable)
                    verdict = self._acoustic.decide(padded, sample_rate, configured_gate)
                    event["acoustic_scene"] = verdict.scene
                    if verdict.gate != configured_gate:
                        acc = replace(acc, vad_threshold=verdict.gate)
                except Exception:
                    log.debug("Acoustic profile failed; using the configured gate.",
                              exc_info=True)
                    acc = self._config.accessibility
            if is_silent_calibrated(padded, acc):
                level = float(np.abs(padded).mean()) if padded.size else 0.0
                if level >= configured_gate:
                    # Only the profile's higher gate refused this burst: it is flat noise at
                    # the room floor, not a quiet or dead microphone. So it must not feed the
                    # silent-streak notice or the auto-retune (which would lower and PERSIST
                    # the threshold), and it plays no more than the usual "nothing typed" cue.
                    event["discard_reason"] = "acoustic_floor"
                    log.info(
                        "Flat room noise -- discarding (level %.4f under the room-adjusted "
                        "gate %.4f; your configured vad_threshold is %.4f).",
                        level, acc.vad_threshold, configured_gate,
                    )
                    self._earcon.play("error")
                    if stream_injector is not None:
                        stream_injector.cancel()
                    return
                event["discard_reason"] = "silent"
                log.info(
                    "Silent audio -- discarding (level %.4f < vad_threshold %.4f; "
                    "run 'yazses mic-level --set' to retune).",
                    level,
                    acc.vad_threshold,
                )
                # A run of these is the "dictation silently stopped writing" symptom
                # (mic switched to a dead/quiet source): auto-heal + notify the user.
                self._adaptive_vad.observe_discard(level)
                self._maybe_retune_threshold(acc.vad_threshold)
                self._note_silent_discard()
                # Nothing was heard, so nothing will be typed. Without a screen this is
                # indistinguishable from a slow transcription, and the user waits for
                # text that is never coming.
                self._earcon.play("error")
                if stream_injector is not None:
                    stream_injector.cancel()
                return

            unfiltered = padded  # Voice Guard judges the burst as heard, not as filtered
            # Cocktail Filter: drop frames that aren't the enrolled target speaker
            # before STT, so an interfering voice never enters the transcript.
            padded = self._maybe_cocktail_gate(padded)
            if padded.size == 0:
                event["discard_reason"] = "cocktail_gated"
                log.info("Cocktail Filter gated out all audio (no target speaker).")
                if stream_injector is not None:
                    stream_injector.cancel()
                return

            # Speech-presence check (#598). Cleared the energy gate, but is any of it speech?
            # Whisper answers a burst of fan noise with the words it was primed with, and
            # those would be typed. Fails open; exempt in the modes built for voices a
            # general detector under-hears. Metrics only in the log, never audio or text.
            # Whisper Mode is read from `configured_gate` (the gate before Acoustic Context
            # Profiles), not from `acc`: a profile-raised gate is not Whisper Mode and must
            # not exempt the burst from this check.
            wm_cfg = self._config.whispermode
            # Tri-state, kept for the prompt-echo check after decode: only `False` (speech
            # positively found) lets a transcript that echoes the prompt be typed.
            no_speech_verdict = (
                speech_verdict(padded, sample_rate)
                if speech_check_applies(
                    enabled=acc.speech_presence_check,
                    whisper_mode=configured_gate != self._config.accessibility.vad_threshold,
                    dysfluency_friendly=acc.dysfluency_friendly,
                    sotto_voce=wm_cfg.enabled and wm_cfg.command_channel,
                )
                else None
            )
            if no_speech_verdict is True:
                # Pitch-Contour Gestures (ADR-v2-103): a hum gets its check before this
                # discard. No-op while `[contour]` is off.
                if self._contour_gesture(padded, sample_rate, None, event):
                    if stream_injector is not None:
                        stream_injector.cancel()
                    return
                event["discard_reason"] = "no_speech"
                log.info(
                    "No speech in a %.1fs burst (level %.4f cleared vad_threshold %.4f, "
                    "but the speech detector found none) -- discarding.",
                    padded.size / sample_rate,
                    float(np.abs(padded).mean()),
                    acc.vad_threshold,
                )
                self._earcon.play("error")
                if stream_injector is not None:
                    stream_injector.cancel()
                return

            # Voice Guard (ADR-v2-018): refuse a burst that is not the enrolled speaker
            # before it is decoded, so no text from it exists to type. Logs the reason
            # (a similarity score), never words. Dormant unless `[voiceguard] enabled`.
            voiceguard_refusal = self._voiceguard_refusal(unfiltered)
            if voiceguard_refusal is not None:
                event["discard_reason"] = "voiceguard_rejected"
                log.info("Voice Guard refused the burst: %s.", voiceguard_refusal)
                self._earcon.play("error")
                if stream_injector is not None:
                    stream_injector.cancel()
                return

            # Sotto-voce command channel (ADR-v2-100, DualVoice pattern): a
            # *whispered* burst is a command, voiced speech dictates. Purely
            # acoustic (no F0 in whisper), so it can never fire on normal
            # speech louder than the VAD gate. Guarded: detection failure
            # means dictation, never a crash.
            wm = self._config.whispermode
            if not command_mode and wm.enabled and wm.command_channel:
                try:
                    from yazses.whispermode.detect import burst_is_whispered

                    if burst_is_whispered(
                        padded, sample_rate,
                        voicing_max=wm.voicing_max, tilt_min=wm.tilt_min,
                    ):
                        command_mode = True
                        event["whispered"] = True
                        log.info("Sotto-voce: whispered burst → command mode.")
                except Exception:
                    log.debug("Whisper detection failed; treating as voiced.",
                              exc_info=True)

            # The injector exists only if streaming was on when this hold began, and it
            # is what put partials on screen. Not the live config flag: turned off over
            # IPC mid-hold, that typed the whole text again after the partials.
            use_streaming = self._stream_engine is not None and stream_injector is not None

            # Involuntary-vocalization excision (ADR-v2-102): silence an isolated cough /
            # sneeze / throat-clear in the burst so Whisper never turns it into a ghost word.
            # Off by default, imported only when on; with nothing flagged `padded` is returned
            # unchanged. Guarded: detection failure means the original audio, never a crash.
            if self._config.involuntary.enabled and not use_streaming:
                try:
                    from yazses.involuntary.audio import excise_involuntary_audio

                    padded, iv_spans = excise_involuntary_audio(padded, sample_rate)
                    if iv_spans:
                        event["involuntary_excised"] = len(iv_spans)
                        log.info("Involuntary excision: silenced %d span(s).", len(iv_spans))
                except Exception:
                    log.debug("Involuntary excision failed; using original audio.",
                              exc_info=True)

            bias_prompt = self._effective_initial_prompt()

            # Prepend a short silence lead-in so faster-whisper doesn't drop the
            # opening word on an abrupt onset. Done here (after the VAD gate) so
            # the added zeros never lower the measured level and cause a false
            # "silent" discard. Streaming commits its own buffer, so skip there.
            decode_audio = padded
            lead_ms = self._config.accessibility.pre_speech_padding_ms
            if lead_ms > 0:
                lead = np.zeros(
                    int(lead_ms * self._config.audio.sample_rate / 1000),
                    dtype=padded.dtype,
                )
                decode_audio = np.concatenate([lead, padded])

            # Noise-suppression front-end (ADR-v2-015): identity passthrough when
            # off/unavailable; never raises. Improves STT input in noisy rooms.
            try:
                from yazses.denoise.frontend import apply_denoise
                decode_audio = apply_denoise(
                    decode_audio, self._config.denoise, self._config.audio.sample_rate
                )
            except Exception:
                pass  # best effort: no denoised copy, the original audio is used

            audio_secs = padded.size / self._config.audio.sample_rate
            # Prosody Ink (batch only) needs per-word timestamps; capture them on
            # the non-streaming path when [prosody] enabled, else use the fast
            # path so non-prosody users never pay the word_timestamps cost.
            prosody_words: list[Word] = []
            want_prosody = self._config.prosody.enabled and not use_streaming
            # Confidence Ink (ADR-v2-001) also needs the word-timestamps path for
            # per-word probabilities; share the same decode as prosody.
            want_confidence = self._config.confidence.enabled and not use_streaming
            # Echo (ADR-v2-119) replays *your own audio* for a chosen word, so it needs
            # the same per-word timestamps: the char->time index is built from them.
            # Joining this OR rather than decoding twice is the whole cost of the
            # feature — a user with prosody or Confidence Ink already on pays nothing.
            want_echo = self._config.echo.enabled and not use_streaming
            # Re-Ask (ADR-v2-077) reads the same per-word probabilities.
            want_reask = self._config.reask.enabled and not use_streaming
            # Prosodic Auto-Punctuation (ADR-v2-104) reads the same word gaps.
            want_prosodypunct = self._config.prosodypunct.enabled and not use_streaming
            want_words = (want_prosody or want_confidence or want_echo or want_reask
                          or want_prosodypunct)
            # Speech translation (ADR-v2-014): X→English via Whisper's translate task
            # when [translate] is enabled (whisper backend, target en). None → normal.
            try:
                from yazses.translate.mode import inactive_reason, translation_task
                stt_task = translation_task(self._config.translate)
                # Enabled-but-inert is indistinguishable from "translation isn't
                # working" unless we say so. Once per process, not per burst.
                if stt_task is None:
                    self._warn_feature_inert(
                        "translate", inactive_reason(self._config.translate)
                    )
            except Exception:
                stt_task = None
            t_decode = time.monotonic()
            if use_streaming:
                assert self._stream_engine is not None
                try:
                    text = self._stream_engine.commit()
                except Exception:
                    # A failed decode is not silence. In plain dictation the partials
                    # already typed are the only text left of this take, so the error
                    # handler below must not erase them. Staged, command and
                    # command-safety bursts still take them back.
                    if not (command_mode or self._config.staged.enabled
                            or self._config.cmdsafety.enabled):
                        stream_injector = None
                        inject_maybe_partial = True  # they stay on screen
                    raise
                decoder = self._engine
            else:
                # Adaptive Latency Governor (ADR-v2-073): on a loaded machine this
                # is a smaller model at a narrower beam. `self._engine` whenever
                # the governor is off, dormant, or its choice is not resident yet
                # — it never loads inline, because a governor whose first act is a
                # multi-second model load has made latency worse, not better. The
                # streaming branch above is deliberately not governed: it decodes
                # against a long-lived StreamingEngine built around one model.
                decoder = self._decode_engine()
                if want_words:
                    text, prosody_words = decoder.transcribe_words(
                        decode_audio,
                        self._config.audio.sample_rate,
                        initial_prompt=bias_prompt,
                        task=stt_task,
                    )
                else:
                    text = decoder.transcribe(
                        decode_audio,
                        self._config.audio.sample_rate,
                        initial_prompt=bias_prompt,
                        task=stt_task,
                    )
            decode_ms = (time.monotonic() - t_decode) * 1000.0
            # Read straight after the decode, before anything else can use the engine.
            spoken_language = self._spoken_language(decoder, stt_task)
            # The hotkey key-up ran alongside the decode; from here on keystrokes may
            # follow, so it must have landed. Normally long finished, so this is free.
            self._await_hotkey_release()
            # Keep this burst's audio + word timings so "play that back" has something
            # to play. One burst only, in RAM, replaced by the next: it is the audio of
            # what the user just said, and ADR-011 says the machine keeps nothing it
            # does not need. Retained only while the feature is on.
            if want_echo:
                self._replay = (decode_audio, self._config.audio.sample_rate,
                                list(prosody_words))
            event["raw_text"] = text
            event["decode_ms"] = decode_ms
            # Aggregated into p50/p95 for `yazses status` (#296). In-memory and
            # bounded, so this works whether or not the learning corpus is on.
            self._latency.record(self._config.stt.model, decode_ms)
            # Metadata only (no transcript text) so the file log is safe to share.
            log.info(
                "Transcribed %.1fs audio in %.0f ms (model %s, level %.4f)",
                audio_secs, decode_ms, self._config.stt.model,
                float(np.abs(padded).mean()) if padded.size else 0.0,
            )

            # Confidence Ink (ADR-v2-001): flag words the recognizer was unsure
            # about, using its own token probabilities. Metadata only here (a COUNT,
            # never the words) to honor ADR-011; the overlay marker + voice re-pick
            # UX consume `low_confidence_spans` from `event` downstream. Guarded so
            # it can never break dictation.
            if want_confidence and prosody_words:
                try:
                    from yazses.postprocess.confidence import low_confidence_spans
                    pairs = [(w.text, w.probability) for w in prosody_words]
                    spans = low_confidence_spans(pairs, self._config.confidence.threshold)
                    n_low = sum(e - s for s, e in spans)
                    event["low_confidence_words"] = n_low
                    self._last_low_confidence_words = n_low
                    if n_low:
                        log.info(
                            "Confidence Ink: %d low-confidence word(s) (threshold %.2f).",
                            n_low, self._config.confidence.threshold,
                        )
                except Exception:
                    pass  # confidence annotation is best-effort; never break dictation

            text = clean_text(text)
            text = self._correct_vocabulary(text, event)
            event["cleaned_text"] = text
            # Pitch-Contour Gestures (ADR-v2-103): an empty or hum-only transcript of a
            # mostly-voiced burst is a gesture, not text. No-op while `[contour]` is off.
            if self._contour_gesture(padded, sample_rate, text, event):
                if stream_injector is not None:
                    stream_injector.cancel()
                return
            if not text:
                event["discard_reason"] = "empty"
                log.info("Empty transcription -- discarding.")
                # Decoding to nothing is the same failure as hearing nothing: the key
                # was held, speech happened, no text appears. It used to differ only
                # in that this path said nothing at all -- so a microphone capturing
                # audible but unintelligible audio (too quiet, wrong device, badly
                # attenuated) discarded for ever with `silent_streak` stuck at 0,
                # while the guard built for exactly that symptom saw a healthy mic.
                # Measured on a real machine: four consecutive empty transcriptions
                # at levels 0.0022-0.0069, against 0.0199 for that machine's last
                # successful capture, and not one word said about it.
                self._note_silent_discard()
                # Same reasoning as the silent branch: nothing will be typed, and
                # without a screen that is indistinguishable from a slow decode.
                self._earcon.play("error")
                if stream_injector is not None:
                    stream_injector.cancel()
                return

            # Prompt echo (#598): the transcript is nothing but a run of the decoder's own
            # initial_prompt ("The app is called YazSes.") and the speech detector did not
            # positively hear speech -- it was exempt (Whisper / Dysfluency-Friendly /
            # sotto-voce), switched off, or could not run. That is Whisper answering
            # non-speech with what it was primed with, not dictation. A burst the detector
            # found speech in is typed: the user may really say the sentence.
            if no_speech_verdict is not False and is_prompt_echo(text, bias_prompt):
                event["discard_reason"] = "prompt_echo"
                log.info("Prompt echo -- discarding a %d-char transcript that repeats the "
                         "initial prompt (no speech confirmed in the audio).", len(text))
                self._earcon.play("error")
                if stream_injector is not None:
                    stream_injector.cancel()
                return

            # Vocal-Strain Guard (ADR-v2-034): measured on a worker, never on this path.
            if self._config.voicehealth.enabled:
                self._voicehealth_submit(padded, sample_rate)

            # Voice stop word (ADR-v2-148): the whole utterance equals the configured
            # phrase -> pause every hands-free input and type nothing. Ahead of every
            # handler below on purpose: nothing may type, hold or reinterpret a stop.
            if self._try_voice_stop(text, event):
                if stream_injector is not None:
                    stream_injector.cancel()
                return
            # Vocal Morse (ADR-v2-105): the whole utterance "morse mode" enters Morse mode
            # and types nothing. No-op (nothing imported) while `[morsevox]` is off.
            if self._try_morse_mode(text, event):
                if stream_injector is not None:
                    stream_injector.cancel()
                return

            # Hallucination Guard (ADR-v2-025): drop Whisper's fabricated ghost text
            # (silence outros, repetition loops) before injection. Off by default.
            if self._config.hallucination.enabled:
                from yazses.postprocess.hallucination import drop_reason
                rule = drop_reason(text, self._config.hallucination)
                if rule is not None:
                    event["discard_reason"] = "hallucination"
                    # Name the RULE at INFO and the text at DEBUG (ADR-011: the text is
                    # content, so it stays behind the same DEBUG gate as "Injecting text").
                    # Without the rule a misfire on ordinary speech and a correct catch
                    # produce byte-identical logs, which is how a guard eating real
                    # dictation went unnoticed: nothing typed, no error, one bland line.
                    log.info("Hallucination guard (%s) -- discarding transcript "
                             "of %d chars.", rule, len(text))
                    log.debug("Hallucination guard discarded: %r", text)
                    # Same reasoning as the empty-transcription branch above: nothing
                    # will be typed, and a silent discard is indistinguishable from a
                    # slow decode or a dead hotkey. The user held the key and spoke;
                    # they are owed the one bit of feedback that says "heard, dropped".
                    self._earcon.play("error")
                    if stream_injector is not None:
                        stream_injector.cancel()
                    return

            # A whole-utterance control phrase skips the filter: Whisper writes "Scratch
            # that." and the self-correction rule would reduce it to nothing, so the
            # burst was discarded before the revise or staged layer could act on it.
            if (self._config.filters.disfluency.enabled
                    and not self._is_control_phrase(text)):
                result = filter_transcript(
                    text, self._config.filters.disfluency, spoken_language)
                text = result.text
                event["filtered_text"] = text
                if not text:
                    event["discard_reason"] = "post_filter"
                    log.info("Post-filter empty -- discarding.")
                    # As for the other discards: nothing will be typed, so say so.
                    self._earcon.play("error")
                    if stream_injector is not None:
                        stream_injector.cancel()
                    return

            # Voice Mouse Grid (ADR-v2-030): "mouse grid", cell numbers, "click". Off by
            # default; with no grid open only that exact phrase is claimed, and an open grid
            # hands back (closing itself) any utterance that is not a grid command.
            if self._mousegrid is not None:
                try:
                    grid_result = self._mousegrid.handle_transcript(text)
                except Exception:
                    # Never break dictation: a grid fault falls through to typing the text.
                    log.warning("Mouse grid failed on a transcript; dictating it instead.",
                                exc_info=True)
                    grid_result = None
                if grid_result is not None:
                    if grid_result == "clicked":
                        self._forget_typed_text()  # the click may have moved the caret
                    event["discard_reason"] = "mousegrid"
                    event["mousegrid"] = grid_result
                    # An instruction, not an attempt to dictate: keep it out of the
                    # dictation rate exactly as a command-key burst is kept out.
                    event["command_mode"] = True
                    if grid_result == "refused":
                        self._earcon.play("error")
                    if stream_injector is not None:
                        stream_injector.cancel()
                    return

            # INFO: metadata only (length); DEBUG: the actual text.
            words = count_words(text)
            log.info("Injecting %d chars, %d words.", len(text), words)
            log.debug("Injecting text: %r", text)
            with self._lock:
                self._state.state = TrayState.INJECTING

            injector = self._active_injector()
            event["final_text"] = text
            # False until delivery happens. Many handlers below consume the burst and
            # return without typing it, and the learning corpus and the edit watcher
            # read this, so only a path that delivered may set it True.
            event["injected"] = False

            # Classify first so we know whether this burst is dictation (which
            # gets cleanup + continuation spacing) or a command (key sequence —
            # no spacing, no dictation-timestamp update).
            #
            # Command mode (dedicated command key held): always parse as a
            # command and NEVER type literal text — an unrecognised phrase is
            # ignored. Otherwise: auto-detect on the shared dictation key.
            intent = None
            if command_mode:
                intent = classify(text, self._config.commands.profile,
                                  slm_router=self._slm_router,
                                  macro_table=self._macro_table,
                                  language=self._command_language)
                event["command_mode"] = True
                event["intent_type"] = intent.intent.value
                event["intent_action"] = intent.action
                # A held command's release word arrives as an ordinary burst, and in
                # command mode an unclassifiable burst is discarded — so "confirm"
                # would be dropped as `command_unmatched` before anything saw it.
                # Checked ahead of every handler for that reason.
                # Not gated on [cmdsafety]: a Checksum-Validated Entry hold uses the
                # same slot and confirm word.
                if self._cmdsafety.pending is not None:
                    if self._cmdsafety_answer(text, event):
                        if stream_injector is not None:
                            stream_injector.cancel()
                        return
                # The same, for a click the Voice Pilot is holding for confirmation
                # (ADR-v2-007, ADR-021): "confirm" must reach it before command mode
                # discards an unclassifiable burst. Anything else drops the held click
                # and carries on below as if nothing had been held.
                if self._pilot is not None and self._pilot.pending:
                    if self._pilot_answer(text, event):
                        if stream_injector is not None:
                            stream_injector.cancel()
                        return
                if intent.intent == IntentType.DICTATE:
                    # Gaze deixis: "close this" / "focus that" acts on the window
                    # the gaze snapshot says you are looking at. Tried first —
                    # its grammar is strict whole-utterance, so it can't shadow
                    # the scratch/spoken-edit parsers below.
                    if self._config.gaze.deixis:
                        if self._try_deixis(text, event):
                            if stream_injector is not None:
                                stream_injector.cancel()
                            return
                    # "move window left half" / "workspace 3" (#164). Must come
                    # BEFORE _try_window_focus: the focus grammar accepts "go to
                    # ...", so "go to workspace 3" parses as focusing a window
                    # titled "workspace 3". Every other phrase is claimed by
                    # exactly one of the two (verified in
                    # tests/test_windowctl_actions.py).
                    if self._try_window_action(text, event):
                        if stream_injector is not None:
                            stream_injector.cancel()
                        return
                    # "focus the browser" (#39). Whole-utterance grammar, so it
                    # cannot shadow dictation containing the word "focus".
                    if self._try_window_focus(text, event):
                        if stream_injector is not None:
                            stream_injector.cancel()
                        return
                    # From here down, handlers put text on screen. The no-text-target
                    # guard lives ~300 lines away on the dictation path, so in command
                    # mode these ran unguarded: with nothing editable focused,
                    # `_try_spoken_edit` would backspace into whatever window *did*
                    # have focus, and `_try_rewrite` would type a rewritten selection
                    # there.
                    #
                    # Gated individually rather than hoisting one check to the top of
                    # this branch, because the handlers above and between are the ones
                    # that SHOULD still work with no text target: deixis and window
                    # focus act on a window, and Ambient Scratch captures a note to a
                    # pad — that is most useful precisely when nothing is focused.
                    #
                    # `_handle_no_target` is deliberately not reused: it copies the
                    # transcript to the clipboard, which is right for dictation and
                    # wrong for a command. "change hello to goodbye" on the clipboard
                    # helps nobody.
                    can_type = self._state.target_ok is not False

                    # Spoken capabilities (ADR-v2-131): "spell alpha bravo",
                    # "code def foo open paren", "math x squared", "regex three
                    # digits", "insert <snippet>", "set a timer for 25 minutes".
                    # First because every trigger is a required leading verb
                    # anchored at both ends, so none of them can shadow the
                    # open-ended handlers below — while `_try_spoken_edit`'s
                    # "change X to Y" could otherwise claim "code change x to y".
                    # Passed `can_type` rather than gated on it: a timer reports
                    # itself through a notification and types nothing, so it is
                    # the one capability here that still works with no editable
                    # target focused.
                    if self._try_spoken(text, event, can_type=can_type):
                        if stream_injector is not None:
                            stream_injector.cancel()
                        return

                    # Offline Command Mode (#99): rewrite the selection locally.
                    # Whole-utterance grammar, so dictation containing "make this
                    # shorter" as prose is unaffected.
                    if can_type and self._try_rewrite(text, event):
                        if stream_injector is not None:
                            stream_injector.cancel()
                        return
                    # Ambient Scratch (ADR-v2-005): capture a note-to-self ("note to
                    # self ...") to the scratch pad instead of typing it. Command-key
                    # gated + off by default.
                    if self._config.recall.scratch:
                        if stream_injector is not None:
                            stream_injector.cancel()
                        if self._try_scratch(text, event):
                            return
                    # Spoken Edit Mode (ADR-v2-003): before discarding an unmatched
                    # command, try to read it as an open-ended edit of the last
                    # dictation ("change X to Y"). Command-key gated + off by default.
                    if can_type and self._config.commands.spoken_edit:
                        if stream_injector is not None:
                            stream_injector.cancel()
                        if self._try_spoken_edit(text, event):
                            return
                    if not can_type:
                        # Say which of the two it was. "no command matched" would be
                        # a lie here: the phrase may well have matched, and was
                        # refused because applying it would have typed elsewhere.
                        event["discard_reason"] = "command_no_text_target"
                        log.info("Command mode: no editable target, so the %d-char "
                                 "phrase was not applied — an edit would have typed "
                                 "into another window.", len(text))
                    else:
                        event["discard_reason"] = "command_unmatched"
                        log.info("Command mode: no command matched %d-char phrase; "
                                 "ignoring (not typed).", len(text))
                    if stream_injector is not None:
                        stream_injector.cancel()
                    return
                is_dictation = False
            else:
                if self._config.commands.enabled:
                    intent = classify(text, self._config.commands.profile,
                                      slm_router=self._slm_router,
                                      macro_table=self._macro_table,
                                      language=self._command_language)
                    event["intent_type"] = intent.intent.value
                    event["intent_action"] = intent.action
                    # `run <anything>` types the words AND presses Return, so it
                    # EXECUTES. Its grammar is `^run (.+)$`, which any ordinary
                    # sentence beginning with "run" satisfies — "run the numbers
                    # again before Friday" would be executed in whatever window
                    # has focus. Every other command is recoverable by retyping;
                    # this one is not, so the open-ended form requires the
                    # command key, where the user has said they mean a command.
                    # The closed-vocabulary rules (`run the tests`, `run the
                    # build`, `run that`) are unambiguous whole utterances and
                    # stay available without it.
                    # A Tier 2 terminal answer is a guess about free prose, not a
                    # whole-utterance match, so none of them may press Return here.
                    if intent.action == "run_command" or (
                        intent.guessed and intent.intent == IntentType.TERMINAL
                    ):
                        log.info("Ignoring a terminal command outside command mode; "
                                 "typing it instead. Bind [hotkey] command_key to use it.")
                        event["intent_type"] = IntentType.DICTATE.value
                        event["intent_action"] = "dictate"
                        event["refused_open_run"] = True
                        intent = None
                is_dictation = intent is None or intent.intent == IntentType.DICTATE

            # "cancel that" and "scratch that" answer a held command or number. The
            # revise branch below claims both, and would backspace the burst *before*
            # the held one while leaving the held one waiting for a "confirm".
            if is_dictation and self._cmdsafety.pending is not None:
                from yazses.cmdsafety.spoken import match_control

                answer = match_control(
                    text,
                    self._config.cmdsafety.confirm_words,
                    self._config.cmdsafety.cancel_words,
                )
                if answer == "cancel" or (self._config.revise.enabled and parse_revise(text)):
                    self._cmdsafety.cancel()
                    self._cmdsafety_intent = None
                    event["cmdsafety_action"] = "cancel"
                    log.info("Command safety: cancelled the held command.")
                    self._notify_cmdsafety("Cancelled \u2014 the held text was not typed.")
                    if use_streaming and stream_injector is not None:
                        stream_injector.cancel()
                    return

            # Predictive Completion (ADR-v2-016): the burst after an offered suggestion
            # answers it. Only a whole-utterance accept or decline is consumed; anything
            # else withdraws the offer and is dictated below as usual. First among the
            # whole-utterance handlers so "scratch that" or "undo" also withdraws it --
            # a suggestion for text that is being removed must not stay acceptable.
            if is_dictation and self._predict is not None:
                if self._predict_answer(
                    text, event, injector, stream_injector if use_streaming else None
                ):
                    return

            # Voice Undo/Redo Timeline (ADR-v2-089): a whole-utterance "undo the last
            # word" / "redo" replays YazSes's own injection history, in the same shape
            # as "scratch that" above — backspaces and retypes only what this daemon
            # put on screen, so it can never eat the user's own typing.
            if is_dictation and self._config.timeline.enabled and self._timeline is not None:
                from yazses.timeline.history import parse_timeline_command
                t_cmd = parse_timeline_command(text)
                if t_cmd:
                    action, count, scope = t_cmd
                    if use_streaming and stream_injector is not None:
                        stream_injector.cancel()
                    # While something is staged this edits the buffer, never the
                    # committed text in the document.
                    if self._config.staged.enabled and not self._staged.is_empty:
                        self._timeline_on_staged(action, count, scope, event)
                        return
                    # Both branches below return before ever reaching the
                    # no-text-target guard on the dictation path ~250 lines down,
                    # so they replayed history into whatever window had focus.
                    # "it can never eat the user's own typing" above is true of
                    # *what* it replays and says nothing about *where* — if focus
                    # moved since the text was injected, these backspaces land on
                    # someone else's document.
                    if self._state.target_ok is False:
                        event["discard_reason"] = "timeline_no_text_target"
                        log.info("Timeline: no editable target, so '%s' was not "
                                 "replayed — the keystrokes would have gone to "
                                 "another window.", action)
                        return
                    applied = 0
                    for _ in range(count):
                        # Peek, inject, then commit — same ordering as "scratch
                        # that" below. `undo()`/`redo()` mutate as they report, so
                        # asking what to do *is* doing it: if the injection then
                        # failed, the history had already moved on and the next
                        # undo would target text that is still on screen.
                        op = (
                            self._timeline.peek_undo(scope) if action == "undo"
                            else self._timeline.peek_redo()
                        )
                        if op is None:
                            break  # history exhausted — stop, don't keep pressing keys
                        # Undo is backspaces only: they would delete from a password.
                        if self._fieldaware_refuses(event, self._current_field_role()):
                            break  # before any key: no half-applied step
                        if op.backspaces:
                            try:
                                send_backspaces(injector, op.backspaces)
                            except PartialEraseError as exc:
                                self._erase_uncertain(exc)
                                event["discard_reason"] = "erase_failed"
                                break
                            # Here, not after the loop: a later step may raise.
                            self._sendto_last_burst = ""
                        if op.insert:
                            injector.inject(op.insert)
                        # "scratch that" counts from the ledger, so it follows.
                        if action == "undo":
                            newest = self._timeline.newest()
                            self._timeline.undo(scope)
                            if self._ledger.last_text() == newest:
                                remaining = newest[:len(newest) - self._timeline.undone_length()]
                                if remaining:
                                    self._ledger.replace_last(remaining)
                                else:
                                    self._ledger.scratch_last()
                        else:
                            self._timeline.redo()
                            # Off, nothing later is recorded, so this entry would go stale.
                            if self._config.revise.enabled:
                                self._ledger.record(op.insert)
                        applied += 1
                    if applied:
                        # The last burst is no longer what is on screen.
                        self._sendto_last_burst = ""
                    event["intent_type"] = action
                    event["timeline_scope"] = scope
                    event["timeline_applied"] = applied
                    log.info("Timeline: %s %d/%d (scope=%s).", action, applied, count, scope)
                    return

            # Mid-Thought Undo: a whole-utterance "scratch that" deletes the last
            # burst YazSes injected (backspaces), instead of typing it literally.
            if is_dictation and self._config.revise.enabled and parse_revise(text):
                if use_streaming and stream_injector is not None:
                    stream_injector.cancel()
                # While something is staged, the phrase edits the buffer, never the
                # document: this branch runs first, so it used to backspace the last
                # *committed* burst and leave the pending one to be typed later.
                if self._config.staged.enabled and not self._staged.is_empty:
                    self._staged.undo()
                    event["injected"] = False
                    event["intent_type"] = "revise"
                    event["staged_action"] = "undo"
                    self._notify_staged("Removed the last staged burst.")
                    return
                # Same gap as the timeline branch above: this returns before the
                # no-text-target guard, so with focus moved away the backspaces
                # would delete someone else's text rather than YazSes's own.
                if self._state.target_ok is False:
                    event["discard_reason"] = "revise_no_text_target"
                    log.info("Mid-thought undo: no editable target, so 'scratch "
                             "that' was not applied — the backspaces would have "
                             "gone to another window.")
                    return
                # Peek, inject, and only THEN commit. `scratch_last()` pops as it
                # reports, so asking the ledger for the count *is* the undo: if the
                # injection below then failed, the burst had already been dropped
                # while its text was still on screen, and the next "scratch that"
                # would delete the burst *before* it — text the user never asked to
                # remove. Compounding, and silent, because the surrounding pipeline
                # swallows the exception. `last_text()` is a sound non-mutating peek:
                # `record()` and `replace_last()` are the only writers and both keep
                # `_counts[-1] == len(_texts[-1])`.
                if self._fieldaware_refuses(event, self._current_field_role()):
                    return
                last = self._ledger.last_text()
                n = len(last)
                if n > 0:
                    try:
                        send_backspaces(injector, backspace_count(last))
                    except PartialEraseError as exc:
                        self._erase_uncertain(exc)
                        event["discard_reason"] = "erase_failed"
                        return
                    self._ledger.scratch_last()
                    self._sendto_last_burst = ""  # retracted: not for "send to"
                    if self._timeline is not None:
                        self._timeline.replace_last(last, "")
                event["intent_type"] = "revise"
                event["revise_chars"] = n
                log.info("Mid-thought undo: scratched %d chars.", n)
                return

            # Send to (ADR-031): "send to Claude", "send to Claude Code" or "send to
            # Codex" — one fixed phrase per target, whole utterance, anchored — hands the
            # staged buffer (or, without staged mode, the last burst) to that desktop
            # client PRE-FILLED. Nothing is sent and the phrase itself is never typed.
            # Before staged dictation on purpose, which would otherwise swallow the
            # phrase as one more burst. No target-guard check: this types nothing into
            # the focused window. Off by default; imported only when switched on.
            if is_dictation and self._config.sendto.enabled:
                from yazses.sendto.targets import parse_send_phrase

                send_target = parse_send_phrase(text)
                if send_target is not None:
                    if use_streaming and stream_injector is not None:
                        stream_injector.cancel()
                    outcome = self._send_to(send_target)
                    event["intent_type"] = "send_to"
                    event["sendto_target"] = send_target
                    event["sendto_ok"] = bool(outcome.get("ok"))
                    return

            with self._lock:
                app_class = self._state.app_class

            unsent_dictation = is_dictation
            from yazses.postprocess.profiles import resolve_profile
            profile = resolve_profile(app_class, self._config.profiles)

            # Focus-Class Auto-Profile (ADR-v2-094): a default for the app in front
            # of you, so the common cases work without hand-writing a `[profiles.app]`
            # glob for every terminal and editor you use. Only ever *fills in* — a
            # glob the user wrote always wins, because they wrote it about this app
            # and this is a keyword guess about a class of them.
            #
            # `shell` and `code` map to `verbatim`, which is the whole point of the
            # feature: reformatting is right for prose and wrong for a command line.
            # An LLM cleanup pass that turns a dictated shell command into a polite
            # sentence has destroyed it. `prose` maps to nothing, because "prose" is
            # already what the configured default does.
            if self._config.focusprofile.enabled and not profile.tone and app_class:
                from dataclasses import replace as _replace

                from yazses.focusprofile.resolve import resolve_profile as focus_profile

                _cls = focus_profile("", app_class)
                if _cls in ("shell", "code"):
                    profile = _replace(profile, tone="verbatim")
                    event["focus_profile"] = _cls

            # Verbatim/Autoformat mode (ADR-v2-078): the spoken commands "dictate
            # verbatim" / "resume formatting" toggle a persistent gate and type nothing;
            # while verbatim, all formatting transforms are bypassed (literal capture).
            verbatim_active = profile.tone == "verbatim"
            if is_dictation and self._config.verbatim.enabled:
                if self._verbatim_gate is None:
                    from yazses.verbatim.gate import VerbatimGate

                    self._verbatim_gate = VerbatimGate()
                if self._verbatim_gate.handle_command(text):
                    event["intent_type"] = "verbatim_mode"
                    event["verbatim_mode"] = self._verbatim_gate.mode
                    if stream_injector is not None:
                        stream_injector.cancel()
                    log.info("Formatting mode set to %s.", self._verbatim_gate.mode)
                    return
                if self._verbatim_gate.is_verbatim():
                    verbatim_active = True

            if is_dictation:
                text = self._clean_dictation(text, event, profile.tone)
                verbatim_literal = text  # cleaned literal, before any formatting transform
                # Mid-Utterance Self-Repair: apply "no I mean X" corrections before anything
                # else consumes the text. Opt-in (ADR-v2-058).
                if self._config.commands.self_repair:
                    from yazses.selfrepair.repair import apply_self_repair

                    text = apply_self_repair(text)
                    event["final_text"] = text
                # Inline Compute: a whole-utterance arithmetic expression -> its answer
                # ("what's 15% of 240" -> "36"). Self-gating: evaluate() returns None
                # (no-op) unless the utterance is arithmetic. Opt-in (ADR-v2-086).
                if self._config.compute.enabled:
                    from yazses.compute.evaluate import evaluate

                    _ans = evaluate(text)
                    if _ans is not None:
                        text = _ans
                        event["final_text"] = text
                # Phonetic Corrector: fix mis-heard names/jargon against your personal
                # dictionary by sound ("kubernetis" -> "Kubernetes"). Opt-in (ADR-v2-027).
                if self._config.phonetic.enabled:
                    from yazses.postprocess.phonetic import correct_text
                    from yazses.system.vocabulary import load_vocab, vocab_path

                    _vocab = load_vocab(vocab_path(self._platform.paths.config_file.parent))
                    _raw = os.environ.get("YAZSES_VOCABULARY", "")
                    _vocab += [t.strip() for t in _raw.split(",") if t.strip()]
                    if _vocab:
                        text = correct_text(text, _vocab)
                        event["final_text"] = text
                # Self-Learning Correction Dictionary: replay the fixes you have
                # already made by hand ("yaz says" -> "YazSes"). Beside the phonetic
                # corrector because they do the same job from different evidence —
                # that one knows your vocabulary file, this one knows what you
                # corrected. Both run before anything downstream reads the words, so
                # a fixed term reaches the command grammar and the safety gate as the
                # term it actually is. Opt-in (ADR-v2-079).
                if self._config.corrdict.enabled:
                    _table = self._correction_table()
                    if _table:
                        from yazses.corrdict.mine import apply_corrections

                        _before = text
                        text = apply_corrections(text, _table)
                        if text != _before:
                            event["corrdict_applied"] = True
                            event["final_text"] = text
                # Spoken punctuation/formatting ("comma" -> ","). Opt-in.
                if self._config.commands.voice_punctuation:
                    text = apply_voice_punctuation(text)
                    event["final_text"] = text
                # Entity ITN: "john dot doe at gmail dot com" -> john.doe@gmail.com,
                # "version two point one" -> v2.1. No command words. Opt-in (ADR-v2-045).
                if self._config.itn.enabled:
                    from yazses.itn.normalize import normalize_entities

                    text = normalize_entities(text)
                    event["final_text"] = text
                # Redaction Ink: mask spoken secrets (card/SSN/key/email/...) before they
                # are typed into another window. Opt-in (ADR-v2-046).
                if self._config.redaction.enabled:
                    text = _redact_for_typing(text, self._config.redaction)
                    event["final_text"] = text
                # Emoji & Symbol by Voice: "right arrow" -> "→". Opt-in (ADR-v2-055).
                if self._config.commands.symbols:
                    from yazses.symbols.lookup import apply_symbols

                    text = apply_symbols(text)
                    event["final_text"] = text
                # Voice Unit Conversion: "20 miles in km" -> "32.19 km". Opt-in (ADR-v2-056).
                if self._config.convert.enabled:
                    from yazses.convert.units import apply_conversions

                    text = apply_conversions(text)
                    event["final_text"] = text
                # Spoken Temporal Normalizer: "next Friday" -> a concrete date. Opt-in (ADR-v2-057).
                if self._config.temporal.enabled:
                    from datetime import datetime as _dt

                    from yazses.temporal.resolve import resolve_temporal

                    text = resolve_temporal(text, _dt.now())
                    event["final_text"] = text
                # Grammar Repair (GEC): minimal-edit fixes like "a apple" -> "an apple".
                # Rule tier only. Opt-in (ADR-v2-050).
                if self._config.gec.enabled:
                    from yazses.gec.guard import fix_articles

                    text = fix_articles(text)
                    event["final_text"] = text
                # Diacritize: restore dropped diacritics ("cafe cliche" -> "café cliché")
                # from a dictionary of known words. Opt-in (ADR-v2-122).
                if self._config.diacritize.enabled:
                    from yazses.diacritize.restore import restore_diacritics

                    text = restore_diacritics(text)
                    event["final_text"] = text
                # Transliteration: romanized input in the configured scheme -> native
                # script ("finglish" Persian, etc.). Opt-in mode (ADR-v2-116).
                if self._config.translit.enabled:
                    from yazses.translit.scheme import detect_scheme, transliterate

                    _scheme = detect_scheme(text, self._config.translit.scheme)
                    if _scheme:
                        text = transliterate(text, _scheme)
                        event["final_text"] = text
                # Semantic Line Breaks: put one clause per source line for diff-friendly
                # prose. Opt-in (ADR-v2-111).
                if self._config.sembr.enabled:
                    from yazses.sembr.breaks import semantic_breaks

                    text = semantic_breaks(text, language=self._config.stt.language)
                    event["final_text"] = text
                # Structured-Markup Dictation: spoken lists/tables -> Markdown/org.
                # Self-gating: parse_structure() returns None for ordinary prose.
                # Opt-in (ADR-v2-067).
                if self._config.markup.enabled:
                    from yazses.markup.render import parse_structure, render_markup

                    _struct = parse_structure(text)
                    if _struct is not None:
                        text = render_markup(_struct, self._config.markup.flavor)
                        event["final_text"] = text
                # Style-Consistency Enforcer: rewrite terms/spellings to your house
                # style ('email' -> 'e-mail'), a local Vale-lite pass driven by
                # ~/.config/yazses/style-rules.toml. Opt-in (ADR-v2-109).
                if self._config.styleguard.enabled and self._style_rules:
                    from yazses.styleguard.rules import apply_style

                    text, _ = apply_style(text, self._style_rules)
                    event["final_text"] = text
                # Auto-Pairing: append the closers needed to balance brackets/quotes
                # ("(a plus b" -> "(a plus b)"). Opt-in (ADR-v2-088).
                if self._config.autopair.enabled:
                    from yazses.autopair.balance import balance_delimiters

                    text = balance_delimiters(text)
                    event["final_text"] = text
                # Prosodic Auto-Punctuation (ADR-v2-104): . , from the pauses between words.
                # Runs before Prosody Ink, whose period step skips an already-punctuated
                # word, so the two compose. Opt-in; no-op when timings and text disagree.
                if want_prosodypunct and prosody_words:
                    from yazses.prosodypunct.apply import punctuate_text

                    _pp = punctuate_text(
                        text, [(w.start, w.end) for w in prosody_words],
                        sentence_pause_ms=self._config.prosodypunct.sentence_pause_ms,
                        comma_pause_ms=self._config.prosodypunct.comma_pause_ms,
                    )
                    if _pp.text != text:
                        text = _pp.text
                        event["prosodypunct_marks"] = _pp.sentences + _pp.commas
                        event["final_text"] = text
                # Prosody Ink: map vocal prosody (inter-word pause, emphasis) onto
                # text formatting. Batch + dictation only; word timings drive the
                # spacing/emphasis, content stays the cleaned text. Off by default.
                if want_prosody and prosody_words:
                    presult = annotate(
                        text, padded, sample_rate, prosody_words, self._config.prosody
                    )
                    if presult.latency_ms > self._config.prosody.max_latency_ms:
                        log.warning(
                            "Prosody pass took %.0f ms (> max_latency_ms %d); "
                            "consider format=none (pause-only).",
                            presult.latency_ms, self._config.prosody.max_latency_ms,
                        )
                    text = presult.text
                    event["prosody_breaks"] = presult.paragraph_breaks
                    event["prosody_emphasized"] = presult.emphasized
                    event["final_text"] = text
                # Smart-Paste (ADR-v2-036): adapt the syntax to the surface the text
                # is going into — a bullet and a bare URL are written differently in a
                # Markdown note than in a mail body. Last of the formatting transforms
                # because it is the one that is about the *destination* rather than the
                # words, and it must see what the others produced. Opt-in.
                #
                # Before the verbatim check on purpose: verbatim means "type what I
                # said", and this is a formatting transform like the rest, so verbatim
                # discards it too.
                if self._config.smartpaste.enabled and app_class:
                    from yazses.smartpaste.adapt import adapt, classify_surface

                    _surface = classify_surface(app_class)
                    _adapted = adapt(text, _surface)
                    if _adapted != text:
                        text = _adapted
                        event["smartpaste_surface"] = _surface
                        event["final_text"] = text
                # Verbatim mode: discard every formatting transform above and inject the
                # cleaned literal text (ITN/punctuation/reflow/etc. all bypassed).
                # Verbatim switches formatting off, never protection: whatever the user
                # enabled to guard the typed text has to be applied to the literal again,
                # because the line below throws the first application away.
                if verbatim_active:
                    text = verbatim_literal
                    text = _redact_for_typing(text, self._config.redaction)
                    event["final_text"] = text
                    event["verbatim"] = True
                # SafeGlyph: flag confusable homoglyphs (e.g. Cyrillic look-alikes) in the
                # outgoing text before injection. Non-destructive — logs a warning only. After
                # the verbatim restore, so it reads the text that will be typed. Opt-in
                # (ADR-v2-123).
                if self._config.safeglyph.enabled:
                    from yazses.safeglyph.confusables import scan_confusables

                    _sg = scan_confusables(text)
                    if _sg:
                        log.warning(
                            "SafeGlyph: %d confusable glyph(s) in dictated text: %s",
                            len(_sg), _sg,
                        )
                # Prepend a separating space when this dictation continues a
                # recent burst, so consecutive hold-to-talk utterances don't
                # glue together at the boundary ("words together" + "I mean"
                # -> "... togetherI mean"). Suppressed before closing punctuation.
                text = self._continued(text)
                event["final_text"] = text

            if not is_dictation:
                assert intent is not None
                if use_streaming and stream_injector is not None:
                    stream_injector.cancel()
                # While text is pending, the shared dictation key edits the buffer,
                # not the document. The command key stays a deliberate act.
                if not command_mode and self._hold_while_staged(intent, event):
                    return
                # "Anything else while something is held" discards it, a command spoken
                # on the dictation key included: a later "confirm" must not release it.
                # (Command mode has already answered, in `_cmdsafety_answer`.)
                if not command_mode and self._cmdsafety.pending is not None:
                    self._cmdsafety.cancel()
                    self._cmdsafety_intent = None
                    event["cmdsafety_action"] = "implicit_cancel"
                    log.info("Command safety: discarded the held command (not confirmed).")
                    self._notify_cmdsafety(
                        "Discarded the held command \u2014 it was not confirmed."
                    )
                # Command Safety Gate (ADR-v2-065) on the branch that EXECUTES.
                # `_run_terminal` types the payload and presses Return, so this is the
                # only dispatch that runs something rather than typing it.
                if self._config.cmdsafety.enabled:
                    if not self._cmdsafety_command_gate(intent, event):
                        return
                # A spoken "undo" right after a biosignal switch fired is the user saying it
                # misfired: count it against the switch's false-positive budget. (The
                # switch's own "undo" goes through `_biosignal_intent`, not here, so it can
                # never cancel itself.)
                if intent.action == "undo" and getattr(self, "_biosignal", None) is not None:
                    self._biosignal_note_cancelled()
                guarded = self._fieldaware_guard(intent, injector, event)
                if guarded is None:
                    return
                self._forget_typed_text(intent.action)
                cmd_dispatch(intent, guarded,
                             macro_table=self._macro_table,
                             macro_context=self._build_macro_context(),
                             keymap=self._command_keymap(event),
                             primary_modifier=self._primary_modifier())
                event["injected"] = True
            else:
                # Command Safety Gate (ADR-v2-065): a dictated `rm -rf` waits for a
                # spoken "confirm" instead of typing straight into a shell. Runs
                # BEFORE staged dictation on purpose — the confirm word has to be
                # consumed as a control utterance, and the staged buffer would
                # otherwise swallow it as ordinary text.
                if self._config.cmdsafety.enabled or self._cmdsafety.pending is not None:
                    gated = self._cmdsafety_gate(text, event)
                    if gated is None:
                        if event.get("cmdsafety_action") == "held":
                            self._cmdsafety_dictated = text
                        self._cancel_stream_partials(use_streaming, stream_injector)
                        return
                    text = gated
                    event["final_text"] = text

                # Checksum-Validated Entry (ADR-v2-106, wired by ADR-021): a dictated
                # card number, IBAN or ISBN whose check digit fails waits rather than
                # typing a number nothing downstream will notice is wrong. Shares the
                # command gate's confirm word, so the user learns one release phrase
                # rather than one per guard.
                # What "confirm" just released is not examined again: the check digit
                # still fails, so it would be held again and could never be typed.
                released = event.get("cmdsafety_action") == "confirm"
                if self._config.checkdigit.enabled and not released:
                    checked = self._checkdigit_gate(text, event)
                    if checked is None:
                        self._cmdsafety_dictated = text
                        self._cancel_stream_partials(use_streaming, stream_injector)
                        return
                    text = checked
                    event["final_text"] = text

                # Confidence-Gated Re-Ask (ADR-v2-077): one uncertain their/there-style
                # word waits for a spoken pick instead of being guessed. Opt-in.
                if self._config.reask.enabled and not released:
                    # A held burst goes to the clipboard when unanswered, which a
                    # refused field's words must never do.
                    if self._fieldaware_refuses(event):
                        self._cancel_stream_partials(use_streaming, stream_injector)
                        return
                    asked = self._reask_gate(text, prosody_words, event)
                    if asked is None:
                        self._cancel_stream_partials(use_streaming, stream_injector)
                        return
                    text = asked
                    event["final_text"] = text

                # Spoken answer to the mic guard's toast (ADR-022): the daemon may
                # not ask a question about your microphone that only a pointer can
                # answer. After the two safety gates so a held command keeps first
                # claim on the utterance; before staged, which would swallow it.
                if self._config.audio.voice_answer:
                    answered = self._mic_answer_gate(text, event)
                    if answered is None:
                        self._cancel_stream_partials(use_streaming, stream_injector)
                        return
                    text = answered
                    event["final_text"] = text

                # Staged dictation (#294): bursts land in a review buffer instead of
                # typing, and only a commit types — `scratch that` is already too
                # late once the wrong token is in a terminal. A commit hands back the
                # buffer contents and falls through to the ordinary injection path
                # below, so the no-text-target guard still applies to it.
                if self._config.staged.enabled:
                    taken: list[str] = []
                    staged_text = self._stage_or_commit(
                        text, event, taken,
                        confirmed=event.get("cmdsafety_action") == "confirm",
                    )
                    if staged_text is None:
                        event["injected"] = False  # held in the buffer, not typed
                        self._cancel_stream_partials(use_streaming, stream_injector)
                        return
                    undelivered_chunks = taken
                    # The prefix added above went with the "commit that" utterance.
                    text = self._continued(staged_text)
                    event["final_text"] = text

                # "No text target" guard: if there was no editable field focused, don't
                # type into the wrong place — copy to the clipboard + notify (or warn only).
                self._recheck_input_block()
                with self._lock:
                    target_ok = self._state.target_ok
                if (
                    self._config.injection.target_guard != "off"
                    and target_ok is False
                    and self._handle_no_target(text)
                ):
                    event["discard_reason"] = "no_target"
                    if event.get("staged_action") == "commit":
                        event["injected"] = False
                    if self._no_target_copied:
                        undelivered_chunks = []  # the clipboard has the text
                    if use_streaming and stream_injector is not None:
                        stream_injector.cancel()
                    return
                # Field-Aware Dictation (ADR-v2-047): shape or refuse by the role of
                # the focused *widget*. Last before injection on purpose — this is a
                # property of the destination, not a style, so it outranks every
                # transform above it including verbatim. "Type exactly what I said"
                # is still not an instruction to type a sentence into a password box.
                #
                # A refusal deliberately does NOT fall back to the clipboard the way
                # the no-text-target guard does. That guard is rescuing words from a
                # window that cannot hold them; this one is refusing a destination the
                # user chose, and the text it is holding is whatever they were about
                # to put in a password field. Parking that on the system clipboard for
                # the next application to read would replace a small mistake with a
                # larger one.
                if self._config.fieldaware.enabled:
                    shaped = self._fieldaware_shape(text, event)
                    if shaped is None:
                        if use_streaming and stream_injector is not None:
                            stream_injector.cancel()
                        return
                    text = shaped
                    event["final_text"] = text

                # Suggestion-Mode (ADR-v2-113): dictation lands as a *proposal*
                # ({++...++}) rather than as final text, so a CriticMarkup-aware
                # editor can accept or reject it. After the field guard so a refusal
                # is not dressed up as a suggestion, and after the continuation space
                # so the marker wraps the words and not the separator.
                if self._config.suggestmode.enabled:
                    text = self._as_suggestion(text, event)
                    event["final_text"] = text

                # Interruptible Proofreading (ADR-v2-108): a barge-in during the last
                # read-back armed "replace from the word being read". Last before the
                # injection so every gate above has already had its say — the
                # no-text-target guard included, so a window that cannot take text
                # refuses before anything is erased. The erase happens only now that
                # there is a replacement to type, and the correction is typed by the
                # same call, which knows how to recover the erased words if it fails.
                proof_typed = False
                if proof_target is not None:
                    proofed = self._proofback_prepare(
                        proof_target, text, injector, event, streaming=use_streaming
                    )
                    if proofed is None:
                        # The correction did not land. The erased words were typed
                        # back or put on the clipboard, the undo records follow the
                        # screen, and the user has been told. Nothing new to record.
                        return
                    text, proof_typed = proofed

                try:
                    if proof_typed:
                        pass  # typed by `_proofback_apply`, right after its erase
                    elif use_streaming:
                        assert stream_injector is not None
                        stream_injector.commit(text)
                    elif self._config.srpace.enabled:
                        if self._inject_paced(text, injector, event) is False:
                            # Part is on screen: no undo record may count the whole.
                            self._forget_typed_text()
                            event["injected"] = False
                            undelivered_chunks = self._untyped_staged(
                                undelivered_chunks, text, event
                            )
                            return
                    else:
                        injector.inject(text)
                except Exception as failure:
                    inject_maybe_partial = (
                        use_streaming
                        or int(event.get("srpace_chunks_typed", 0)) > 0
                        or bool(getattr(failure, "maybe_partial", False))
                        or getattr(failure, "maybe_typed", False)
                    )
                    if int(event.get("srpace_chunks_typed", 0)) > 0:
                        self._forget_typed_text()  # as for a refusal part-way
                    undelivered_chunks = self._untyped_staged(
                        undelivered_chunks, text, event
                    )
                    # The words did NOT reach the window (`event["injected"]` stays
                    # False): say why on the record the outcome gauge reads.
                    event.setdefault("discard_reason", "inject_failed")
                    raise
                event["injected"] = True
                unsent_dictation = False
                undelivered_chunks = []
                self._record_typed(text)
                # Predictive Completion (ADR-v2-016): ask for the rest of the sentence.
                # Returns at once -- the model runs on its own thread, and a result that
                # arrives after the next hold has started is dropped unseen.
                if self._config.predict.enabled:
                    self._predict_submit(text, event)

        except Exception as exc:
            # Recorded for the outcome gauge: nothing reached the window, and
            # `discard_reason` is not set on this path.
            pipeline_failed = True
            log.warning("Pipeline error: %s", exc)
            with self._lock:
                self._state.last_error = str(exc)
            # `INJECT` rather than `TRANSCRIBE` for the fallback wording: this block
            # wraps decode *and* delivery, and of the two, "it heard you and the text
            # went nowhere" is the one the user is looking at. A failure that is
            # recognisable at all is recognised by its own markers regardless.
            from yazses.system.diagnosis import INJECT

            # A failure that lost the user's words is told every time. The 300 s
            # per-fault silence exists for faults that repeat *without* costing
            # anything; here the second and third lost sentence are exactly what the
            # user must not miss.
            # A take that died before delivery (decode, or a text stage) lost its words
            # just as a failed injection did.
            if unsent_dictation:
                event["injected"] = False  # neither the corpus nor the edit watcher
            if event.get("discard_reason") == "inject_failed" or (
                clip is not None
                and not command_mode
                and not event.get("discard_reason")
                and not event.get("injected")
            ):
                self._report_failure(
                    exc, INJECT, lost_text=True, text_maybe_partial=inject_maybe_partial
                )
            else:
                self._report_failure(exc, INJECT)
            if stream_injector is not None:
                try:
                    stream_injector.cancel()
                except Exception:
                    pass  # best effort: the failure is already reported above
        finally:
            # A burst that was discarded never reached an injector, so nothing has
            # waited for the overlapped hotkey release yet: wait here, so a hold-end
            # never leaves a ydotool running into the next hold.
            self._await_hotkey_release()
            if undelivered_chunks:
                # In front of anything staged since, with the burst boundaries intact,
                # so "scratch that" still removes one burst.
                self._staged.requeue(undelivered_chunks)
                event["injected"] = False  # before the corpus and edit watcher read it
                self._notify_staged(
                    "Partly committed; only the untyped rest is still staged."
                    if event.get("staged_trimmed")
                    else "Not committed; the text is still staged."
                )
            # Every burst passes through here exactly once, whatever became of it, so
            # this is the one place the outcome can be counted without threading a
            # return value through each early return. The per-burst result was always
            # in the log and never summarised -- the same gap #296 closed for decode
            # latency, and the more basic number of the two.
            # `command_mode` is stamped on the event at classification time. Without
            # it the gauge averaged instructions and dictation together, which broke
            # in both directions: a matched command types nothing by design and
            # scored as a success, an unmatched one scored as a failure. Measured
            # here, four unrecognised commands in six bursts read as `typed: 0 of 6
            # (0%)` on a machine whose dictation was working.
            self._outcomes.record(
                classify_outcome(
                    event.get("discard_reason"), pipeline_failed=pipeline_failed
                ),
                command=bool(event.get("command_mode")),
            )
            # Non-silent capture that produced a transcript means the mic is working:
            # reset the silent streak and remember this device as the auto-heal target.
            #
            # The test is `capture_proved`, not "was it typed". Most discard reasons are
            # set *after* a transcript exists and decide only where the text goes -- an
            # unmatched command, no editable target -- and those prove the microphone
            # works just as well as typing does. Requiring no discard reason at all meant
            # a command-key burst was neither a success nor a discard, so it left the
            # streak standing: measured here, "2 silent clips in a row" spanning an hour
            # that contained three good captures.
            if event.get("raw_text") and capture_proved(event.get("discard_reason")):
                self._note_good_capture()
            # Predictive Completion (ADR-v2-016): a burst that produced words and did not
            # end in dictation typed (or in an answer to the offer) changed the screen in
            # some other way -- a command, an undo, a refusal. What the model was shown no
            # longer matches it, so the offer and the context both go. A silent burst
            # produced no words and leaves the offer standing.
            if (
                self._predict is not None
                and event.get("raw_text")
                and not event.get("predict_continues")
            ):
                try:
                    self._predict.interrupt()
                except Exception:
                    log.debug("Predictive completion reset failed", exc_info=True)
            if self._corpus is not None and (
                event.get("raw_text") or event.get("discard_reason")
            ):
                cap_audio = clip if self._config.learning.capture_audio else None
                if event.get("discard_reason") == "voiceguard_rejected":
                    cap_audio = None  # likely a third party's voice: never kept (ADR-019)
                self._corpus.write(event, cap_audio, sample_rate)
            # Edit capture (signal b): for plain dictation, read the editor back
            # shortly and record any in-place correction.
            if (
                self._edit_watcher is not None
                and event.get("injected")
                and event.get("final_text")
                and event.get("intent_type", "dictate") == "dictate"
            ):
                self._edit_watcher.watch(event["final_text"])
            with self._lock:
                self._state.audio_level = 0.0  # recording done — overlay calms down
                if self._state.state in (TrayState.TRANSCRIBING, TrayState.INJECTING) or (
                    # A burst that put up the idle-unload reload's LOADING and returned
                    # before the load ended (a silent discard). Start-up's own LOADING
                    # has `ready` False and is never touched here.
                    self._state.state == TrayState.LOADING and self._state.ready
                ):
                    # IDLE, or MEETING when a meeting is recording: `_on_hold_start`
                    # overwrote MEETING with RECORDING, and going back to IDLE here told
                    # the tray (and the device monitor) the meeting had ended.
                    self._state.state = self._resting_state()

    def _resting_state(self) -> TrayState:
        """The state the daemon returns to when a burst or a read-back ends.

        ``MEETING`` while a meeting is being captured, otherwise ``IDLE``. A dictation
        burst during a meeting passes through RECORDING / TRANSCRIBING / INJECTING and
        must come back to MEETING, or every surface that reads the state (the tray, the
        device monitor's "is it safe to re-initialise PortAudio") believes the meeting
        stream is gone. Caller holds ``self._lock``.
        """
        if self._meeting_controller is not None:
            return TrayState.MEETING
        return TrayState.IDLE

    def _on_audio_chunk(self, chunk: np.ndarray) -> None:
        """Called from the sounddevice audio thread for each recorded chunk."""
        # Publish the live mic level for the overlay. Same metric as the VAD
        # gate (mean(|samples|), cf. _on_hold_end / system.miclevel), kept cheap
        # because this runs on the audio callback thread.
        if chunk.size:
            with self._lock:
                self._state.audio_level = float(np.abs(chunk).mean())
        if self._streaming_active and self._stream_engine is not None:
            self._stream_engine.push(chunk)
        # ADR-v2-101: queue only (a copy under a short lock); YIN runs on the watcher thread.
        if self._hesitation is not None and self._autostop is not None and self._autostop.latched:
            self._hesitation.push(chunk)

    # ---- Audio-input resilience (device change + silent-streak) -------------

    def _recording_in_flight(self) -> bool:
        """True while the daemon is anything but IDLE: the device monitor touches nothing."""
        with self._lock:
            # A meeting owns a live input stream even in a moment when the state shows
            # something else (a dictation burst passes through RECORDING and back).
            return (
                self._state.state != TrayState.IDLE
                or self._meeting_controller is not None
                or self._side_take is not None  # ask_human / Punch-In: state stays IDLE
            )

    def _level_stream_owners(self) -> list:
        """The hands-free features that may hold a level stream while the daemon is IDLE.

        Each answers the device monitor's `LevelStreamOwner` surface (`mic_open`,
        `mic_engaged`, `release_mic_for_rescan`, `reacquire_mic_after_rescan`), so the
        monitor can close their streams for a PortAudio re-init and let them reopen.
        """
        owners = (
            self._vocaljoystick,
            getattr(self, "_mouthswitch", None),
            self._morsevox,
        )
        return [owner for owner in owners if owner is not None]

    def _audio_idle(self) -> bool:
        """True when no recording is in flight and no stream is open — safe to reinit now.

        The device monitor asks this immediately before every PortAudio re-init. When a
        level stream is open it does not simply wait any more: it asks the owners to close
        (`_level_stream_owners`), asks this again, re-inits, and lets them reopen.
        """
        with self._lock:
            # A running meeting holds an input stream that a PortAudio re-init would
            # kill, whatever the state reads at this instant.
            idle = (
                self._state.state == TrayState.IDLE
                and self._meeting_controller is None
                and self._side_take is None
            )
        # The Vocal Joystick keeps the daemon IDLE while its own stream is open; a PortAudio
        # reinit under that stream would close it, so this is False while it is open.
        joystick = self._vocaljoystick
        switch = getattr(self, "_mouthswitch", None)  # the same, for the Mouth-Sound Switch
        morse = self._morsevox  # the same for Vocal Morse's level stream
        return (
            idle
            and not (joystick is not None and joystick.mic_open)
            and not (switch is not None and switch.mic_open)
            and not (morse is not None and morse.mic_open)
        )

    def _active_device_name(self) -> str | None:
        """The mic capture would currently use: the pin, else the OS default."""
        pinned = self._config.audio.device
        if pinned:
            return pinned
        try:
            from yazses.audio.devices import current_default_input_name

            return current_default_input_name()
        except Exception:
            return None

    def _mic_actions(self):
        """The [Re-calibrate] [Pin this mic] [Ignore] buttons for a mic toast."""
        from yazses.system.notify import NotifyAction

        return [
            NotifyAction("recalibrate", "Re-calibrate"),
            NotifyAction("pin", "Pin this mic"),
            NotifyAction("ignore", "Ignore"),
        ]

    def _on_mic_action(self, key: str) -> None:
        """Dispatch a clicked notification button (runs on the notifier thread)."""
        if key == "recalibrate":
            self._recalibrate_mic()
        elif key == "pin":
            self._pin_current_mic()
        # "ignore" (and anything else) — no-op.

    def _notify_mic(self, title: str, body: str, *, actions: bool = True) -> None:
        """Fire a desktop notification about the mic; never raises."""
        if actions:
            # Open the spoken-answer window (ADR-022). Only for toasts that actually
            # ask something -- the nine informational ones pass actions=False, and
            # arming "ignore" after a toast with no buttons would be a control word
            # with nothing to control.
            self._mic_prompt.ask(time.time())
        try:
            from yazses.system import notify as notify_mod

            urgency, expire_ms = notify_mod.toast_policy(bool(actions))
            notify_mod.notify(
                title,
                body,
                urgency=urgency,
                expire_ms=expire_ms,
                actions=self._mic_actions() if actions else None,
                on_action=self._on_mic_action if actions else None,
            )
        except Exception:
            log.exception("Mic notification failed")

    def _on_default_device_changed(self, prev: str | None, cur: str | None) -> None:
        """Callback from the DeviceMonitor when the OS default input flips."""
        log.info("Default input device changed: %r -> %r", prev, cur)
        with self._lock:
            self._state.device_changed_at = time.time()
            self._state.input_device = cur
        body = (
            f"Input switched to '{cur}' (was '{prev}').\n"
            "If dictation stops working, re-calibrate or pin your mic:\n"
            "  yazses mic-level --set   ·   yazses audio use <name>"
        )
        self._notify_mic("🎤 Microphone changed", body)

    def _note_silent_discard(self, *, toast: bool = True) -> str | None:
        """Register a silent-discard; auto-heal + notify once a streak forms.

        Returns the device capture was auto-healed to by this call, else None.
        ``toast=False`` is for a caller that sends its own, more specific notification.
        """
        streak = self._silent_streak.record_silent()
        with self._lock:
            self._state.silent_streak = streak
        threshold = self._config.audio.silent_streak_threshold
        if not self._silent_streak.should_notify(threshold):
            return None
        if self._healed_this_streak:
            return None  # already acted for this streak; don't re-fire every clip
        self._healed_this_streak = True

        active = self._active_device_name()
        last_good = self._state.last_good_device
        healed = False
        if (
            self._config.audio.auto_heal_device
            and last_good
            and last_good != active
            and self._recorder is not None
        ):
            # Switch the live recorder back to the last device that produced usable
            # audio. Resolved by name at the next start(), so it survives index shifts.
            self._recorder.device = last_good
            with self._lock:
                self._state.input_device = last_good
            healed = True

        # The guard's only other output is a desktop toast, and a delivered toast
        # leaves nothing behind: `notify.py` logs at INFO *only* when notify-send is
        # unavailable, so on a working desktop this fired silently unless it also had
        # somewhere to heal to -- and it has somewhere only if the microphone has
        # actually changed, which is the rarer half of what the guard catches.
        # `yazses logs` is where the product sends someone whose dictation stopped,
        # and `yazses report` bundles that tail into a bug report; both showed the run
        # of discards with no sign the daemon had noticed. Logged before the notify
        # opt-out below, because `silent_streak_notify = false` is exactly the case
        # where a log line is the only record that can exist.
        log.info(
            "No text from %d burst(s) in a row (device %r, threshold %d) -- %s.",
            streak,
            active,
            threshold,
            f"auto-healed capture to '{last_good}' (last-good)"
            if healed
            else "no different last-good device to switch to",
        )

        if not toast or not self._config.audio.silent_streak_notify:
            return last_good if healed else None
        # One implementation for every surface. `yazses audio status` used to phrase
        # this fault differently and name no command at all, so the advice `yazses
        # status` sends you to was a dead end.
        from yazses.audio.device_monitor import silent_streak_advice

        headline, remedies = silent_streak_advice(
            streak, active=active, last_good=last_good, healed=healed
        )
        body = "\n".join([headline, *remedies])
        title = "🔇 Mic recovered" if healed else "🔇 Dictation isn't hearing you"
        self._notify_mic(title, body)
        return last_good if healed else None

    def _note_good_capture(self) -> None:
        """A clip produced usable audio — reset the streak, remember the device."""
        self._silent_streak.record_success()
        # Working dictation is proof the gate is fine; don't retune off stale evidence.
        self._adaptive_vad.observe_speech(0.0)
        self._healed_this_streak = False
        name = getattr(self._recorder, "current_device_name", None)
        with self._lock:
            self._state.silent_streak = 0
            if name:
                self._state.last_good_device = name
                self._state.input_device = name

    def _maybe_retune_threshold(self, current: float) -> None:
        """Lower the silence gate when it is demonstrably swallowing this user's voice.

        The threshold is machine-, room- and voice-dependent, so the shipped default fits
        nobody in particular and a value calibrated once stops fitting as soon as anything
        changes. When it drifts too high the failure is invisible — you speak and nothing
        appears — so it is the one worth healing without being asked. Raising the gate
        stays manual: leaked room noise shows up in the transcript, where the user can see
        it and act.

        Persisted to config.toml so the fix survives a restart, and announced, because a
        setting that changes itself silently is its own kind of unreliability.
        """
        proposed = self._adaptive_vad.suggest(current)
        if proposed is None:
            return
        self._adaptive_vad.reset()
        try:
            from dataclasses import replace

            from yazses.system import miclevel

            miclevel.update_threshold_in_config(
                self._platform.paths.config_file, round(proposed, 5)
            )
            with self._lock:
                self._config = replace(
                    self._config,
                    accessibility=replace(
                        self._config.accessibility, vad_threshold=proposed
                    ),
                )
            log.info(
                "Speech kept falling below the silence gate — lowered vad_threshold "
                "%.4f -> %.4f and saved it. Say something to check.",
                current, proposed,
            )
            self._notify_mic(
                "🎤 Microphone sensitivity adjusted",
                f"Your voice was being treated as silence. The threshold is now "
                f"{proposed:.4f} (was {current:.4f}). Try dictating again.",
                actions=False,
            )
        except Exception:
            log.exception("Adaptive threshold retune failed")

    def _recalibrate_mic(self) -> None:
        """[Re-calibrate] action: measure the room, then the voice, and write the gate.

        This used to record ONE 3 s clip, assume it was speech, and write half its
        level. That is the rule `yazses mic-level` dropped in v2.36.0: a clip does not
        say whether it was speech, so an empty room was recommended a gate below its
        own noise, and a loud sentence a gate above the same person's quieter speech
        (issue #579: a gate of 0.0220 set from a 0.0441 sample then rejected 0.0208
        speech). Both ends are measured now and `miclevel.calibrate` places the gate
        between them -- or refuses, in which case nothing is written.
        """
        try:
            from dataclasses import replace

            from yazses.system import miclevel

            sr = self._config.audio.sample_rate
            device = self._config.audio.device or None

            self._notify_mic(
                "🎤 Re-calibrating — stay quiet",
                f"Measuring the room for {_RECAL_ROOM_S:.0f} seconds.",
                actions=False,
            )
            time.sleep(_RECAL_LEAD_S)
            ambient = miclevel.analyze(miclevel.record(_RECAL_ROOM_S, sr, device=device), sr)

            self._notify_mic(
                "🎤 Now speak normally",
                f"Say a sentence at your usual dictation volume ({_RECAL_SPEECH_S:.0f} seconds).",
                actions=False,
            )
            time.sleep(_RECAL_LEAD_S)
            speech = miclevel.analyze(miclevel.record(_RECAL_SPEECH_S, sr, device=device), sr)

            result = miclevel.calibrate(ambient, speech)
            if not result.ok:
                log.info("Re-calibrate refused, vad_threshold unchanged: %s", result.reason)
                self._notify_mic(
                    "Mic not changed",
                    f"{result.reason[:1].upper()}{result.reason[1:]}. Nothing was changed. "
                    "Try again, speaking at your normal volume, or run "
                    "`yazses mic-level --set`.",
                    actions=False,
                )
                return

            threshold = result.recommended_threshold
            try:
                miclevel.update_threshold_in_config(self._platform.paths.config_file, threshold)
            except Exception as exc:
                log.warning("Re-calibrate could not save vad_threshold: %s", exc)
                self._notify_mic(
                    "Mic not changed", f"The new threshold was not saved: {exc}", actions=False
                )
                return
            with self._lock:
                self._config = replace(
                    self._config,
                    accessibility=replace(
                        self._config.accessibility, vad_threshold=threshold
                    ),
                )
            log.info(
                "Re-calibrated vad_threshold -> %.4f (room %.4f, voice %.4f)",
                threshold, ambient.mean_abs, speech.mean_abs,
            )
            self._notify_mic(
                "✅ Mic re-calibrated",
                f"vad_threshold set to {threshold:.4f}, between your room "
                f"({ambient.mean_abs:.4f}) and your voice ({speech.mean_abs:.4f}). "
                "Try dictating again.",
                actions=False,
            )
        except Exception:
            log.exception("Re-calibrate action failed")

    def _pin_current_mic(self) -> None:
        """[Pin this mic] action: write [audio] device to the current default."""
        try:
            from yazses.audio.devices import current_default_input_name

            name = current_default_input_name()
            if not name:
                return
            self._apply_pin(name)
        except Exception as exc:
            log.exception("Pin-mic action failed")
            self._notify_mic("Mic not pinned", str(exc), actions=False)

    def _apply_pin(self, name: str) -> None:
        """Pin capture to ``name`` (a device-name substring); ``""`` = follow OS default.

        Writes ``[audio] device``, retargets the live recorder, updates config + state,
        and notifies. Shared by the notification [Pin] action and the tray/IPC path so
        pinning takes effect immediately without a restart.
        """
        from dataclasses import replace

        from yazses.system.configedit import set_config_key

        name = (name or "").strip()
        set_config_key(self._platform.paths.config_file, "audio", "device", name)
        if self._recorder is not None:
            self._recorder.device = name or None
        with self._lock:
            self._config = replace(
                self._config, audio=replace(self._config.audio, device=name)
            )
            self._state.input_device = name or None
        if name:
            log.info("Pinned input device: %r", name)
            self._notify_mic(
                "📌 Microphone pinned",
                f"Capture pinned to '{name}'. It won't be stolen by a device change.",
                actions=False,
            )
        else:
            log.info("Unpinned input device — following OS default.")

    def _recheck_input_block(self) -> None:
        """Ask the platform again, just before typing, whether the window will take it.

        The hold-start answer can be stale: the user may click into an administrator
        window while speaking, and a dictation can start without the hotkey at all
        (hands-free switches, the tray). So this is the check that decides. A block
        found now overrides; a block that has since gone clears the verdict it caused.
        """
        probe = self._input_block_probe
        if probe is None or self._config.injection.target_guard == "off":
            return
        try:
            reason = probe()
        except Exception:
            return  # cannot tell is not a block
        with self._lock:
            if reason:
                self._state.target_ok = False
                self._state.target_block = reason
            elif self._state.target_block is not None:
                self._state.target_ok = None
                self._state.target_block = None

    def _detect_target_async(self) -> None:
        """Resolve whether there's a text target for this burst, off the hot path."""
        with self._lock:
            self._probe_seq += 1
            seq = self._probe_seq
            self._state.target_ok = None
            self._state.target_block = None
            # Unknown until the probe answers: a role left from the previous window
            # would refuse (or shape) this burst for a field it is not typed into.
            self._state.app_class = ""
            self._state.field_role = ""
        detector = self._target_detector
        reader = self._field_detector()
        if reader is not None:
            # A cached read, so done here: the probe below can answer after a short
            # burst is already decoded, and that burst must still be refused in a
            # password box.
            role = self._current_field_role()
            with self._lock:
                self._state.field_role = role
        if detector is None or self._command_mode:
            return  # guard off, or command mode types no text

        threading.Thread(
            target=self._probe_target, args=(detector, seq),
            name="target-detect", daemon=True,
        ).start()

    def _probe_target(
        self, detector: TargetDetector, seq: int | None = None
    ) -> tuple[bool | None, str | None, str]:
        """Ask *detector* about the focused window and record the answer. Blocks.

        *seq* is the burst the question was asked for (None: the latest one, as of
        now). An answer that arrives after a newer burst reset the fields is not
        recorded: it describes a window that burst may not be typing into. Returns
        ``(target_ok, target_block, field_role)`` for the caller's own use either way.
        """
        if seq is None:
            with self._lock:
                seq = self._probe_seq
        try:
            ok = detector.resolve()
            block = getattr(detector, "last_block_reason", None)
            app_class = detector.get_app_class()
            field_role = detector.get_field_role()
        except Exception:
            ok = None
            block = None
            app_class = ""
            field_role = ""
        with self._lock:
            if seq == self._probe_seq:
                self._state.target_ok = ok
                self._state.target_block = block
                self._state.app_class = app_class
                self._state.field_role = field_role
        return ok, block, field_role

    def _handle_staged(self, request: Request) -> dict[str, object]:
        """`yazses staged status|commit|discard|undo` over IPC.

        Available whether or not staged mode is enabled, so `status` can answer
        honestly instead of erroring, and so text already staged can still be
        committed after the feature is turned off.
        """
        action = str((request.params or {}).get("action") or "status").lower()

        if action == "commit":
            return self._commit_staged_by_request()

        if action == "discard":
            dropped = self._staged.discard()
            return {"ok": True, "discarded_words": count_words(dropped),
                    "pending": self.staged_state()}

        if action == "undo":
            removed = self._staged.undo()
            return {"ok": removed, "pending": self.staged_state()}

        # Everything pending, for review on request. Only in this reply: `status`
        # carries `staged_state()`, which feeds reports and must stay short.
        return {"ok": True, "pending": self.staged_state(), "text": self._staged.text}

    def _commit_staged_by_request(self) -> dict[str, object]:
        """`yazses staged commit`: type the buffer under the same guards speech has.

        No hold preceded this, so the target is looked up now instead of trusting the
        answer left over from the last one. Whatever refuses or fails, the bursts go
        back in front of the buffer with their boundaries intact. The exception is the
        no-text-target guard having put the text on the clipboard, as for speech.
        """
        result = self._staged.commit()
        if not result.committed:
            return {"ok": False, "committed": False, "detail": "nothing staged",
                    "pending": self.staged_state()}

        def _kept(detail: str) -> dict[str, object]:
            self._staged.requeue(list(result.chunks))
            return {"ok": False, "committed": False, "detail": detail,
                    "pending": self.staged_state()}

        with self._lock:
            remote = self._remote_injector
        if remote is None and self._injector is None:
            return _kept("no injector available")

        event: dict = {}
        text = self._continued(result.text)
        try:
            detector = self._target_detector
            ok, block, role = None, None, None
            if detector is not None:
                ok, block, role = self._probe_target(detector)
            elif self._field_detector() is not None:
                role = self._current_field_role()
            self._recheck_input_block()
            with self._lock:
                target_ok = self._state.target_ok
            # A hold that began meanwhile reset the shared answer; this commit's
            # own one still stands. (A block is `_recheck_input_block`'s to decide.)
            if target_ok is None and ok is False and block is None:
                target_ok = False
            if (
                self._config.injection.target_guard != "off"
                and target_ok is False
                and self._handle_no_target(text)
            ):
                if self._no_target_copied:
                    return {"ok": False, "committed": False,
                            "detail": "no text field is focused; copied to the clipboard",
                            "pending": self.staged_state()}
                return _kept("no text field is focused; the text is still staged")
            if self._config.fieldaware.enabled:
                shaped = self._fieldaware_shape(text, event, role)
                if shaped is None:
                    return _kept("the focused field does not take dictation; "
                                 "the text is still staged")
                text = shaped
            text = self._as_suggestion(text, event)
            injector = self._active_injector()
            # The caret may have moved since anything recorded earlier was typed.
            self._forget_typed_text()
            injector.inject(text)
        except Exception as exc:
            return _kept(str(exc))
        self._record_typed(text)
        return {"ok": True, "committed": True, "text": result.text,
                "pending": self.staged_state()}

    def _continued(self, text: str) -> str:
        """*text* with the separator it needs when it continues a recent burst."""
        window_ms = self._config.injection.continuation_window_ms
        if window_ms <= 0:
            return text
        had_recent = (
            self._last_dictation_monotonic is not None
            and (time.monotonic() - self._last_dictation_monotonic) <= window_ms / 1000.0
        )
        return continuation_prefix(
            text,
            had_recent_injection=had_recent,
            previous_tail=getattr(self, "_last_dictation_tail", ""),
        ) + text

    def _as_suggestion(self, text: str, event: dict) -> str:
        """Suggestion-Mode (ADR-v2-113): wrap *text* as a proposed insertion."""
        if not self._config.suggestmode.enabled:
            return text
        from yazses.suggestmode.critic import to_criticmarkup

        lead = text[: len(text) - len(text.lstrip())]
        body = text.strip()
        if not body:
            return text
        event["suggestmode"] = True
        return lead + to_criticmarkup("insert", body)

    def _record_typed(self, text: str) -> None:
        """What a typed burst leaves behind: spacing state, undo records, Send to, echo."""
        self._last_dictation_monotonic = time.monotonic()
        self._last_dictation_tail = text[-1:]
        if self._config.revise.enabled:
            self._ledger.record(text)
        if self._timeline is not None:
            self._timeline.record(text)
        # Send to (ADR-031): the burst "send to Claude" hands over when staged
        # mode is off. Only while the feature is on — off, nothing is kept.
        if self._config.sendto.enabled:
            self._sendto_last_burst = text
        # Read-Back Loop: speak the final transcript back (dictation only).
        self._maybe_read_back(text)

    def staged_state(self) -> dict[str, object]:
        """The buffer as the CLI, the tray and the overlay see it."""
        return {
            "enabled": self._config.staged.enabled,
            "spoken_commit": self._config.staged.spoken_commit,
            "bursts": len([c for c in self._staged.chunks if c.strip()]),
            "words": count_words(self._staged.text),
            "preview": self._staged.preview(),
            "summary": staged_describe(self._staged),
        }

    def _send_to(self, target: str) -> dict[str, object]:
        """Hand the staged buffer or the last burst to *target*, pre-filled (ADR-031).

        The text is chosen by `sendto.targets.choose_text`: the staged buffer when
        staged mode is on — "send to Claude" is then a commit target beside typing it —
        otherwise the last burst this daemon typed. Only the bursts that were handed
        over are cleared, and only after a confirmed hand-off: every refusal (too
        long, nothing staged, the client did not open) and an unconfirmed one (the
        desktop has not answered yet) keep them, as is anything staged meanwhile.

        Returns a dict with no text in it: target, label, character count, the reason
        on refusal and the user-facing message. `sendto.handoff` logs the target and
        the length, never the text.
        """
        from yazses.sendto.handoff import hand_off
        from yazses.sendto.targets import choose_text
        from yazses.staged.buffer import join_chunks

        # A copy: dictation can stage more while the desktop is still answering.
        sent_chunks = list(self._staged.chunks)
        choice = choose_text(
            staged_enabled=self._config.staged.enabled,
            staged_text=join_chunks(sent_chunks),
            last_burst=self._sendto_last_burst,
        )
        result = hand_off(target, choice.text, opener=self._sendto_opener,
                          staged=choice.source == "staged")
        if result.ok and not result.pending and choice.source == "staged":
            self._staged.discard_sent(sent_chunks)
        self._notify_sendto(result.message)
        return {**result.as_dict(), "source": choice.source}

    def _handle_send_to(self, request: Request) -> dict[str, object]:
        """`yazses send-to <client>` (no TEXT) over IPC. Refuses while the feature is off.

        Takes a target name only. Explicit text from the CLI is handed off in the CLI's
        own process and never travels over this socket, so no caller can use the daemon
        to open a URL with text of its choosing.
        """
        from yazses.sendto.handoff import disabled_result

        target = str((request.params or {}).get("target") or "")
        if not self._config.sendto.enabled:
            return {**disabled_result(target).as_dict(), "source": ""}
        return self._send_to(target)

    def _notify_sendto(self, message: str) -> None:
        """Say what the hand-off did. The message holds counts, never the text."""
        try:
            from yazses.system.notify import notify

            notify("YazSes — send to", message, log_body=False)
        except Exception:  # pragma: no cover - notification is never load-bearing
            log.debug("Send-to notification failed", exc_info=True)

    def _mic_answer_gate(self, text: str, event: dict) -> str | None:
        """Spoken answer to the mic guard's toast. The text to type, or None.

        Runs **after** the command-safety and check-digit gates and **before**
        staged dictation, and both halves of that are deliberate.

        After the safety gates, because a held `rm -rf` must keep first claim on the
        utterance: putting this first would let "ignore" answer a mic toast while a
        dangerous command sat waiting. It cannot steal their release words either --
        the vocabularies do not overlap -- and if a command *is* held, saying a mic
        answer discards it as an implicit cancel, which is the safe direction.

        Before staged dictation, for the reason ADR-021 gives for the others: the
        staged buffer would swallow the answer as ordinary text.
        """
        from yazses.audio.mic_prompt import match_mic_answer

        now = time.time()
        if not self._mic_prompt.is_open(now, self._config.audio.voice_answer_window_s):
            return text
        answer = match_mic_answer(text)
        if answer is None:
            return text

        self._mic_prompt.close()
        event["mic_answer"] = answer
        log.info("Mic guard: answered %r by voice.", answer)
        try:
            self._on_mic_action(answer)
        except Exception:
            # The answer was still consumed -- typing "re-calibrate" into the user's
            # document because re-calibration failed would be the worse outcome.
            log.exception("Mic guard: spoken action %r failed", answer)
        return None

    # The held slot carries a command (command key, with its intent) or plain text
    # (dictation, a snippet, a [checkdigit] number). Call these before the intent
    # is cleared.
    def _held_is_command(self) -> bool:
        return getattr(self, "_cmdsafety_intent", None) is not None

    def _held_confirmed_message(self) -> str:
        if self._held_is_command():
            return "Confirmed — running the held command."
        return "Confirmed — releasing the held text."

    def _held_cancelled_message(self) -> str:
        if self._held_is_command():
            return "Cancelled — the command was not run."
        return "Cancelled — the held text was not typed."

    def _held_discarded_message(self) -> str:
        what = "command" if self._held_is_command() else "text"
        return f"Discarded the held {what} — it was not confirmed."

    def _cmdsafety_gate(self, text: str, event: dict) -> str | None:
        """Command Safety Gate (ADR-v2-065). The text to type, or None when nothing types.

        Three outcomes, in the order they are checked:

        1. **A control word while something is held.** "confirm" releases the held
           command and returns *it* — not the word "confirm", which would type the
           word into the shell instead of running the command. An explicit cancel
           discards it and types nothing.
        2. **Anything else while something is held.** The held command is discarded
           and the new utterance is typed normally. This is deliberate: the
           alternative is a modal state where the daemon ignores everything until the
           magic word is said, and a user who has forgotten the word — or whose
           "confirm" was mis-heard — is stuck with dictation apparently broken. The
           safe direction is losing the dangerous command, never running it by
           accident, so an implicit cancel costs one re-dictation and nothing else.
        3. **Nothing held.** A dangerous command is held and announced; everything
           else passes through untouched.

        The gate never raises into the dictation path — notification is best-effort
        and the text either types or does not.
        """
        from yazses.cmdsafety.classify import assess_command
        from yazses.cmdsafety.spoken import match_control

        control = match_control(
            text,
            self._config.cmdsafety.confirm_words,
            self._config.cmdsafety.cancel_words,
        )

        if self._cmdsafety.pending is not None:
            if control == "confirm":
                released = self._cmdsafety.confirm()
                event["cmdsafety_action"] = "confirm"
                self._notify_cmdsafety(self._held_confirmed_message())
                if self._cmdsafety_dispatch_held():
                    # It came from command mode, so it has been re-dispatched with its
                    # Return. Nothing is left to type.
                    return None
                return released
            cancelled = self._held_cancelled_message()
            discarded = self._held_discarded_message()
            self._cmdsafety.cancel()
            self._cmdsafety_intent = None
            if control == "cancel":
                event["cmdsafety_action"] = "cancel"
                self._notify_cmdsafety(cancelled)
                return None
            # Neither word: drop the held command and treat this as ordinary dictation.
            event["cmdsafety_action"] = "implicit_cancel"
            self._notify_cmdsafety(discarded)

        if not self._config.cmdsafety.enabled:
            return text  # only here to answer a check-digit hold

        risk = assess_command(text)
        if self._cmdsafety.submit(text) is None:
            event["cmdsafety_action"] = "held"
            event["cmdsafety_reason"] = risk.reason
            log.warning("Command safety: holding a dangerous command (%s).", risk.reason)
            self._notify_cmdsafety(
                f"Held: {risk.reason}. Say “confirm” to type it."
            )
            return None
        return text

    def _cmdsafety_command_gate(self, intent: CommandIntent, event: dict) -> bool:
        """Should this COMMAND dispatch, or wait for a spoken confirm? (ADR-v2-065)

        The gate was wired only onto the dictation branch of `_on_hold_end`, so it was
        never consulted for a command. That left the one path that *executes*
        unprotected: `_run_terminal` types `run_command`'s payload AND presses Return,
        while `assess_command("rm -rf build")` returns **dangerous** on both routes and
        only the dictation route asked.

        The argument for leaving it was that command mode is itself the confirmation.
        It is not a sufficient one: holding the key says *"this is a command"*, and the
        gate exists because a **misheard** command is as dangerous as an unintended one.
        Holding a key does not protect against mishearing.

        Scoped to `run_command` deliberately. `run_tests` and `run_build` expand to fixed
        strings this project chose (`pytest`, `make build`) rather than to anything the
        user said, so gating them would be friction that protects nobody. `run_last`
        presses Up+Return and re-runs whatever the shell last had — genuinely risky, and
        genuinely unassessable, since the daemon cannot see the shell's history. It is
        left alone rather than guarded by a check that could only ever guess.

        Returns True when dispatch may proceed, False when the command is held.
        """
        from yazses.cmdsafety.classify import assess_command

        if intent.action != "run_command":
            return True
        cmd = intent.args.get("cmd", "")
        if not cmd:
            return True
        if self._cmdsafety.submit(cmd) is not None:
            return True

        # Held. Keep the intent beside the text so a confirm re-runs it as a command.
        self._cmdsafety_intent = intent
        risk = assess_command(cmd)
        event["cmdsafety_action"] = "held"
        event["cmdsafety_reason"] = risk.reason
        log.warning("Command safety: holding a dangerous command (%s).", risk.reason)
        self._notify_cmdsafety(f"Held: {risk.reason}. Say \u201cconfirm\u201d to run it.")
        return False

    def _cmdsafety_dispatch_held(self) -> bool:
        """Run the held COMMAND, if the held thing was one. True when it dispatched.

        Confirming a command must press Return, the way running it would have. Returning
        the released text to the dictation injector instead would type the command onto
        the prompt and stop — safer, but a different feature than the one being confirmed,
        and one the user has no way to tell apart from the gate having failed.
        """
        intent, self._cmdsafety_intent = self._cmdsafety_intent, None
        if intent is None:
            return False
        # A switch or hum confirms with no hold, so ask which field is focused now.
        injector = self._fieldaware_guard(
            intent, self._active_injector(), {}, self._current_field_role())
        if injector is None:
            return True
        self._forget_typed_text(intent.action)
        cmd_dispatch(intent, injector,
                     macro_table=self._macro_table,
                     macro_context=self._build_macro_context(),
                     keymap=self._command_keymap(),
                     primary_modifier=self._primary_modifier())
        return True

    def _cmdsafety_answer(self, text: str, event: dict) -> bool:
        """In COMMAND mode, is this burst the answer to a held command? (ADR-v2-065)

        Needed because command mode discards what it cannot classify. "confirm" is not a
        command, so it reaches `classify()` as DICTATE, falls through every handler and
        is dropped as `command_unmatched` — the release word swallowed by the very mode
        the user was in when the command was held. So the held state is checked before
        those handlers run.

        Mirrors `_cmdsafety_gate`'s three outcomes, including the implicit cancel: any
        other utterance discards the held command rather than leaving the daemon modal.
        Losing a dangerous command costs one re-dictation; running one by accident does
        not have a bounded cost.

        Returns True when this burst was consumed as an answer.
        """
        from yazses.cmdsafety.spoken import match_control

        if self._cmdsafety.pending is None:
            return False
        control = match_control(
            text,
            self._config.cmdsafety.confirm_words,
            self._config.cmdsafety.cancel_words,
        )
        if control == "confirm":
            held = self._cmdsafety.confirm()
            event["cmdsafety_action"] = "confirm"
            # The held item may be text (a snippet, "spell ...") and not a command.
            self._switch_release_held(held)
            return True
        cancelled = self._held_cancelled_message()
        discarded = self._held_discarded_message()
        self._cmdsafety.cancel()
        self._cmdsafety_intent = None
        if control == "cancel":
            event["cmdsafety_action"] = "cancel"
            self._notify_cmdsafety(cancelled)
            return True
        event["cmdsafety_action"] = "implicit_cancel"
        self._notify_cmdsafety(discarded)
        return False

    def _checkdigit_gate(self, text: str, event: dict) -> str | None:
        """Checksum-Validated Entry (ADR-021). The text to type, or None when it waits.

        Deliberately narrow, per ADR-021's rule that a confirmation is judged on how
        *rarely* it fires: this only holds an utterance that is a bare number, long
        enough for a checksum to mean anything, and failing every scheme whose length it
        fits. Prose containing a number, a short number, and any number that satisfies an
        applicable checksum all pass through with no comment.

        Reuses the command gate's held-command slot and its confirm word. A second guard
        with a second release phrase would be a second thing to remember at exactly the
        moment the user is already surprised.
        """
        from yazses.checkdigit.guard import check, describe

        # A pending hold is the command gate's to resolve — it owns the confirm word,
        # and re-checking the confirmation utterance here would hold "confirm" itself
        # for failing a checksum it was never a candidate for.
        if self._cmdsafety.pending is not None:
            return text

        result = check(
            text,
            self._config.checkdigit.schemes,
            min_digits=self._config.checkdigit.min_digits,
            want_suggestion=self._config.checkdigit.suggest_fix,
        )
        if not result.failed:
            return text

        self._cmdsafety.hold(text)
        event["checkdigit_action"] = "held"
        event["checkdigit_scheme"] = result.scheme
        if result.suggestion:
            event["checkdigit_suggestion"] = result.suggestion
        log.warning("Check digit: holding a number that fails %s.", result.scheme)
        # The message can quote the dictated number ("did you mean ...?").
        self._notify_cmdsafety(describe(result), quotes_user=True)
        return None

    def _reask_gate(self, text: str, words: list[Word], event: dict) -> str | None:
        """Confidence-Gated Re-Ask (ADR-v2-077). The text to type, or None when it waits.

        The logic lives in `yazses.reask.gate`; this only wires it. A hold that nobody
        answers goes to the clipboard rather than being typed ten seconds later into
        whatever has focus by then. A pending command-safety hold keeps first claim on
        the utterance, so this steps aside while one exists.
        """
        if self._cmdsafety.pending is not None:
            return text
        if self._reask is None:
            from yazses.reask.gate import ReaskGate

            self._reask = ReaskGate(self._reask_expired)
        try:
            verdict = self._reask.handle(
                text, [(w.text, w.probability) for w in words], self._config.reask.threshold
            )
        except Exception:  # a guard must never be the reason dictation stops
            log.exception("Re-ask gate failed; typing the text as heard.")
            return text
        if verdict.action:
            event["reask_action"] = verdict.action
            log.info("Re-ask: %s.", verdict.action)
        if verdict.prompt:
            try:
                from yazses.system.notify import notify

                # The prompt quotes the words in doubt: screen only, never the log.
                notify("YazSes \u2014 re-ask", verdict.prompt, log_body=False)
            except Exception:  # pragma: no cover - notification is never load-bearing
                log.debug("Re-ask notification failed", exc_info=True)
        return verdict.text

    def _reask_expired(self, text: str) -> None:
        """Timer thread: nobody answered, so keep the user's words on the clipboard."""
        from yazses.system.clipboard import set_clipboard

        copied = set_clipboard(text)
        log.info("Re-ask: no answer; text %s the clipboard.",
                 "copied to" if copied else "could NOT be copied to")
        try:
            from yazses.system.notify import notify

            notify(
                "YazSes \u2014 re-ask timed out",
                f"Your dictation is on the clipboard \u2014 paste it ({self._paste_chord()})." if copied
                else "Your dictation could not be copied; dictate it again.",
            )
        except Exception:  # pragma: no cover - notification is never load-bearing
            log.debug("Re-ask expiry notification failed", exc_info=True)

    def _predict_answer(self, text: str, event: dict, injector, stream_injector) -> bool:
        """Predictive Completion (ADR-v2-016). True when this burst answered the offer.

        The decision is ``PredictSession.resolve``'s; this applies it. An accept types the
        suggestion -- never the words "take it" -- through the same checks the scratch-that
        branch uses: no editable target means nothing is typed, and Field-Aware
        Dictation still gets to refuse a password box. A decline, or an accept that
        arrives after the offer expired, types nothing at all.

        A held dangerous command or an open re-ask keeps first claim on the utterance,
        exactly as `_reask_gate` steps aside for the command gate. The offer is then
        withdrawn by the ``finally`` block of `_on_hold_end`, because the burst did not
        answer it.

        Only "accept suggestion", "take it" and "discard" answer an offer. A one-word
        "No.", "Decline." or "Keep it." is not an answer: it is dropped (``DROPPED``),
        the offer goes, and the words are dictated like any other burst.
        """
        runtime = self._predict
        if runtime is None or runtime.pending is None:
            return False
        if self._cmdsafety.pending is not None or (
            self._reask is not None and self._reask.pending
        ):
            return False
        from yazses.predict.session import ACCEPT, DECLINE

        try:
            res = runtime.resolve(text)
        except Exception:  # an offer must never be the reason dictation stops
            log.exception("Predictive completion: resolving the offer failed")
            return False
        event["predict_action"] = res.action
        if not res.consumed:
            return False
        if stream_injector is not None:
            stream_injector.cancel()
        # An instruction, not dictation: keep it out of the dictation rate, as the
        # mouse grid does. An accept is counted as what it is -- typed text.
        event["command_mode"] = res.action != ACCEPT

        if res.action == DECLINE:
            event["predict_continues"] = True  # the screen is unchanged
            log.info("Predictive completion: suggestion declined.")
            return True
        if res.action != ACCEPT:
            event["predict_continues"] = True
            log.info("Predictive completion: the suggestion had expired; nothing typed.")
            self._notify_predict("That suggestion had expired, so nothing was typed.")
            return True

        typed = res.typed
        if self._state.target_ok is False:
            event["discard_reason"] = "predict_no_text_target"
            log.info("Predictive completion: no editable target, so the accepted "
                     "suggestion was not typed.")
            self._notify_predict("No text field is focused, so the suggestion was not typed.")
            return True
        if self._config.fieldaware.enabled:
            shaped = self._fieldaware_shape(typed, event)
            if shaped is None:
                return True
            typed = shaped
        injector.inject(typed)
        event["predict_continues"] = True
        event["intent_type"] = "predict_accept"
        self._last_dictation_monotonic = time.monotonic()
        self._last_dictation_tail = typed[-1:]
        # Recorded like any dictated burst, so "scratch that" and "undo" remove it.
        if self._config.revise.enabled:
            self._ledger.record(typed)
        if self._timeline is not None:
            self._timeline.record(typed)
        log.info("Predictive completion: accepted, typed %d chars.", len(typed))
        return True

    def _predict_submit(self, text: str, event: dict) -> None:
        """Hand a typed burst to the completion worker. Never blocks, never raises."""
        runtime = self._predict_runtime()
        if runtime is None:
            return
        with self._lock:
            app = self._state.app_class
        try:
            if runtime.submit(text, app):
                event["predict_requested"] = True
        except Exception:
            log.debug("Predictive completion submit failed", exc_info=True)
        event["predict_continues"] = True

    def _predict_runtime(self) -> PredictRuntime | None:
        """The completion worker, built on first use; None while off or dormant.

        Dormant means the model cannot run -- no ``[predict] model_path``, no
        llama-cpp-python, or a path that is not a file. That is said once, with the
        install command when a package is what is missing, and then nothing is retried
        until the daemon restarts: the dictation path does not pay a filesystem probe
        per burst for a feature that cannot work.
        """
        if self._predict is not None:
            return self._predict
        if self._predict_dormant or not self._config.predict.enabled:
            return None
        cfg = self._config.predict
        try:
            from yazses.predict.generator import LlamaCompleter, dormant_reason

            reason = dormant_reason(cfg.model_path)
            if reason is not None:
                self._predict_dormant = True
                self._warn_feature_inert("predict", reason + "; no suggestions are offered")
                return None
            from yazses.predict.runtime import PredictRuntime

            self._predict = PredictRuntime(
                LlamaCompleter(cfg.model_path, cfg.max_tokens), self._offer_prediction
            )
        except Exception:
            self._predict_dormant = True
            log.exception("Predictive completion could not start; staying dormant")
            return None
        return self._predict

    def _offer_prediction(self, suggestion: Suggestion) -> None:
        """Worker thread: show an offered completion on the notification surface.

        The one notification whose body is derived from dictation, deliberately: the
        suggestion is the feature, and it has to be read to be accepted. It is kept off
        the log -- ``log_body=False`` for the no-libnotify path, and only its word count
        at INFO here -- and the toast expires with the offer.
        """
        from yazses.predict.session import SUGGESTION_TTL_S

        log.info("Predictive completion: offering %d word(s).", suggestion.words)
        log.debug("Predictive completion offer: %r", suggestion.display)
        try:
            from yazses.system.notify import notify

            notify(
                "YazSes \u2014 suggestion",
                f"\u2026{suggestion.display}\n"
                "Say \u201ctake it\u201d or \u201caccept suggestion\u201d to type it; "
                "keep talking to dismiss it.",
                expire_ms=int(SUGGESTION_TTL_S * 1000),
                log_body=False,
            )
        except Exception:  # pragma: no cover - notification is never load-bearing
            log.debug("Predictive completion notification failed", exc_info=True)

    def _notify_predict(self, message: str) -> None:
        """Say what happened to an offer. Best-effort; never raises into dictation."""
        try:
            from yazses.system.notify import notify

            notify("YazSes \u2014 suggestion", message)
        except Exception:  # pragma: no cover - notification is never load-bearing
            log.debug("Predictive completion notification failed", exc_info=True)

    def _notify_cmdsafety(self, message: str, *, quotes_user: bool = False) -> None:
        """Say what the gate did. Best-effort; never raises into dictation.

        ``quotes_user`` keeps a message that repeats dictated text out of the log.
        """
        if not quotes_user:
            log.info("Command safety: %s", message)
        try:
            from yazses.system.notify import notify

            notify("YazSes — command safety", message, log_body=not quotes_user)
        except Exception:  # pragma: no cover - notification is never load-bearing
            log.debug("Command-safety notification failed", exc_info=True)

    @staticmethod
    def _cancel_stream_partials(use_streaming: bool, stream_injector) -> None:
        """Take back live partials a held/staged/consumed burst already typed (#796).

        Streaming types partial text at hold start, before any gate has seen the
        utterance. A gate that then consumes the burst (command-safety hold, check
        digit hold, re-ask, mic answer, staged stage/undo/discard/empty commit)
        returns without typing, so the partials would stay in the editor and a later
        commit would type on top of them. Same call the other early returns make.
        """
        if use_streaming and stream_injector is not None:
            stream_injector.cancel()

    def _hold_while_staged(self, intent: CommandIntent, event: dict) -> bool:
        """Keep a command off the document while staged text is pending.

        "undo" and "undo that" drop the last burst instead of pressing Ctrl+Z. Any
        other command that would edit or submit ("new line", "press enter", "run the
        tests") does nothing and says so. False when the command should run.
        """
        if not self._config.staged.enabled or self._staged.is_empty:
            return False
        if intent.action in _RUNS_WHILE_STAGED:
            return False
        event["injected"] = False  # whatever follows, nothing reaches the document
        if intent.action in ("undo", "undo_n"):
            try:
                count = int(intent.args.get("n", 1))
            except (TypeError, ValueError):
                count = 1
            self._undo_staged(count, event)
            return True
        event["discard_reason"] = "staged_pending"
        event["command_mode"] = True  # an instruction, not an attempt to dictate
        self._notify_staged(
            "Not done: text is still staged. Commit or discard it first, "
            "or use the command key."
        )
        return True

    def _undo_staged(self, count: int, event: dict) -> None:
        """Drop up to *count* of the newest staged bursts and say so."""
        removed = 0
        while removed < count and self._staged.undo():
            removed += 1
        event["staged_action"] = "undo"
        self._notify_staged("Removed the last staged burst." if removed == 1
                            else f"Removed {removed} staged bursts.")

    def _timeline_on_staged(
        self, action: str, count: int, scope: str, event: dict
    ) -> None:
        """A timeline "undo" or "redo" spoken while staged text is pending.

        The buffer holds whole bursts and no redo history, so what it cannot do
        exactly ("the last word", "redo") changes nothing and says so.
        """
        event["injected"] = False  # this edits the buffer or nothing, never the document
        if action == "undo" and scope in ("last", "burst"):
            self._undo_staged(count, event)
        elif action == "undo" and scope == "all":
            self._staged.discard()
            event["staged_action"] = "discard"
            self._notify_staged("Discarded everything pending.")
        else:
            event["discard_reason"] = "staged_pending"
            event["command_mode"] = True
            self._notify_staged(
                "Not done: while text is staged, only a whole burst can be undone."
            )

    def _stage_or_commit(
        self, text: str, event: dict, taken: list[str] | None = None,
        *, confirmed: bool = False,
    ) -> str | None:
        """Staged dictation (#294). The text to type, or None when nothing types.

        A spoken commit returns the **buffer contents**, not the utterance that
        triggered it — typing "commit that" into the editor would be an absurd but
        very easy bug. It is returned rather than injected here so the ordinary
        path still applies, including the no-text-target guard, which staged mode
        has no business bypassing. Everything else (staging, undo, discard, an
        empty commit) is terminal and returns None.

        A commit adds the bursts it took to *taken*, so the caller can put exactly
        those back if the text is not delivered.
        """
        action = staged_classify(text, spoken_commands=self._config.staged.spoken_commit)

        if action is StagedAction.UNDO:
            removed = self._staged.undo()
            event["staged_action"] = "undo"
            self._notify_staged("Removed the last staged burst." if removed
                                else "Nothing staged to remove.")
            return None

        if action is StagedAction.DISCARD:
            self._staged.discard()
            event["staged_action"] = "discard"
            self._notify_staged("Discarded everything pending.")
            return None

        if action is StagedAction.COMMIT:
            result = self._staged.commit()
            event["staged_action"] = "commit"
            if not result.committed:
                # Nothing pending is not the same as typing nothing: say so rather
                # than letting a commit look like it silently failed.
                self._notify_staged("Nothing staged to commit.")
                return None
            if taken is not None:
                taken.extend(result.chunks)
            return result.text

        # Ordinary dictation: stage it. A runaway buffer is a bug, not a workflow.
        # Not a just-confirmed item: it has left the held slot, so refusing it here
        # would lose it.
        if not confirmed and len(self._staged.chunks) >= max(1, self._config.staged.max_chunks):
            self._notify_staged(
                f"Staged buffer is full ({self._config.staged.max_chunks} bursts) — "
                "commit or discard it."
            )
            event["staged_action"] = "full"
            return None
        if not self._staged.stage(text):
            event["staged_action"] = "blank"
            self._notify_staged("Nothing added: there is no staged text to follow yet.")
            return None
        event["staged_action"] = "stage"
        event["staged_pending_words"] = count_words(self._staged.text)
        added = count_words(text)
        log.info("Staged %d word(s); %d burst(s) pending.",
                 added, len(self._staged.chunks))
        return None

    def _notify_staged(self, message: str) -> None:
        """Say what happened to the buffer. Best-effort; never raises into dictation."""
        log.info("Staged: %s", message)
        try:
            from yazses.system.notify import notify

            notify("YazSes", f"{message} {staged_describe(self._staged)}")
        except Exception:
            log.debug("Staged notification failed", exc_info=True)

    def _paste_chord(self) -> str:
        """The paste keystroke to name in a "it is on the clipboard" notice."""
        return "Cmd+V" if self._primary_modifier() == PRIMARY_MODIFIER_CMD else "Ctrl+V"

    def _handle_no_target(self, text: str) -> bool:
        """Handle a dictation with no text target. Returns True if injection was suppressed.

        ``clipboard`` → copy the transcript so it isn't lost, notify, and skip typing.
        ``warn`` → notify but let the caller type as usual. ``off`` never reaches here.
        """
        action = self._config.injection.target_guard
        # Whether the suppressed text is safe on the clipboard; a staged commit keeps
        # its buffer when it is not.
        self._no_target_copied = False
        with self._lock:
            block = self._state.target_block
        if block == "elevated":
            return self._handle_elevated_target(text, action)
        if action == "clipboard":
            from yazses.system.clipboard import set_clipboard

            copied = set_clipboard(text)
            self._no_target_copied = bool(copied)
            log.info("No text target -- transcript %s the clipboard.",
                     "copied to" if copied else "could NOT be copied to")
            body = (
                "No text field was focused, so your dictation was copied to the clipboard "
                f"— click where you want it and paste ({self._paste_chord()})."
                if copied
                else "No text field was focused and the clipboard copy failed; "
                "click into a text field and dictate again."
            )
            self._notify_mic("⌨ No place to type", body, actions=False)
            return True
        # "warn" — tell the user but still type (below).
        self._notify_mic(
            "⌨ No text field focused",
            "You may be dictating into the wrong place — click a text field first.",
            actions=False,
        )
        return False

    def _handle_elevated_target(self, text: str, action: str) -> bool:
        """The focused window runs as administrator, so Windows drops what we type.

        Same choice as any other missing target (clipboard, or warn and type anyway),
        with a message naming the real cause: "no text field" would send the user
        clicking around a window whose field is right there. Typing is not the remedy
        in either mode: under UIPI it reports success and delivers nothing.
        """
        fix = "To dictate into administrator windows, run YazSes as administrator."
        if action == "clipboard":
            from yazses.system.clipboard import set_clipboard

            copied = set_clipboard(text)
            self._no_target_copied = bool(copied)
            log.info("Focused window is elevated -- transcript %s the clipboard.",
                     "copied to" if copied else "could NOT be copied to")
            body = (
                "This window runs as administrator, and Windows does not let YazSes type "
                "into it. Your dictation was copied to the clipboard — paste it with "
                f"Ctrl+V. {fix}"
                if copied
                else "This window runs as administrator, and Windows does not let YazSes "
                f"type into it; the clipboard copy failed too. {fix}"
            )
            self._notify_mic("⌨ Can't type into this window", body, actions=False)
            return True
        log.info("Focused window is elevated -- typing anyway ([injection] target_guard = warn).")
        self._notify_mic(
            "⌨ Can't type into this window",
            "This window runs as administrator, and Windows does not let YazSes type into "
            f"it, so nothing will appear. {fix}",
            actions=False,
        )
        return False

    def _partial_poll_loop(self, stop: threading.Event) -> None:
        """Background thread: drain partial hypotheses and inject them.

        Re-reads ``stop`` immediately before injecting. Hold-release sets it, so
        without this check a partial that arrived while the previous injection
        was still running would be typed *after* the burst had ended. The
        injector's own seal is the real guarantee (this thread cannot win a race
        against ``commit``); this just avoids starting work already known to be
        pointless.

        Nothing is typed live while Redaction Ink masks. A partial is a few words of a
        burst, so a secret split across two of them cannot be recognised, and taking
        it back afterwards is too late for a screen share or a terminal.

        Nor into a field Field-Aware Dictation refuses: the refusal on release erases
        the partials, but the password box has held them by then. Once such a field is
        seen the burst types no more, even if focus moves on. An unknown role types,
        as for dictation.
        """
        redaction = self._config.redaction
        type_live = not (redaction.enabled and redaction.mode == "mask")
        while not stop.is_set():
            partial = self._stream_engine.get_partial() if self._stream_engine else None
            # Asked per partial, not only at hold start: focus can move mid-hold.
            if type_live and partial and partial.text and self._field_refuses_partials():
                type_live = False
            if (
                type_live
                and partial
                and partial.text
                and self._stream_injector is not None
                and not stop.is_set()
            ):
                log.debug("Streaming partial: %r", partial.text)
                try:
                    self._stream_injector.inject_partial(partial.text)
                except Exception as exc:
                    log.warning("Partial inject error: %s", exc)
            # Ghost Ahead: feed the confirmed-prefix stability to the anticipator so
            # a likely endpoint pre-warms the decode path. Harmless; the real commit
            # still happens on hold-release.
            if self._endpoint is not None and self._stream_engine is not None:
                silence_s = self._stream_engine.prefix_stable_for_ms() / 1000.0
                self._endpoint_prewarm_tick(self._stream_engine._last_emitted, silence_s)
            stop.wait(timeout=0.05)

    def _field_refuses_partials(self) -> bool:
        """Whether this burst's field, or the one focused now, refuses dictation.

        Silent: the release path is what tells the user.
        """
        if not self._config.fieldaware.enabled:
            return False
        from yazses.fieldaware.profile import profile_for_role

        with self._lock:
            burst_role = self._state.field_role
        return any(
            profile_for_role(role).refuse
            for role in (burst_role, self._current_field_role())
        )

    def _focused_field_refuses(self) -> bool:
        """Whether the field focused now refuses dictation. Silent."""
        if not self._config.fieldaware.enabled:
            return False
        from yazses.fieldaware.profile import profile_for_role

        return profile_for_role(self._current_field_role()).refuse

    def _may_erase_partials(self) -> bool:
        """False while a refused field has focus: the partials are not in it.

        They then stay on screen elsewhere, so the undo history is dropped: "scratch
        that" would count its backspaces over them.
        """
        if not self._focused_field_refuses():
            return True
        self._forget_typed_text()
        return False

    def _endpoint_prewarm_tick(
        self, partial_text: str, silence_s: float, now: float | None = None
    ) -> bool:
        """Observe the endpoint signal; pre-warm the decode path on a likely stop.

        Returns whether an endpoint fired. No-op (returns False) when [endpoint] is
        disabled. Pre-warm is harmless — it eagerly decodes the streaming buffer and
        discards the result; the authoritative transcript is unchanged.
        """
        if self._endpoint is None:
            return False
        if now is None:
            now = time.monotonic()
        fired = self._endpoint.observe(partial_text, silence_s, now=now)
        if (
            fired
            and self._config.endpoint.prewarm
            and self._stream_engine is not None
        ):
            try:
                self._stream_engine.prewarm()
            except Exception as exc:
                log.debug("Endpoint pre-warm failed: %s", exc)
        return fired

    def _drop_forgotten_caches(self) -> None:
        """Forget what was mined from the corpus once events have been deleted."""
        from yazses.learning.store import forget_generation

        generation = forget_generation(self._platform.paths.data_dir)
        if generation != self._corpus_generation:
            self._corpus_generation = generation
            self._personal_bias = None
            self._correction_table_cache = None

    def _personal_bias_terms(self) -> list[str]:
        """Corpus-mined biasing terms (Personal Adapter P1, ADR-v2-009).

        Computed once and cached: reads recent corpus transcripts and mines
        frequent personal phrases/words into Whisper biasing terms. Empty unless
        ``[personalize] enabled`` + ``bias_from_corpus`` AND the encrypted learning
        corpus (ADR-012) exists with content. Fully guarded and bounded (last 500
        events) — never breaks or slows dictation beyond the one-time mine.
        """
        pc = self._config.personalize
        wanted = pc.enabled and pc.bias_from_corpus and self._config.learning.enabled
        if wanted:
            self._drop_forgotten_caches()
        if self._personal_bias is not None:
            return self._personal_bias
        self._personal_bias = []  # cache "computed" even if we bail/error
        if not wanted or not (self._platform.paths.data_dir / "corpus.db").exists():
            return self._personal_bias  # opening a store would recreate a destroyed one
        try:
            from yazses.learning.capture import read_events
            from yazses.personalize.prompt_builder import mine_personal
            events = read_events(
                self._platform.paths.data_dir,
                self._config.meeting.participants_dir,
                wait=_CORPUS_MINE_WAIT_S,
            )
            if events is None:
                self._personal_bias = None  # busy: mine at the next burst
                return []
            texts = [e.final_text for e in events if e.final_text]
            self._personal_bias = mine_personal(
                texts[-500:], max_terms=pc.max_prompt_terms
            )
            if self._personal_bias:
                log.info("Personal Adapter: mined %d biasing term(s) from corpus.",
                         len(self._personal_bias))
        except Exception as exc:
            _warn_unreadable_corpus(exc)
            log.debug("Personal Adapter corpus mining failed; skipping", exc_info=True)
            self._personal_bias = []
        return self._personal_bias

    def _correction_table(self) -> dict[str, str]:
        """The mined ``{wrong: right}`` table for this session (ADR-v2-079).

        Computed once and cached, exactly like `_personal_bias_terms` and for the
        same reasons: the corpus read is bounded, guarded, and must never be
        repeated per burst.

        **Empty unless the learning corpus is on**, because the corrections it
        learns from are corpus events. That is the honest behaviour rather than a
        gap: `[corrdict] enabled` on its own has nothing to mine, so it changes
        nothing until the user also opts into capture (ADR-011/012). The daemon
        says so once through `_warn_feature_inert` instead of staying silent.
        """
        if self._config.learning.enabled:
            self._drop_forgotten_caches()
        if self._correction_table_cache is not None:
            return self._correction_table_cache
        self._correction_table_cache = {}
        if not self._config.learning.enabled:
            self._warn_feature_inert(
                "corrdict",
                "it learns from the encrypted learning corpus, and [learning] enabled "
                "is false, so there are no corrections to mine",
            )
            return self._correction_table_cache
        if not (self._platform.paths.data_dir / "corpus.db").exists():
            return self._correction_table_cache  # do not recreate a destroyed corpus
        try:
            from yazses.corrdict.table import build_table
            from yazses.learning.capture import read_events

            events = read_events(
                self._platform.paths.data_dir,
                self._config.meeting.participants_dir,
                wait=_CORPUS_MINE_WAIT_S,
            )
            if events is None:
                self._correction_table_cache = None  # busy: mine at the next burst
                return {}
            self._correction_table_cache = build_table(
                events[-500:], min_support=self._config.corrdict.min_support
            )
            if self._correction_table_cache:
                log.info(
                    "Correction dictionary: %d substitution(s) mined from the corpus.",
                    len(self._correction_table_cache),
                )
        except Exception as exc:
            _warn_unreadable_corpus(exc)
            log.debug("Correction dictionary mining failed; skipping", exc_info=True)
            self._correction_table_cache = {}
        return self._correction_table_cache

    def _correct_vocabulary(self, text: str, event: dict) -> str:
        """Restore personal-vocabulary words the recogniser mangled (#73).

        Runs after `clean_text` and before command classification, so a mis-heard
        command word ("cubernetties") gets a chance to become the real one before
        the grammar sees it.

        Off unless `[stt] vocab_correction` or hotwords is active (`[hotwords]
        enabled` *and* `opted_in`: older first-run setup seeded `enabled = true` on
        its own, so that line alone is not an opt-in) -- two switches for one
        corrector, because `hotwords` (ADR-v2-069) had no N-best producer and was
        folded into this path. Every substitution is logged and recorded on the
        learning event — silently rewriting what someone said is the thing this must
        never do.
        """
        if not text:
            return text
        hotwords_on = bool(getattr(getattr(self._config, "hotwords", None), "active", False))
        if not (getattr(self._config.stt, "vocab_correction", False) or hotwords_on):
            return text
        try:
            from yazses.postprocess.vocab_correct import correct

            fixed, changes = correct(text, self._vocabulary_terms())
        except Exception:
            log.debug("vocabulary correction failed; leaving text alone", exc_info=True)
            return text
        if changes:
            event["vocab_corrections"] = [(c.heard, c.corrected) for c in changes]
            # INFO: the count. DEBUG: the words, which are dictated text.
            log.info("Vocabulary correction: %d word(s) changed.", len(changes))
            log.debug("Vocabulary correction: %s",
                      ", ".join(f"{c.heard!r}->{c.corrected!r}" for c in changes))
        return fixed

    def _vocabulary_terms(self) -> list:
        """The user's dictionary terms, as a list rather than a prompt string.

        Same sources `_effective_initial_prompt` primes Whisper with, so the two
        paths cannot disagree about what the user's vocabulary is.
        """
        from yazses.stt.vocabulary import APP_NAME
        from yazses.system.vocabulary import load_vocab, vocab_path

        # The coined product name is the one term every install shares, and
        # the one `merge_initial_prompt` always primes — so it belongs here too.
        words = [APP_NAME]
        words += load_vocab(vocab_path(self._platform.paths.config_file.parent))
        raw = os.environ.get("YAZSES_VOCABULARY", "")
        words += [w.strip() for w in raw.split(",") if w.strip()]
        if getattr(self._config.hotwords, "active", False):
            # `[hotwords] terms` extends the dictionary for the corrector only; it never
            # reaches the decoder, so the Whisper decode path is untouched.
            from yazses.postprocess.hotwords import merge_terms

            words = merge_terms(words, self._config.hotwords.terms)
        return words

    def _remember_engine_info(self) -> None:
        """Keep the engine's description from while its model is loaded (see `_engine_info`)."""
        engine = self._engine
        info = describe_active_engine(engine) if engine is not None else None
        self._engine_info = (id(engine), info) if info is not None else None

    def _active_engine_fields(self) -> dict:
        """The engine and checkpoint decoding right now, and the fallback if one happened.

        ``None`` values mean "not known": the model is still loading, or the engine does
        not describe itself. They are never filled in from config, because a status
        that repeats the config is exactly what hid a failed Parakeet load (#644).
        """
        engine = self._engine
        info = describe_active_engine(engine) if engine is not None else None
        if info is not None:
            self._engine_info = (id(engine), info)
        elif engine is not None and self._engine_info is not None \
                and self._engine_info[0] == id(engine):
            info = self._engine_info[1]  # the model is unloaded; it was this engine
        if info is None:
            return {"engine": None, "engine_model": None, "engine_fallback": None}
        fallback = (
            {"from": info["fallback_from"], "reason": info["fallback_reason"]}
            if info["fallback_from"]
            else None
        )
        return {
            "engine": info["engine"],
            "engine_model": info["model"] or None,
            "engine_fallback": fallback,
        }

    def _effective_initial_prompt(self) -> str | None:
        """The STT ``initial_prompt``, biased toward the user (Voiceprint Mind P1).

        When ``[personalize] enabled``, the configured ``[stt] initial_prompt`` is
        extended with the user's vocabulary (``YAZSES_VOCABULARY``), so the
        recognizer favours their jargon/proper nouns. Off → the configured prompt.
        """
        from yazses.personalize.prompt_builder import build_prompt
        from yazses.stt.vocabulary import merge_initial_prompt
        from yazses.system.vocabulary import load_vocab, vocab_path

        base = self._config.stt.initial_prompt or ""
        # The user's explicit dictionary (`yazses vocab add`) + YAZSES_VOCABULARY —
        # always applied so hard-to-recognise names are spelled right (independent
        # of [personalize], which gates only the future corpus-mining bias).
        words = load_vocab(vocab_path(self._platform.paths.config_file.parent))
        raw = os.environ.get("YAZSES_VOCABULARY", "")
        words += [t.strip() for t in raw.split(",") if t.strip()]
        mined = self._personal_bias_terms()
        if words or mined:
            base = build_prompt(
                words, mined, existing_prompt=base,
                max_terms=self._config.personalize.max_prompt_terms,
            ) or base
        # v2.0.0 Context-Primed Dictation (ADR-v2-004): transiently fold salient
        # terms from the active window/selection/clipboard into the prompt so
        # domain words are transcribed right. OFF by default; readers are
        # best-effort (bounded timeout, never raise) and nothing is stored. The
        # whole block is guarded so context priming can never break dictation.
        ctx = self._config.context
        if ctx.enabled:
            try:
                from yazses.commands.context import compose_context_prompt
                from yazses.system.context_read import read_sources
                sources = read_sources(
                    ctx.use_window_title, ctx.use_selection, ctx.use_clipboard
                )
                use_git = bool(getattr(ctx, "use_git", False))
                if use_git:
                    sources.git_terms = self._git_hint_terms(ctx.max_terms)
                extra = compose_context_prompt(
                    sources,
                    max_terms=ctx.max_terms,
                    use_window_title=ctx.use_window_title,
                    use_selection=ctx.use_selection,
                    use_clipboard=ctx.use_clipboard,
                    use_lsp=False,
                    use_git=use_git,
                )
                if extra:
                    base = f"{base}. {extra}" if base else extra
            except Exception:
                pass  # context priming is best-effort; never break dictation
        # Screen-Grounded Dictation (ADR-v2-051): the names visible in the focused window,
        # read at hold start. Taken (and forgotten) here, so one hold's screen never
        # biases another's; never logged, never stored. Guarded like [context] above.
        if self._config.screengrounded.enabled:
            sampler = getattr(self, "_screen_terms", None)
            if sampler is not None:
                try:
                    terms = sampler.take()
                    if terms:
                        extra = ", ".join(terms)
                        base = f"{base}. {extra}" if base else extra
                except Exception:
                    log.debug("screen-grounded priming failed; ignoring", exc_info=True)
        # Prime the coined app name so Whisper spells "YazSes" -- but only for decodes
        # the English phrase is written for. With [stt] language set to another
        # language, the English sentence would condition that decode (see
        # `builtin_prompt_applies`); the user's own prompt and vocabulary are unaffected.
        return merge_initial_prompt(base, language=self._config.stt.language)

    def _git_hint_terms(self, max_terms: int) -> list[str]:
        """The focused repository's name, branch and branch words (`[context] use_git`).

        Read now, for this decode, and dropped: the directory, the repo name and the
        branch are never stored on the daemon and never logged -- a failure is swallowed
        without a message, because an exception's text could carry the path.
        """
        if not self._focused_cwd_built:
            self._focused_cwd_built = True
            platform = getattr(self, "_platform", None)
            factory = getattr(platform, "focused_cwd_factory", None)
            if factory is not None:
                try:
                    provider = factory()
                    cwd = getattr(provider, "cwd", None)
                    self._focused_cwd_source = cwd if callable(cwd) else None
                except Exception:
                    self._focused_cwd_source = None
        source = self._focused_cwd_source
        if source is None:
            return []
        try:
            from yazses.commands.git_hint import git_hint, hint_terms

            return hint_terms(git_hint(source()), max_terms)
        except Exception:
            return []

    def _build_governor(self) -> None:
        """Stand up the Adaptive Latency Governor, or say why it cannot run.

        Failure here must never stop dictation coming up, so every step is guarded:
        an unusable platform, an unreadable load average and a broken pool all end
        with `self._governor is None`, which `_decode_engine` reads as "use the
        engine you already have".
        """
        try:
            from yazses.latency.load import unavailable_reason
            from yazses.latency.pool import EnginePool
        except Exception:
            log.exception("Latency governor unavailable; decoding normally")
            return

        reason = unavailable_reason()
        if reason:
            self._warn_feature_inert("latency", reason)
            return

        stt = self._config.stt
        base_key = (stt.model, int(getattr(stt, "beam_size", 0) or 0))

        def build(model: str, beam_size: int) -> object:
            # Through the same factory as the daemon's own engine, so `[stt] engine`,
            # the language check and the Han-script wrapper all still apply.
            return build_engine(dataclasses.replace(stt, model=model, beam_size=beam_size))

        # `[residency] latency_keep_alive_s` (ADR-029): 0 keeps every governor model for
        # the life of the daemon, as before; a positive value lets the evictor thread
        # release the extra ones after that many idle seconds.
        self._governor = EnginePool(
            build, base_key, self._engine,
            keep_alive_s=self._latency_keep_alive_s(),
        )
        log.info(
            "Adaptive Latency Governor on: %s below %.0f%% load, %s at or above %.0f%%.",
            stt.model, self._config.latency.high_load,
            self._config.latency.light_model, self._config.latency.high_load,
        )

    def _decode_engine(self) -> SttEngine:
        """The engine this burst should decode with. Never blocks, never raises.

        Falls back to `self._engine` for every uncertainty there is — governor off,
        load unreadable, chosen model not resident yet — because the cost of being
        wrong here is a decode that is merely not optimised, and the cost of raising
        is a burst of speech lost.
        """
        assert self._engine is not None
        pool = self._governor
        if pool is None:
            return self._engine
        try:
            from yazses.latency.governor import GovernorConfig, pick_policy
            from yazses.latency.load import cpu_percent

            load = cpu_percent()
            if load is None:
                return self._engine
            cfg = self._config.latency
            policy = pick_policy(
                load,
                GovernorConfig(
                    base_model=self._config.stt.model,
                    light_model=cfg.light_model,
                    # `draft_model` stays empty: speculative decoding is designed in
                    # ADR-v2-073 but not implemented here, so the policy's
                    # `speculative` flag is never True and nothing reads it. Naming
                    # a config key for it would advertise a decode path that does
                    # not exist.
                    draft_model="",
                    high_load=cfg.high_load,
                    low_load=cfg.low_load,
                    # The user's own `[stt] beam_size`, so the base policies return
                    # it unchanged. Without this the governor answered every
                    # normal-load burst with a hardcoded 5: it discarded a
                    # configured width, and -- because `EnginePool` is keyed on
                    # `(model, beam_size)` and `base_key` uses the configured one --
                    # it missed the key the daemon's own engine answers to and
                    # loaded a second copy of that same model in the background.
                    base_beam=int(getattr(self._config.stt, "beam_size", 0) or 0),
                ),
            )
            engine = pool.get(policy.model, policy.beam_size)
        except Exception:
            log.exception("Latency governor failed; decoding with the loaded model")
            return self._engine
        return engine or self._engine  # type: ignore[return-value]

    def _warn_feature_inert(self, feature: str, reason: str | None) -> None:
        """Log once that *feature* is enabled but cannot do anything, and why.

        A no-op when *reason* is None (the feature is working). Best-effort: a
        diagnostic must never interrupt dictation.
        """
        if not reason or feature in self._warned_inert:
            return
        self._warned_inert.add(feature)
        log.warning("[%s] is enabled but inactive: %s.", feature, reason)

    def _voiceguard_refusal(self, audio: np.ndarray) -> str | None:
        """Why Voice Guard refuses this burst, or ``None`` to let it through.

        ``None`` while `[voiceguard]` is off (nothing imported) and while it is on but
        cannot judge (no voiceprint, no embedder, fail-closed with no anti-spoof model, a
        burst the embedder cannot score): the burst is let through and the reason is
        logged at WARNING, once, rather than refusing every burst. Never raises.
        """
        cfg = self._config
        if not cfg.voiceguard.enabled:
            return None
        try:
            from yazses.voiceguard.admission import burst_refusal, inactive_reason

            embedder, voiceprint = self._embedder, self._voiceprint
            reason = inactive_reason(
                cfg, embedder_ready=embedder is not None, enrolled=voiceprint is not None,
                unreadable=voiceprint is None and self._voiceprint_path().exists(),
            )
            if reason is not None or embedder is None or voiceprint is None:
                self._warn_feature_inert("voiceguard", reason)
                return None
            refusal, inert = burst_refusal(
                audio, cfg.audio.sample_rate, embedder, voiceprint, cfg.voiceguard
            )
        except Exception as exc:
            refusal, inert = None, f"the guard failed on a burst ({type(exc).__name__}: {exc})"
        if inert is not None:
            self._warn_feature_inert("voiceguard", inert + "; bursts are let through")
        return refusal

    def _voicehealth_submit(self, audio: np.ndarray, sample_rate: int) -> None:
        """Hand a decoded burst to the Vocal-Strain Guard's worker (ADR-v2-034).

        Called only while ``[voicehealth] enabled``; builds the runtime on first use, so a
        default install never imports it. Non-blocking and never raises: a measurement
        problem must not cost the user their dictation. A runtime that cannot be built is
        reported once and never retried (``_voicehealth`` becomes ``False``).
        """
        if self._voicehealth is None:
            try:
                from yazses.voicehealth.runtime import build_runtime

                self._voicehealth = build_runtime(self._config.voicehealth)
            except Exception as exc:
                self._voicehealth = False
                log.debug("Vocal-Strain Guard could not start", exc_info=True)
                self._warn_feature_inert(
                    "voicehealth", f"it could not start ({type(exc).__name__}: {exc})"
                )
                return
            self._warn_feature_inert("voicehealth", self._voicehealth.inactive_reason)
        if not self._voicehealth:
            return
        try:
            self._voicehealth.submit(audio, sample_rate)
        except Exception:
            log.debug("Vocal-Strain Guard submit failed", exc_info=True)

    def _maybe_cocktail_gate(self, audio: np.ndarray) -> np.ndarray:
        """Drop non-target-speaker frames before STT (Cocktail Filter P1).

        No-op unless ``[cocktail] enabled`` in ``gate`` mode AND an enrolled
        voiceprint + a speaker embedder are available (else returns *audio*
        unchanged). Never raises — a gate error degrades to passing the audio through.
        """
        cfg = self._config.cocktail
        if (
            not cfg.enabled
            or cfg.mode != "gate"
            or self._embedder is None
            or self._voiceprint is None
        ):
            return audio
        from yazses.audio.personal_vad import gate

        sr = self._config.audio.sample_rate
        target = self._voiceprint
        # Bind the embedder locally: the closure runs per frame, and reading the
        # attribute again would race a concurrent shutdown that clears it.
        embedder = self._embedder

        def embed_frame(frame: np.ndarray) -> np.ndarray:
            return embedder.embed(frame, sr).vector

        try:
            return gate(
                audio, target, embed_frame,
                sample_rate=sr, window_ms=cfg.window_ms, threshold=cfg.target_threshold,
            )
        except Exception as exc:
            log.debug("Cocktail gate error: %s", exc)
            return audio

    def _clean_dictation(self, text: str, event: dict, tone: str = "") -> str:
        """Apply optional LLM cleanup to dictation text; record it in *event*.

        Returns *text* unchanged when cleanup is dormant or its guards reject the
        reformatted output. When the result has more lines than *text*, the added
        breaks are joined into spaces, because a typed newline is Return and can
        submit in a terminal or chat box; only a user-written prompt that asks for
        lines may add them. Never raises — :meth:`LlmCleaner.cleanup` swallows
        backend errors internally.
        """
        if self._cleaner is None:
            return text

        custom_prompt = None
        if tone and tone not in ("verbatim", "default"):
            base_prompt = self._config.filters.disfluency.llm_system_prompt
            # Three documented shapes (docs/how-to/app-profiles.md): a house tone name
            # extends the base prompt, and anything else is taken as a complete custom
            # prompt and replaces it. Replacing is safe because `LlmCleaner`'s guards
            # are output-side — `_length_ratio_ok` and `_tokens_preserved` compare input
            # to output and never read the prompt — so a custom prompt cannot widen what
            # the cleanup pass is allowed to do to the user's words.
            instruction = _TONE_INSTRUCTIONS.get(tone)
            custom_prompt = f"{base_prompt} {instruction}" if instruction else tone

        cleaned = self._cleaner.cleanup(text, custom_prompt)
        if len(cleaned.splitlines()) > len(text.strip().splitlines()):
            # Only what the user wrote themselves counts: a complete custom prompt
            # from an app profile, or an edited `llm_system_prompt`.
            if custom_prompt is not None and custom_prompt == tone:
                user_prompt = tone
            else:
                user_prompt = self._config.filters.disfluency.llm_system_prompt
                if user_prompt == DisfluencyConfig().llm_system_prompt:
                    user_prompt = ""
            if not _prompt_wants_lines(user_prompt):
                log.info("LLM cleanup added line breaks; joining them into spaces.")
                cleaned = join_added_lines(text, cleaned)
        if cleaned != text:
            event["llm_cleaned_text"] = cleaned
            event["final_text"] = cleaned
        return cleaned

    def _record_respeak(self) -> str:
        """Record a short window and transcribe it — the respoken Punch-In phrase.

        Bounded by ``[punch_in] record_seconds``. Reuses the daemon's own recorder
        and STT engine; returns the cleaned transcript ("" if nothing usable).
        """
        if self._recorder is None or self._engine is None:
            return ""
        self._silence_readback()
        token = self._start_side_recording()
        if token is None:
            return ""
        try:
            self._prefetch_stt_engine()
            window = max(0.0, self._config.punch_in.record_seconds)
            if window:
                time.sleep(window)
        finally:
            audio = self._stop_side_recording(token)
        if audio is None or audio.size == 0:
            return ""
        text = self._engine.transcribe(audio, self._config.audio.sample_rate)
        return clean_text(text)

    def _handle_punch_in(self, request: Request) -> dict[str, object]:
        """IPC: re-record a phrase and correct the last dictation burst (spec-punch-in)."""
        if not self._config.punch_in.enabled:
            return {"ok": False, "reason": "punch-in is off — turn it on with "
                                  "`yazses features enable punch-in`"}
        with self._lock:
            ready = self._state.ready
        if not ready:
            return {"ok": False, "reason": "daemon still loading; try again in a moment"}
        if not self._ledger.last_text():
            return {"ok": False, "reason": "nothing to correct"}
        respoken = str(request.params.get("respoken", ""))
        if not respoken:
            if not self._side_mic_turn.acquire(blocking=False):
                return {"ok": False, "reason": "the microphone is answering a spoken "
                                               "question; try again in a moment"}
            try:
                respoken = self._record_respeak()
            finally:
                self._side_mic_turn.release()
        if not respoken:
            return {"ok": False, "reason": "no respoken phrase captured"}
        choose = int(request.params.get("choose", 0))
        apply = bool(request.params.get("apply", True))
        return self._apply_punch_in(respoken, choose=choose, apply=apply)

    def _apply_punch_in(
        self, respoken: str, choose: int = 0, apply: bool = True
    ) -> dict[str, object]:
        """Correct the last dictation burst by re-speaking part of it (spec-punch-in).

        Aligns ``respoken`` against the last YazSes-injected burst, deletes that
        burst (backspaces — works in any text field), retypes the corrected text,
        and updates the ledger so a later "scratch that" still works. Returns a
        result dict with ``ok``, ``old``/``new`` text, and the ranked ``candidates``
        so the caller (CLI) can let the user confirm or pick a different span. With
        ``apply=False`` it is a dry run: candidates and the proposed ``new`` text are
        returned but nothing is injected. Never edits when there is no history or
        nothing clears the similarity threshold.
        """
        last = self._ledger.last_text()
        if not last:
            return {"ok": False, "reason": "nothing to correct", "candidates": []}
        corrected, cands = apply_top_candidate(
            last,
            respoken,
            max_candidates=self._config.punch_in.max_candidates,
            min_score=self._config.punch_in.min_score,
            choose=choose,
        )
        redaction = self._config.redaction
        cand_view = [
            {"old": c.old_text, "new": _redact_for_typing(c.new_text, redaction),
             "score": round(c.score, 3)}
            for c in cands
        ]
        if corrected is None:
            return {"ok": False, "reason": "no confident match", "candidates": cand_view}
        # The respoken phrase is dictation, so it is masked before it is shown or typed.
        corrected = _redact_for_typing(corrected, redaction)
        if not apply:
            return {
                "ok": False, "applied": False, "old": last, "new": corrected,
                "candidates": cand_view,
            }
        from yazses.inject.replace import RESCUED, RESTORED, Wording

        if self._fieldaware_refuses({}, self._current_field_role()):
            return {"ok": False, "applied": False,
                    "reason": "the focused field does not take dictation",
                    "old": last, "new": corrected, "candidates": cand_view}

        # The same erase-then-retype as `_try_spoken_edit`, under the same recovery
        # rule (Interruptible Proofreading's, decided 2026-10-23): a correction that
        # cannot be typed after the erase has the erased words typed back, or put on
        # the clipboard with a notice, or — if even that fails — a notice pointing at
        # the application's own undo. A partial erase is never typed over, and the
        # ledger and [timeline] follow the screen, so "scratch that" never reaches past
        # this dictation. The notice matters as much as the IPC reply: a correction
        # triggered from the tray has no CLI to print the reason.
        outcome = self._replace_last_burst(
            last, corrected, self._active_injector(), label="Punch-In",
            wording=Wording(noun="correction", span="your last dictation",
                            retry="Try the correction again."),
        )
        if not outcome.typed:
            fate = {
                RESTORED: "the original text was typed back",
                RESCUED: "the erased text is on the clipboard",
            }.get(outcome.result, "the erased text could not be saved")
            return {"ok": False, "applied": False,
                    "reason": f"could not type the correction; {fate}",
                    "result": outcome.result,
                    "old": last, "new": corrected, "candidates": cand_view}
        self._last_dictation_monotonic = time.monotonic()
        self._last_dictation_tail = corrected[-1:]
        log.info("Punch-In: corrected %d chars.", len(last))
        return {"ok": True, "applied": True, "old": last, "new": corrected, "candidates": cand_view}

    def _build_window_backend(self, cfg):
        """X11 window backend for voice focus, or None (logged) when impossible.

        `[windowctl] enabled` is checked HERE rather than at the call site, and that
        is the whole gate: `_try_window_focus` already returns False on a None
        backend, so a disabled feature leaves "focus the browser" to be dictated as
        text -- the same path Wayland takes, which is already the tested one.

        It had no gate at all. The daemon called `_try_window_focus` unconditionally
        in command mode, so voice focus ran whether or not the feature was enabled:
        `yazses features disable windowctl` was a no-op, and the catalogue's "Off by
        default" was false. It also cost every user an xdotool probe at startup for a
        feature they had not asked for.
        """
        if not getattr(cfg.windowctl, "enabled", False):
            return None
        try:
            import os

            from yazses.windowctl.focus import build_window_backend

            return build_window_backend(os.environ.get("XDG_SESSION_TYPE", ""))
        except Exception:
            log.debug("window focus backend init failed", exc_info=True)
            return None

    def _try_spoken(self, phrase: str, event: dict, *, can_type: bool) -> bool:
        """Spoken capabilities that answer to a phrase (ADR-v2-131). True if handled.

        Six capabilities route through here — spelling, code, maths, snippets,
        regex and timers — because each needed the same door and none of them
        needed its own branch in this function. `spokencmd/router.py` owns which
        one claims an utterance; this method owns what happens to the answer.

        **The safety gate is re-applied here, and that is the point.** The gate
        judges the command *text*, so it has to see the text as it will be typed —
        `tests/test_cmdsafety_sees_the_typed_text.py` measures that invariant and
        names this exact wiring as the way to break it. That test worried about
        `code`, and the capability that actually reaches it is `spelling`:

            spell_parse("romeo mike space dash romeo foxtrot space slash")
                -> "rm -rf /"        -> assess_command: dangerous

        The phonetic alphabet maps *dash*, *slash* and *space*, so it assembles a
        destructive command exactly, character for character. `spoken_symbols` is
        the milder case measured rather than assumed: "rm minus r f slash" yields
        ``rm - r f /``, which `assess_command` scores **safe** because the spaces
        defeat the pattern — it types something inert rather than something
        dangerous.

        Either way this path returns long before the dictation gate at the bottom
        of `_on_hold_end`, so without this call the guard would never see the text
        at all.

        A non-typing capability (a timer) runs even with no editable target: it
        reports through a notification and puts nothing on screen. The router is
        told `can_type` and skips the typing handlers itself, so the decision
        lives in one place rather than being re-derived per capability.
        """
        if not self._spoken_handlers:
            return False
        result = route_spoken(phrase, self._spoken_handlers, can_type=can_type)
        if result is None:
            return False

        event["spoken_slug"] = result.slug

        if result.action is not None:
            self._run_spoken_action(result, event)
            return True

        text = result.text or ""
        if not text:
            return False

        # A snippet is text the user stored to be typed as it is; the rest is built
        # from the words just spoken, so Redaction Ink applies to it.
        if result.slug != "snippets":
            text = _redact_for_typing(text, self._config.redaction)

        # Same order as the dictation path: the gate sees the final text.
        if self._config.cmdsafety.enabled or self._cmdsafety.pending is not None:
            gated = self._cmdsafety_gate(text, event)
            if gated is None:
                if event.get("cmdsafety_action") == "held":
                    self._cmdsafety_dictated = None  # command key: types directly
                event["discard_reason"] = "cmdsafety_held"
                return True
            text = gated

        # Refused like dictation, but never reshaped: a snippet or code is typed as built.
        if self._fieldaware_refuses(event):
            return True

        try:
            self._forget_typed_text()
            self._active_injector().inject(text)
        except Exception:
            log.exception("Spoken capability %s failed to inject", result.slug)
            event["discard_reason"] = "spoken_inject_failed"
            return True
        event["final_text"] = text
        event["injected"] = True
        log.info("Spoken capability %s produced %d chars.", result.slug, len(text))
        return True

    def _inject_paced(self, text: str, injector, event: dict) -> bool:
        """Inject in clause-sized chunks at a screen reader's reading rate (ADR-v2-120).

        A screen reader announces what lands in the buffer. Twenty words arriving as
        one event is one announcement the listener cannot follow and cannot replay;
        the same twenty words arriving as four clauses, spaced at reading speed, are
        four they can. `srpace/schedule.py` owns the chunking and the arithmetic.

        **This blocks the burst until it finishes, deliberately.** Pacing on a
        background thread would let the next hold-to-talk release start injecting
        into the middle of this one, and two interleaved paced streams put the
        clauses of two sentences in an order neither speaker used. Someone who turns
        SRPace on is asking for slow sequential delivery; making it concurrent would
        remove the only property it exists to provide.

        Not combined with streaming injection: that path commits progressively
        already, and pacing a stream would fight it. The `elif` at the call site is
        what keeps them apart.
        """
        from yazses.srpace.schedule import plan_injection_schedule

        schedule = plan_injection_schedule(text, wpm=self._config.srpace.wpm)
        if not schedule:
            return True
        event["srpace_chunks"] = len(schedule)
        elapsed = 0.0
        for chunk in schedule:
            wait = (chunk.delay_ms / 1000.0) - elapsed
            if wait > 0:
                time.sleep(wait)
                elapsed += wait
                # Focus can move between clauses; False leaves the rest untyped.
                if self._fieldaware_refuses(event, self._current_field_role()):
                    return False
            try:
                injector.inject(chunk.text if chunk.delay_ms == 0 else " " + chunk.text)
            except CopiedAfterPartialTyping:
                # Only this clause was copied, and the notice says "your words".
                self._rescue_to_clipboard(text)
                raise
            # Counted after the call returns, so a failure on a later chunk can tell the
            # notice that earlier clauses are already on screen.
            event["srpace_chunks_typed"] = int(event.get("srpace_chunks_typed", 0)) + 1
        return True

    def _untyped_staged(self, chunks: list[str], text: str, event: dict) -> list[str]:
        """What to put back after a paced commit of *chunks* (typed as *text*) stopped.

        The clauses already on screen are dropped, so a recommit does not repeat them.
        """
        typed = int(event.get("srpace_chunks_typed", 0))
        if not chunks or typed <= 0:
            return chunks
        from yazses.srpace.schedule import chunk_clauses
        from yazses.staged.buffer import untyped_chunks

        clauses = chunk_clauses(text)
        done = " ".join(clauses[:typed])
        # Chosen for the notice: a failed proofreading replacement types clauses too,
        # but takes them back and requeues everything.
        event["staged_trimmed"] = True
        # The recommit continues what is on screen, so it gets the separating space.
        self._last_dictation_monotonic = time.monotonic()
        self._last_dictation_tail = done[-1:]
        if event.get("suggestmode"):
            done = done.replace("{++", "", 1)
        rest = untyped_chunks(chunks, done)
        if rest is None:
            # Something between staging and typing reworded the text: keep what
            # was not typed as it would have been.
            rest = [" ".join(clauses[typed:]).removesuffix("++}")]
        return rest

    def _role_to_judge(self, role: str) -> str:
        """The role focused now if it refuses dictation, else *role*.

        Focus can move during a hold, a decode or a model call, so typing is refused
        when either the field it began on or the one it would land in refuses. An
        unknown role now changes nothing.
        """
        from yazses.fieldaware.profile import profile_for_role

        now = self._current_field_role()
        return now if now and profile_for_role(now).refuse else role

    def _fieldaware_shape(
        self, text: str, event: dict, role: str | None = None
    ) -> str | None:
        """Shape dictation for the focused field, or ``None`` to refuse it entirely.

        Field-Aware Dictation (ADR-v2-047). The role comes from AT-SPI and only from
        AT-SPI — `TargetDetector.get_field_role` explains why there is no X11
        fallback. With no role the profile is the default one, which changes nothing,
        so a machine without the accessibility bus behaves exactly as before.

        The refusal case is the reason this is worth wiring at all. `target_ok` cannot
        reach it: a password box **is** editable text, so the no-text-target guard
        looks at one and correctly says "yes, type here". Only the role tells the two
        apart, and dictating a password aloud into a field that then holds it in
        plain text is a failure the user cannot undo by pressing backspace.

        Never raises into the hot path: a broken profile lookup returns the text
        unchanged rather than dropping the burst.
        """
        try:
            from yazses.fieldaware.profile import apply_profile, profile_for_role

            if role is None:
                with self._lock:
                    role = self._state.field_role
            role = self._role_to_judge(role)
            if not role:
                return text
            profile = profile_for_role(role)
            shaped = apply_profile(text, profile)
        except Exception:
            log.exception("Field-aware shaping failed; injecting unchanged")
            return text

        event["field_role"] = role
        if shaped is None:
            event["discard_reason"] = "fieldaware_refused"
            log.info("Field-aware guard refused injection into a field that does not take dictation.")
            self._notify_spoken(
                f"Not typed: the focused {role} field does not take dictation."
            )
            return None
        if shaped != text:
            event["fieldaware_shaped"] = True
        return shaped

    def _current_field_role(self) -> str:
        """The focused widget's role now. A cached read, cheap enough before any typing."""
        detector = self._field_detector()
        if detector is None:
            return ""
        try:
            return detector.get_field_role()
        except Exception:
            return ""

    def _fieldaware_refuses(self, event: dict, role: str | None = None) -> bool:
        """Whether Field-Aware Dictation refuses the field, for the non-dictation paths.

        The same answer dictation gets (and the same log and notice), without the
        shaping. Off, or with an unknown role, nothing is refused.
        """
        if not self._config.fieldaware.enabled:
            return False
        return self._fieldaware_shape("", event, role) is None

    def _fieldaware_guard(
        self, intent: CommandIntent, injector, event: dict, role: str | None = None
    ):
        """The injector to run *intent* with, or ``None`` when the field refuses it.

        A command that types content is refused. A key-only command still runs, but
        cannot fall back to typing its own words into a refused field.
        """
        if not self._config.fieldaware.enabled:
            return injector
        from yazses.fieldaware.profile import profile_for_role

        if role is None:
            with self._lock:
                role = self._state.field_role
        role = self._role_to_judge(role)
        if not role or not profile_for_role(role).refuse:
            return injector
        if types_text(intent, self._macro_table):
            self._fieldaware_refuses(event, role)
            return None
        from yazses.gesture.runtime import no_echo_injector

        return no_echo_injector(injector, intent.raw_text)

    def _run_spoken_action(self, result, event: dict) -> None:
        """Carry out a spoken capability's action. Never raises into the hot path."""
        name, argument = result.action
        try:
            if name == "timer_set":
                if self._timers is None:
                    self._timers = TimerService(self._notify_spoken)
                self._timers.set(int(argument or 0), "Voice timer finished.")
            elif name == "timer_cancel":
                if self._timers is not None:
                    self._timers.cancel()
            elif name == "echo_play":
                self._echo_play(str(argument or ""), event)
            elif name in ("bookmark_add", "bookmark_goto"):
                # Session Bookmarks (ADR-v2-090): reaches a caret position, never a keypress count.
                if self._bookmarks is None:
                    from yazses.bookmarks.service import BookmarkService

                    self._bookmarks = BookmarkService()
                label = str(argument) if argument else None
                if name == "bookmark_goto":
                    self._forget_typed_text()
                self._notify_spoken(self._bookmarks.add(label) if name == "bookmark_add"
                                    else self._bookmarks.goto(label))
            elif name == "pilot":
                # Voice Pilot (ADR-v2-007): read the focused window, then click only a
                # specific, checkable match -- anything less is held for "confirm".
                self._forget_typed_text()  # a pilot click may move the caret
                outcome = self._pilot_service().command(str(argument or ""))
                event["pilot_verdict"] = outcome.verdict
                if outcome.message:
                    self._notify_spoken(outcome.message)
            elif name == "keys":
                # Spoken grid movement (`spreadsheet`). This is the one action that
                # reaches the focused window rather than reporting, so it goes through
                # the active injector exactly as `commands/dispatch.py` does. Its only
                # Ctrl chords (top/bottom of column) are the shortcut modifier, so on a
                # Mac they go out as Cmd -- Ctrl+Up there opens Mission Control.
                from yazses.commands.dispatch import primary_combo

                primary = self._primary_modifier()
                self._forget_typed_text()
                self._active_injector().inject_key_sequence(
                    [primary_combo(str(k), primary) for k in (argument or ())]
                )
            else:
                log.debug("Unknown spoken action %r", name)
                return
        except Exception:
            log.exception("Spoken action %s failed", name)
            return
        event["spoken_action"] = name
        if result.message:
            self._notify_spoken(result.message)

    def _echo_play(self, phrase: str, event: dict) -> None:
        """Replay the retained burst audio for the span the phrase names (ADR-v2-119).

        Plays the user's **own recorded voice**, never TTS. That is the whole design:
        a homophone Whisper got wrong sounds correct when a synthesiser reads the
        wrong word back, and sounds wrong when you hear what you actually said.

        Blocking playback on this thread, matching `earcon/play.py`'s blocking call —
        but unlike an earcon this is a foreground answer to a request, so overlapping
        it with the next burst would be the bug, not the feature.
        """
        replay = self._replay
        if replay is None:
            self._notify_spoken("Nothing captured to play back yet.")
            return
        audio, sample_rate, words = replay
        try:
            from yazses.echo.span import build_span_index, resolve_playback_target

            spans = build_span_index([(w.text, w.start, w.end) for w in words])
            window = resolve_playback_target(phrase, spans)
        except Exception:
            log.exception("Echo could not resolve a playback target")
            return
        if window is None:
            self._notify_spoken("Nothing to play back for that.")
            return
        start_s, end_s = window
        try:
            import sounddevice as sd

            begin = max(0, int(start_s * sample_rate))
            finish = min(len(audio), int(end_s * sample_rate))
            if finish <= begin:
                return
            event["echo_span_s"] = round(end_s - start_s, 3)
            sd.play(audio[begin:finish], samplerate=sample_rate, blocking=True)
        except Exception:
            # No output device, a busy card, a container, an SSH session — all
            # ordinary. Same posture as the earcon layer: never raise into the daemon.
            log.debug("Echo playback failed", exc_info=True)

    def _notify_spoken(self, message: str) -> None:
        """Best-effort desktop notification for a spoken capability.

        Shown, not logged: it can quote a dictated bookmark name or an on-screen label.
        """
        try:
            from yazses.system.notify import notify

            notify("YazSes", message, log_body=False)
        except Exception:
            log.debug("Spoken notification failed", exc_info=True)

    # -- accessibility consumers (#164): Voice Pilot + Screen-Grounded Dictation --------

    def _accessibility_reader(self, feature: str):
        """``(OnScreenReader, reason)`` over this platform's accessibility backend.

        *reason* is ``None`` when the platform offers a backend. Otherwise it is the
        platform's own sentence (no desktop session, no pyatspi) or the generic "this OS
        has none yet", logged once as the feature's inert warning, and the reader is one
        that can never read -- so a consumer always gets a reader and never a branch on
        the OS. Nothing is opened here: the factory runs on the reader's first use.
        """
        from yazses.grounding.onscreen import OnScreenReader
        from yazses.platform.base import NO_ACCESSIBILITY_BACKEND_REASON

        factory = getattr(self._platform, "accessibility_factory", None)
        if factory is None:
            reason = (getattr(self._platform, "accessibility_unavailable_reason", None)
                      or NO_ACCESSIBILITY_BACKEND_REASON)
            self._warn_feature_inert(feature, reason)
            return OnScreenReader(lambda: None), reason
        return OnScreenReader(factory), None

    def _pilot_service(self) -> PilotService:
        """The session's Voice Pilot, built on the first pilot phrase (ADR-v2-007)."""
        if self._pilot is None:
            from yazses.grounding.onscreen import OnScreenReader
            from yazses.pilot.service import PilotService

            cfg = self._config.pilot
            if (cfg.backend or "").strip().lower() == "none":
                reason: str | None = '[pilot] backend is "none"'
                reader = OnScreenReader(lambda: None)
                self._warn_feature_inert("pilot", reason)
            else:
                reader, reason = self._accessibility_reader("pilot")
            self._pilot = PilotService(
                reader,
                threshold=float(cfg.match_threshold),
                confirm_ambiguous=bool(cfg.confirm_ambiguous),
                # The Command Safety Gate's words, so "confirm" means one thing everywhere.
                confirm_words=list(self._config.cmdsafety.confirm_words or ()),
                cancel_words=list(self._config.cmdsafety.cancel_words or ()),
                unavailable_reason=reason,
            )
        return self._pilot

    def _pilot_answer(self, text: str, event: dict) -> bool:
        """Is this command-mode burst the answer to a click the pilot is holding?

        True when it was consumed (confirmed or cancelled). False when it was not an
        answer: the held click has then been dropped, and the burst carries on down the
        command path untouched. Never raises.
        """
        pilot = self._pilot
        if pilot is None:
            return False
        try:
            outcome = pilot.answer(text)
        except Exception:
            log.exception("Voice Pilot answer failed")
            return False
        if outcome.verdict != "none":
            event["pilot_verdict"] = outcome.verdict
        if outcome.message:
            self._notify_spoken(outcome.message)
        return bool(outcome.consumed)

    def _begin_screen_terms(self) -> None:
        """Start this hold's on-screen read for Screen-Grounded Dictation. Never raises.

        The sampler is built on the first hold; when the platform has no accessibility
        backend the reason is logged once and no sampler is ever built, so later holds
        pay one attribute check.
        """
        try:
            if self._screen_terms is None:
                if self._screen_terms_probed:
                    return
                self._screen_terms_probed = True
                from yazses.screengrounded.sampler import ScreenTermSampler

                reader, reason = self._accessibility_reader("screengrounded")
                if reason is not None:
                    return
                self._screen_terms = ScreenTermSampler(
                    reader, max_terms=int(self._config.screengrounded.max_terms))
            self._screen_terms.begin()
        except Exception:
            log.debug("screen-grounded read could not start", exc_info=True)

    def _try_rewrite(self, phrase: str, event: dict) -> bool:
        """Rewrite the current selection with the local model (#99).

        Returns True when the phrase was a rewrite command, so it is consumed
        rather than typed — including when the rewrite is refused. Typing "make
        this shorter" into the document because the model misbehaved would be the
        worst of both outcomes.

        Dormant unless `[commands] rewrite` and a local model are configured, and
        refused on an OS that cannot read the selection (Windows, macOS). The
        selection is never destroyed: every failure path leaves it untouched and
        the original is on the clipboard before the model is called.
        """
        if not getattr(self._config.commands, "rewrite", False):
            return False
        try:
            from yazses.commands.rewrite import parse_rewrite
        except Exception:
            return False
        intent = parse_rewrite(phrase)
        if intent is None:
            return False

        event["intent_type"] = "rewrite"
        event["intent_action"] = intent.action
        # Before the selection is read: a password must reach neither model nor clipboard.
        if self._fieldaware_refuses(event):
            return True

        # Where the selection cannot be read, the last-dictation fallback below would
        # type a rewrite of *that* over whatever the user has selected. Refuse first.
        from yazses.platform.factory import get_selection_unavailable_reason

        unavailable = get_selection_unavailable_reason()
        if unavailable:
            log.warning("Rewrite unavailable: %s.", unavailable)
            event["rewrite_ok"] = False
            self._notify_rewrite("Rewrite unavailable",
                                 f"{unavailable}, so nothing was changed.")
            return True

        cleaner = self._cleaner
        if cleaner is None:
            log.warning("Rewrite needs a local model — set [filters.disfluency] "
                        "llm_model and enable llm-cleanup.")
            self._notify_rewrite("Rewrite unavailable",
                                 "No local model is configured, so the selection was left alone.")
            return True

        injector = self._injector
        if injector is None:
            # Same shape as the cleaner guard above: the injector is built during
            # startup, so None here means a rewrite arrived before the daemon was
            # ready. Saying so beats an AttributeError from inside the rewrite.
            log.warning("Rewrite needs the injector, which is not ready yet.")
            self._notify_rewrite("Rewrite unavailable",
                                 "Text injection is not ready yet, so the selection was left alone.")
            return True

        from yazses.rewrite.engine import rewrite_selection
        from yazses.system.clipboard import read_selection, set_clipboard

        # Suggestion-Mode (ADR-v2-113): with it on, a rewrite lands as CriticMarkup
        # tracked changes instead of silently replacing the selection. This is the
        # one place in the daemon that holds both a *before* and an *after* for the
        # same span, which is what a diff needs — the dictation path has only an
        # after. `read_selection` is wrapped rather than called twice because
        # `rewrite_selection` may fall back to the ledger when the selection is
        # empty, and the text it actually rewrote is the only correct "before".
        _seen: dict[str, str] = {}

        def _read_and_remember() -> str:
            original = read_selection()
            _seen["original"] = original or ""
            return original

        def _inject_rewrite(rewritten: str) -> None:
            # Again: the model may have run for seconds since the check above.
            if self._fieldaware_refuses(event, self._current_field_role()):
                raise RuntimeError("the focused field does not take dictation")
            self._forget_typed_text()
            try:
                if self._config.suggestmode.enabled:
                    from yazses.suggestmode.critic import diff_to_critic

                    injector.inject(diff_to_critic(_seen.get("original", ""), rewritten))
                else:
                    injector.inject(rewritten)
            except CopiedAfterPartialTyping as exc:
                # The injector put the rewrite over the saved original, which the
                # partial typing may already have replaced on screen.
                if not self._rescue_to_clipboard(_seen.get("saved", "")):
                    raise
                raise RuntimeError(
                    "typing failed part-way; your original text is on the clipboard"
                ) from exc

        def _save_original(original: str) -> bool:
            _seen["saved"] = original
            return set_clipboard(original)

        outcome = rewrite_selection(
            intent,
            read_selection=_read_and_remember,
            rewrite=cleaner.rewrite,
            inject=_inject_rewrite,
            save_original=_save_original,
            fallback_text=self._ledger.last_text() or "",
        )
        event["rewrite_ok"] = outcome.ok
        event["rewrite_ms"] = round(outcome.elapsed_ms, 1)
        # A password-field refusal has already said so.
        if not outcome.ok and event.get("discard_reason") != "fieldaware_refused":
            self._notify_rewrite("Selection left unchanged", outcome.message)
        return True

    def _notify_rewrite(self, title: str, body: str) -> None:
        try:
            from yazses.system.notify import notify

            notify(title, body)
        except Exception:
            log.debug("rewrite notification failed", exc_info=True)

    def _try_window_focus(self, phrase: str, event: dict) -> bool:
        """Focus a window the user named out loud ("focus the browser", #39).

        Returns True when the phrase was a focus command, so it is consumed
        rather than typed. A command that matched nothing is still consumed —
        typing "focus the browser" into the document because no window matched
        would be a worse outcome than doing nothing.

        X11 only: Wayland forbids one client focusing another's window, so the
        backend is None there and this returns False, leaving the words to be
        dictated normally. `yazses doctor` explains why.
        """
        try:
            from yazses.windowctl.focus import focus_by_name, parse_focus_command
        except Exception:
            return False
        target = parse_focus_command(phrase)
        if target is None:
            return False
        backend = self._window_backend
        if backend is None:
            return False
        event["intent_type"] = "window_focus"
        # A fixed label: this column is stored unencrypted in the corpus, and the
        # spoken window name is already in the encrypted transcript columns.
        event["intent_action"] = "focus"
        window = focus_by_name(target, backend)
        if window is None:
            event["discard_reason"] = "window_focus_no_match"
            # INFO: metadata only; DEBUG: the words (`yazses report` drops DEBUG).
            log.info("Voice focus: no unambiguous window matches the %d-char name.",
                     len(target))
            log.debug("Voice focus: unmatched name %r.", target)
            try:
                from yazses.bidi import quote_user_text
                from yazses.system.notify import notify

                # The body repeats what was said: on screen, never in the log.
                notify("No window matched",
                       f"Nothing was focused for {quote_user_text(target)}. Say part of "
                       "the window title, or check `yazses doctor`.",
                       log_body=False)
            except Exception:
                log.debug("focus notification failed", exc_info=True)
            return True
        self._forget_typed_text()
        log.info("Voice focus: activated window %s.", window.id)
        log.debug("Voice focus: activated title %r.", window.title)
        return True

    def _try_window_action(self, phrase: str, event: dict) -> bool:
        """Act on a spoken layout/workspace command ("maximize", "workspace 3").

        Returns True when the phrase was consumed, so it is never also typed.

        This is the half of `windowctl` that was designed, tested and never
        connected (#164): `windowctl/commands.py::parse_wm_command` existed from
        ADR-v2-070 and no caller imported it, so `yazses features enable windowctl`
        succeeded and every layout example the feature printed did nothing.

        Consumes the phrase only when the action was actually carried out. A failed
        action returns False and the words are dictated normally -- which is the
        honest outcome, and the opposite of what a silent no-op did: with nothing
        typed and nothing moved, there was no way to tell the feature apart from a
        misrecognition.

        X11 only, for the same reason as focus: `self._window_backend` is None on
        Wayland and when the feature is off, and both cases land here as False.
        """
        try:
            from yazses.windowctl.commands import parse_wm_command
        except Exception:
            return False
        action = parse_wm_command(phrase)
        if action is None:
            return False
        backend = self._window_backend
        if backend is None:
            return False
        event["intent_type"] = "window_action"
        event["intent_action"] = action.kind
        perform = getattr(backend, "perform", None)
        if perform is None:
            # A backend from before `perform` existed. Say so rather than claiming
            # the action happened -- getattr keeps this from being an AttributeError
            # inside a hold-release, where nothing would surface it.
            log.info("windowctl: backend %s cannot perform layout actions.",
                     type(backend).__name__)
            return False
        self._forget_typed_text()
        if not perform(action):
            event["discard_reason"] = "window_action_failed"
            log.info("windowctl: %s could not be carried out.", action)
            return False
        log.info("windowctl: performed %s.", action)
        return True

    def _try_voice_stop(self, text: str, event: dict) -> bool:
        """Pause hands-free input when the WHOLE utterance is the stop phrase. True = consumed.

        The decision is `handsfree/stopword.matches` (equality on the entire transcript, never a
        substring); this only acts on it. It reuses the `handsfree` IPC handler, so a spoken
        stop and `yazses handsfree pause` cannot drift apart, and it can only ever *pause*:
        there is no resume phrase. Consumed whether or not the pause took effect -- a
        deliberate control phrase must never be typed into the user's document -- and the
        notification says honestly which it was. Never raises into dictation.
        """
        phrase = getattr(getattr(self._config, "handsfree_safety", None), "stop_phrase", "")
        if not phrase:
            return False
        try:
            from yazses.handsfree.stopword import matches

            if not matches(text, phrase):
                return False
        except Exception:
            log.debug("Voice stop word check failed; treating as dictation.", exc_info=True)
            return False
        event["intent_type"] = "handsfree_stop"
        event["intent_action"] = "pause"
        # An instruction, not dictation: counted with the command bursts so a stop that types
        # nothing by design neither flatters nor drags the "typed" rate (outcomes.py).
        event["command_mode"] = True
        try:
            reply = self._handle_handsfree(Request("handsfree", {"action": "pause"}))
        except Exception:
            log.exception("Voice stop word: pause raised")
            reply = {"ok": False, "reason": "the pause failed; see the daemon log"}
        ok = bool(reply.get("ok"))
        scoped = reply.get("scope")
        scope = ", ".join(str(s) for s in scoped) if isinstance(scoped, list) else ""
        if ok:
            body = (
                f"Paused by voice: {scope}. Resume with `yazses handsfree resume` or "
                "Settings → Hands-free."
            )
        else:
            body = f"Heard the stop phrase but did not pause: {reply.get('reason', 'unknown reason')}."
        log.info("Voice stop word: %s", "paused (%s)" % scope if ok else "not paused")
        try:
            self._earcon.play("recording_stop")
            from yazses.system.notify import notify

            notify("YazSes — hands-free", body)
        except Exception:  # pragma: no cover - feedback is never load-bearing
            log.debug("Voice stop word feedback failed", exc_info=True)
        return True

    def _handsfree_paused(self) -> bool:
        """Is the global stop on and the user's pause in force (ADR-v2-148)?

        Read by gaze routing and deixis, which are no gate *source*: a source that never
        samples would hold the gate at PAUSED for ever. False while the gate is off. A gate
        that cannot answer counts as paused.
        """
        gate = self._handsfree_safety
        if gate is None:
            return False
        try:
            return bool(gate.status().user_paused)
        except Exception:
            log.warning("Hands-free safety state unavailable; gaze does not act.", exc_info=True)
            return True

    def _try_deixis(self, phrase: str, event: dict) -> bool:
        """Act on a gaze-deixis command ("close this", "focus that").

        Returns True when the phrase was a deixis command (consumed either way,
        so it is never typed literally). Destructive actions on a gaze-routed
        target are confirm-gated via an actionable toast per
        ``[gaze] confirm_destructive`` (ADR-v2-010 ``needs_confirm``).
        """
        targeter = self._gaze_targeter
        if targeter is None:
            return self._deixis_without_gaze_target(phrase, event)
        try:
            from yazses.gaze.deixis import parse_deixis, requires_confirm
        except Exception:
            return False
        intent = parse_deixis(phrase)
        if intent is None:
            return False
        event["intent_type"] = "deixis"
        event["intent_action"] = intent.action
        if self._handsfree_paused():
            # Consumed, so it is not typed; said out loud, so it is not mistaken for a miss.
            event["discard_reason"] = "deixis_paused"
            log.info("Deixis %r refused: hands-free input is paused.", intent.action)
            self._deixis_cannot_act(
                intent,
                "Hands-free input is paused. Run `yazses handsfree resume`, then say it again.",
            )
            return True
        decision = getattr(targeter, "last_decision", None)
        refuse_fallback = bool(getattr(self._config.gaze, "refuse_destructive_fallback", False))
        if decision is None or decision.target is None:
            event["discard_reason"] = "deixis_no_target"
            log.info("Deixis %r: no window target from gaze; ignoring.", intent.action)
            if intent.destructive and refuse_fallback:
                self._deixis_cannot_act(intent, None)
            return True
        if intent.destructive and refuse_fallback:
            # Recovery hierarchy (ADR-v2-148): gaze did not pick this window, the focused one
            # was only the stand-in, and a destructive action never recovers onto a stand-in.
            from yazses.activation.confirm import Consequence
            from yazses.handsfree.recovery import Signal, recover

            verdict = recover(
                Consequence.IRREVERSIBLE,
                Signal("gaze", decision.target, usable=bool(decision.used_gaze)),
                focused=decision.target,
            )
            if not verdict.acts:
                event["discard_reason"] = "deixis_gaze_unavailable"
                self._deixis_cannot_act(intent, verdict.feedback)
                return True
        if requires_confirm(intent, decision, self._config.gaze.confirm_destructive):
            self._confirm_deixis(intent, decision)
            return True
        try:
            self._forget_typed_text()
            done = targeter.window_action(intent.action, decision.target)
        except Exception as exc:
            log.warning("Deixis %r on window %s failed: %s",
                        intent.action, decision.target, exc)
            return True
        if done:
            log.info("Deixis: %s window %s (%s).", intent.action, decision.target,
                     "gaze-routed" if decision.used_gaze else "focused fallback")
        else:
            log.info("Deixis %r unsupported by the desktop backend; ignored.",
                     intent.action)
        return True

    def _deixis_without_gaze_target(self, phrase: str, event: dict) -> bool:
        """A deixis phrase with no targeter: say so when the *session* cannot name a window.

        #418. On Wayland (and on X11 without xdotool) no targeter is ever built, and the
        phrase used to fall through to the other handlers and be discarded as unmatched --
        nothing closed, but nothing said either, so "close this" looked like a
        misrecognition. Where the session plan says a gaze target cannot exist, the phrase is
        consumed, nothing is acted on (the focused window is not a stand-in for a target that
        cannot exist), and the user is told why. Any other reason for a missing targeter (the
        feature off, no calibration yet) keeps the old behaviour: not consumed.
        """
        if not getattr(self._config.gaze, "enabled", False):
            return False
        try:
            from yazses.gaze.deixis import parse_deixis
            from yazses.gaze.target_semantics import DestructiveDeixis, describe_gaze_target

            intent = parse_deixis(phrase)
            if intent is None:
                return False
            plan = describe_gaze_target()
        except Exception:  # noqa: BLE001 - a probe must not break a hold-release
            log.debug("Deixis: session gaze-target plan unavailable", exc_info=True)
            return False
        if plan.destructive_deixis is not DestructiveDeixis.REFUSE:
            return False
        event["intent_type"] = "deixis"
        event["intent_action"] = intent.action
        event["discard_reason"] = "deixis_no_gaze_target"
        log.info("Deixis %r refused: no gaze target on %s (%s).",
                 intent.action, plan.session, plan.reason)
        self._deixis_cannot_act(intent, f"No window can be picked by gaze here: {plan.reason}.")
        return True

    def _deixis_cannot_act(self, intent, feedback: str | None) -> None:
        """Say out loud that a destructive deixis command did nothing, and why.

        The recovery hierarchy's last rung is an explicit "cannot act", not a silent drop.
        """
        from yazses.system.notify import notify

        body = feedback or (
            "Gaze could not tell which window you meant, so nothing was done. "
            "Look at the window and try again."
        )
        notify(f"Did not {intent.action} anything", body)

    def _confirm_deixis(self, intent, decision) -> None:
        """Confirm a destructive gaze-routed action via an actionable toast.

        Coarse webcam gaze can pick the wrong window, so "close this" on a
        gaze-routed target asks first. Without actionable-notification support
        the window is left untouched (the honest degradation), and the plain
        toast says so.
        """
        from yazses.system.notify import NotifyAction, notify

        targeter = self._gaze_targeter
        target = decision.target
        actions = [
            NotifyAction("do", f"{intent.action.capitalize()} it"),
            NotifyAction("cancel", "Keep it"),
        ]

        def on_action(key: str) -> None:
            if key != "do" or targeter is None:
                return
            if self._handsfree_paused():
                # Paused after the toast was shown: the button must not act either.
                log.info("Deixis %r not run: hands-free input is paused.", intent.action)
                return
            try:
                self._forget_typed_text()
                targeter.window_action(intent.action, target)
                log.info("Deixis confirmed: %s window %s.", intent.action, target)
            except Exception as exc:
                log.warning("Confirmed deixis %r failed: %s", intent.action, exc)

        notify(
            f"{intent.action.capitalize()} the window you looked at?",
            "Gaze picked the target — confirm with the button. Without buttons "
            "the window stays untouched (set [gaze] confirm_destructive=false "
            "to skip confirmation).",
            actions=actions,
            on_action=on_action,
        )

    def _try_spoken_edit(self, phrase: str, event: dict) -> bool:
        """Apply an open-ended voice edit to the last dictation (ADR-v2-003).

        Returns True if the phrase was an edit command (so the caller returns
        without typing it literally). Reuses the Punch-In delete-and-retype
        mechanism + ledger. Non-destructive ops (replace, recase) apply
        immediately; destructive ops (delete) apply only when
        ``[commands] spoken_edit_destructive`` is on (and then remain undoable via
        "scratch that", since the ledger is updated) — otherwise they are
        recognised but skipped, never typed literally. An edit that cannot be typed
        after the erase is still handled (True): the erased words are recovered by
        `_replace_last_burst` and the burst is filed as ``spoken_edit_not_typed``.
        Guarded so it can never break dictation.
        """
        try:
            from yazses.commands.edit_ops import DESTRUCTIVE, apply_edit, parse_edit
            parsed = parse_edit(phrase)
            if parsed is None:
                return False
            op = parsed[0]
            if op in DESTRUCTIVE and not self._config.commands.spoken_edit_destructive:
                event["intent_type"] = "spoken_edit_skipped"
                log.info("Spoken Edit: destructive op '%s' skipped; enable "
                         "[commands] spoken_edit_destructive to allow it "
                         "(undo with 'scratch that').", op)
                return True
            last = self._ledger.last_text()
            if not last:
                return False
            result = apply_edit(last, phrase)
            if not result.changed:
                return False
            if self._fieldaware_refuses(event):
                return True
            from yazses.inject.replace import Wording

            # Erase, then type the edited burst. If the typing fails after the erase,
            # the erased words are typed back; failing that they go on the clipboard
            # with a notice; failing that the notice points at the app's own undo. An
            # erase that stopped part-way is never typed over. This used to be "no
            # blind restore": a failed `inject` may have typed part of the edit, and
            # re-typing the original after it leaves a fragment. That trade-off was
            # decided the other way (2026-10-23, as for Interruptible Proofreading): a
            # visible, editable fragment is better than the user's words gone. The
            # ledger and [timeline] follow the screen in every outcome, so a later
            # "scratch that" never deletes text before this dictation.
            # The edit's new words were dictated, so they are masked like any burst.
            edited = _redact_for_typing(result.text, self._config.redaction)
            outcome = self._replace_last_burst(
                last, edited, self._active_injector(), label="Spoken Edit",
                wording=Wording(noun="edit", span="your last dictation",
                                retry="Say the edit again."),
            )
            event["intent_type"] = "spoken_edit"
            event["spoken_edit_op"] = op
            if not outcome.typed:
                # Handled — it was an edit command — so the caller must not file it
                # as "no command matched". Nothing new was typed.
                event["spoken_edit_result"] = outcome.result
                event["discard_reason"] = "spoken_edit_not_typed"
                return True
            self._last_dictation_monotonic = time.monotonic()
            self._last_dictation_tail = edited[-1:]
            log.info("Spoken Edit: %s applied (%d -> %d chars).",
                     op, len(last), len(edited))
            return True
        except Exception:
            log.debug("Spoken Edit failed; ignoring", exc_info=True)
            return False

    def _scratch_pad(self):
        """The ambient-scratch note store (ADR-v2-005), rooted in the data dir."""
        from yazses.recall.scratch import ScratchPad
        return ScratchPad(self._platform.paths.data_dir / "scratch.jsonl")

    def _try_scratch(self, phrase: str, event: dict) -> bool:
        """Capture a spoken note-to-self to the scratch pad (ADR-v2-005).

        Returns True if the phrase was a note-to-self (so it is not typed). An empty
        note (bare trigger) is recognised but not stored. Guarded — never breaks.
        """
        try:
            from yazses.recall.scratch import parse_scratch
            note = parse_scratch(phrase)
            if note is None:
                return False
            if note:
                self._scratch_pad().add(note, time.time())
                event["intent_type"] = "scratch_note"
                log.info("Ambient Scratch: captured a %d-char note.", len(note))
            return True
        except Exception:
            log.debug("Ambient Scratch failed; ignoring", exc_info=True)
            return False

    def _handle_recall(self, request: Request) -> dict[str, object]:
        """IPC: query past dictations from the corpus (Spoken Recall, ADR-v2-005)."""
        if not self._config.recall.enabled:
            return {"ok": False, "reason": "recall disabled — turn it on with `yazses features enable recall`"}
        if not self._config.learning.enabled:
            return {"ok": False, "reason": "learning corpus disabled — turn it on with `yazses features enable learning`"}
        query = str(request.params.get("query", "")).strip()
        try:
            from yazses.learning.capture import read_events
            from yazses.recall.query import rank_events
            events = read_events(
                self._platform.paths.data_dir, self._config.meeting.participants_dir
            )
            if events is None:
                return {"ok": False, "reason": "the corpus is busy, try again"}
            records = [(e.final_text, e.ts) for e in events if e.final_text]
            hits = rank_events(records, query, limit=self._config.recall.max_hits)
            return {
                "ok": True, "query": query,
                "hits": [{"text": h.text, "ts": h.ts, "score": h.score} for h in hits],
            }
        except Exception as exc:
            return {"ok": False, "reason": f"recall failed: {exc}"}

    def _handle_scratch(self, request: Request) -> dict[str, object]:
        """IPC: list or clear ambient-scratch notes (ADR-v2-005)."""
        action = str(request.params.get("action", "list"))
        try:
            pad = self._scratch_pad()
            if action == "clear":
                return {"ok": True, "cleared": pad.clear()}
            notes = pad.list()
            return {"ok": True, "notes": [{"text": n.text, "ts": n.ts} for n in notes]}
        except Exception as exc:
            return {"ok": False, "reason": f"scratch failed: {exc}"}

    # ---- Meeting Mode (ADR-v2-127) ----------------------------------------

    def _handle_meeting_start(self, request: Request) -> dict[str, object]:
        """IPC: begin a hands-free meeting recording. Streams a live transcript.

        Optional `speakers`: how many people are in the room, for this meeting only.
        The only way to supply it used to be hand-editing `[meeting] max_speakers` and
        restarting the daemon, and nobody edits a config file between two meetings with
        different numbers of people in the room, so in practice the path was unreachable.

        It is no longer the setting that decides whether the transcript is readable --
        that was true against the old `cluster_threshold = 0.5` (84.09% DER at auto
        against 28.55% supplied), and ADR-v2-133 closed most of that gap with the
        default alone: auto at `1.2` scores 26.71% on the full AMI test split, and `1.2`
        with a supplied count scores 29.42% on the same split (the threshold is inert under
        a pinned count). So supplying it does not lower DER there. It stays because the
        clustering's estimate is still wrong in both directions -- exact on 2 of 16 AMI
        meetings -- and a user who *knows* the number deletes that error term. On this
        backend it is an exact count rather than a cap, so a user who is guessing should
        leave it alone.
        """
        cfg = self._config.meeting
        if not cfg.enabled:
            return {"ok": False, "reason": "meeting mode is off; run `yazses features enable meeting`"}
        try:
            speakers = int((request.params or {}).get("speakers", 0) or 0)
        except (TypeError, ValueError):
            return {"ok": False, "reason": "speakers must be a whole number"}
        if speakers < 0:
            return {"ok": False, "reason": "speakers cannot be negative"}
        if speakers:
            # Per-meeting override, never written to disk: the next meeting has a
            # different number of people in it.
            cfg = dataclasses.replace(cfg, max_speakers=speakers)
        with self._lock:
            if not self._state.ready or self._engine is None:
                return {"ok": False, "reason": "daemon still loading; try again in a moment"}
            if self._meeting_controller is not None:
                return {"ok": False, "reason": "a meeting is already running; `yazses meeting stop` first"}
            if self._state.state not in (TrayState.IDLE, TrayState.PAUSED):
                return {"ok": False, "reason": f"busy ({self._state.state.value})"}
            controller = None
            meeting_lock = None
            meeting_dir = None
            try:
                from yazses.meeting import store
                from yazses.meeting.controller import MeetingController
                from yazses.meeting.lock import MeetingLock
                from yazses.meeting.vad import build_is_silent
                from yazses.recimport.factory import build_diarizer

                meeting_id, meeting_dir = store.reserve_meeting(cfg)
                meeting_lock = MeetingLock(meeting_dir)
                meeting_lock.acquire()
                sr = self._config.audio.sample_rate
                acc = self._config.accessibility
                controller = MeetingController(
                    cfg, meeting_dir, meeting_id,
                    engine=self._engine,
                    is_silent=build_is_silent(cfg, acc),
                    embedder=self._embedder,
                    voiceprint=self._voiceprint,
                    participants=self._load_meeting_participants(),
                    diarizer=build_diarizer(cfg),
                    sample_rate=sr,
                    started_at=time.monotonic(),
                    clock=time.monotonic,
                    max_seconds=cfg.max_minutes * 60,
                    # Bound to this meeting: a late auto-stop must not end another.
                    on_auto_stop=functools.partial(self._auto_stop_meeting, meeting_id),
                )
                recorder = AudioRecorder(
                    sample_rate=sr,
                    max_seconds=0,  # controller owns the cap (finalizes, no silent drop)
                    on_chunk=controller.feed,
                    accumulate=False,
                    device=self._config.audio.device or None,
                )
                controller.start()
                recorder.start()
            except Exception as exc:
                log.exception("Meeting start failed")
                # The controller opens audio.wav when it is built and starts its
                # live-transcript worker before the mic is opened, so a recorder that
                # cannot start (no device, PortAudio refusing the stream) would leave
                # both behind for the life of the daemon -- one more pair per retry.
                released = True
                if controller is not None:
                    try:
                        controller.stop_capture()
                    except Exception:  # noqa: BLE001 - cleanup must not mask the cause
                        released = False  # the recording may not be flushed yet
                        log.debug("Releasing the failed meeting failed", exc_info=True)
                if meeting_lock is not None:
                    meeting_lock.release()
                # Otherwise `meeting list` shows the empty folder as unfinished.
                if released and meeting_dir is not None:
                    store.discard_empty_meeting(meeting_dir)
                # The tray's Start meeting entry shows this reason itself, but the
                # CLI caller and an auto-stop have no such surface — and a meeting
                # that failed to start is exactly the failure someone walks away from.
                from yazses.system.diagnosis import MEETING

                self._report_failure(exc, MEETING)
                return {"ok": False, "reason": f"could not start meeting: {exc}"}
            self._meeting_controller = controller
            self._meeting_recorder = recorder
            self._meeting_lock = meeting_lock
            self._state.state = TrayState.MEETING
        log.info("Meeting started: %s", meeting_id)
        threading.Thread(
            target=self._watch_meeting, args=(controller,),
            name="meeting-watchdog", daemon=True,
        ).start()
        resp: dict[str, object] = {
            "ok": True, "meeting_id": meeting_id, "dir": str(meeting_dir),
            "live_transcript": cfg.live_transcript,
        }
        if cfg.diarize:
            from yazses.recimport.factory import diarization_status

            diar = diarization_status(cfg)
            # Same advice `yazses meeting status` prints, from one implementation.
            # This used to name both remedies unconditionally, which asks the user to
            # do a step they cannot act on yet — and the CLI's copy named only the
            # wrong one. Two surfaces phrasing one fault differently is the shape.
            from yazses.recimport.factory import diarization_advice

            if advice := diarization_advice(diar):
                resp["warning"] = advice
            # A separate key, not a second `warning`: the tray renders `warning` as a
            # fault, and this is not one -- diarization will run, it will just
            # over-split without a speaker count: the clustering is exact on 2 of 16
            # AMI meetings and +2.06 speakers out on average, and the user is about to
            # record for an hour. (The 84%-against-29% gap this comment used to quote
            # was measured at the pre-ADR-v2-133 `cluster_threshold = 0.5`, and the
            # current default is not that.)
            from yazses.recimport.factory import speaker_count_advice

            if hint := speaker_count_advice(
                cfg, "Set `[meeting] max_speakers` to the number of people in the room."
            ):
                resp["hint"] = hint
        return resp

    def _handle_meeting_status(self, _request: Request) -> dict[str, object]:
        """IPC: report the running meeting, or list recent stored meetings."""
        with self._lock:
            controller = self._meeting_controller
            finalizing = self._meeting_finalizing
        # `enabled` is the fact that decides what every other key in this payload
        # means. It is already published on the general `status` payload, because the
        # tray needed it for exactly this reason -- the feature is off by default and
        # no state value can express that -- and it was missing here, on the handler
        # whose whole job is to report Meeting Mode.
        enabled = self._config.meeting.enabled
        if controller is not None:
            return {"ok": True, "enabled": enabled, "active": True,
                    "finalizing": finalizing, **controller.status()}
        try:
            from yazses.meeting import store

            recent = store.list_meetings(self._config.meeting)[:10]
        except Exception:
            recent = []
        from yazses.recimport.factory import diarization_status

        diar = diarization_status(self._config.meeting)
        return {"ok": True, "enabled": enabled, "active": False, "finalizing": finalizing,
                "recent": recent, "diarization": diar}

    def _handle_meeting_stop(
        self, _request: Request | None, only_id: str | None = None
    ) -> dict[str, object]:
        """IPC: stop capture and kick off the batch diarization post-pass.

        The request is unused, so ``_auto_stop_meeting`` reuses this path with None
        when ``max_minutes`` fires — the stop is identical, it just has no caller.
        It passes ``only_id``: the meeting that hit the cap may already have been stopped,
        and whatever runs by now is left alone.
        """
        with self._lock:
            controller = self._meeting_controller
            recorder = self._meeting_recorder
            if controller is None:
                return {"ok": False, "reason": "no meeting is running"}
            if only_id is not None and controller.meeting_id != only_id:
                return {"ok": False, "reason": f"meeting {only_id} is no longer running"}
            meeting_lock = self._meeting_lock
            self._meeting_controller = None
            self._meeting_recorder = None
            self._meeting_lock = None
            self._meetings_in_post_pass += 1
            self._meeting_finalizing = True
            # A dictation may be recording alongside the meeting. Its latch watchers read
            # any other state as "ended elsewhere" and would leave its microphone open.
            if self._state.state != TrayState.RECORDING:
                self._state.state = TrayState.TRANSCRIBING

        try:
            if recorder is not None:
                recorder.stop()
            wav_path = controller.stop_capture()
            from yazses.meeting.session import read_wav_mono_f32

            audio = read_wav_mono_f32(wav_path)
        except Exception as exc:
            log.exception("Meeting stop/capture failed")
            if meeting_lock is not None:
                meeting_lock.release()
            # The reply below reaches nobody when `max_minutes` stopped the meeting.
            self._notify_meeting_failure(controller.meeting_id, controller.dir)
            self._end_meeting_post_pass()
            return {"ok": False, "reason": f"could not stop meeting: {exc}"}

        def _finalize() -> None:
            # The recording is deleted only *after* the post-pass that consumes it
            # has succeeded. It used to be unlinked immediately after being read
            # into `audio`, which made every failure below unrecoverable: the file
            # was gone, and the only remaining copy was in a `daemon=True` thread
            # that a daemon stop or a shutdown kills without running `finally`.
            # A whole meeting could be lost on the default path, since
            # `retain_audio` is False by default — and `stop` had already told the
            # user `ok: True`. Deleting last turns that into a retry.
            try:
                info = controller.finalize(audio)
                log.info("Meeting finalized: %s (%d speakers)",
                         info["id"], info["num_speakers"])
                # `audio_kept` is the controller's decision, not `retain_audio` read a
                # second time here. A post-pass can *succeed* and still return a
                # transcript that is not a record of the meeting -- a decode that
                # collapsed into a repetition loop returns cleanly, and deleting the
                # recording on the strength of "no exception" is what made one real
                # 41-minute meeting unrecoverable. The recording is the only input that
                # can produce a better transcript on a retry, so a pass the quality
                # check will not vouch for keeps it regardless of the config.
                if not info.get("audio_kept"):
                    try:
                        wav_path.unlink()
                    except OSError:
                        pass  # best effort: an undeletable recording must not fail the result
                else:
                    log.info("Recording KEPT at %s (retry: `yazses meeting recover %s`)",
                             wav_path, info["id"])
                self._announce_meeting_result(info)
            except Exception:
                log.exception(
                    "Meeting finalize failed — the recording has been KEPT at %s "
                    "so it can be retried; it is not deleted until finalize succeeds",
                    wav_path,
                )
                # The stop call returned `ok: True` minutes ago and the user has walked
                # away; without this the only report of a lost meeting is a log line.
                self._notify_meeting_failure(controller.meeting_id, controller.dir)
            finally:
                # Before the flag: once `finalizing` reads false, `recover` must work.
                if meeting_lock is not None:
                    meeting_lock.release()
                self._end_meeting_post_pass()

        threading.Thread(target=_finalize, name="meeting-finalize", daemon=True).start()
        return {"ok": True, "meeting_id": controller.meeting_id,
                "dir": str(controller.dir), "finalizing": True}

    def _end_meeting_post_pass(self) -> None:
        """One meeting's post-pass is over; a later meeting's may still be running."""
        with self._lock:
            self._meetings_in_post_pass -= 1
            if self._meetings_in_post_pass > 0:
                return
            self._meeting_finalizing = False
            if self._state.state == TrayState.TRANSCRIBING:
                self._state.state = TrayState.IDLE

    def _announce_meeting_result(self, info: dict) -> None:
        """Tell the user how the meeting came out, and where. Never raises.

        Meeting Mode is the one capability with no key held and no terminal watched: the
        post-pass finishes minutes to hours after ``meeting stop`` returned, long after
        the user closed the laptop lid on a call. Everything the daemon learned about the
        result — that the decode collapsed, that the recording was kept, which of the two
        transcripts to read — reaches them here or nowhere.

        The full readout is already on disk as ``summary.md``; a toast has room for the
        verdict and the folder, so it carries those and points at the rest.
        """
        try:
            from yazses.system.notify import notify

            mid = info.get("id", "")
            warning = str(info.get("quality_warning") or "")
            audio_warning = str(info.get("audio_warning") or "")
            if warning:
                title = "YazSes — meeting transcript is NOT reliable"
                body = f"{warning}\n{info.get('dir', '')}"
            elif audio_warning:
                title = "YazSes — meeting recording is incomplete"
                body = f"{audio_warning}\n{info.get('dir', '')}"
            elif info.get("diarization_failed"):
                title = "YazSes — meeting saved without speaker labels"
                body = (f"Speaker labelling failed. The recording was kept: "
                        f"`yazses meeting recover {mid}` retries.\n{info.get('dir', '')}")
            else:
                speakers = info.get("num_speakers") or 0
                title = f"YazSes — meeting {mid} ready"
                body = (
                    f"{'Speaker-labelled t' if info.get('diarized') else 'T'}ranscript"
                    f"{f' ({speakers} speakers)' if speakers else ''}"
                    f"{' + notes' if info.get('has_notes') else ''} in\n{info.get('dir', '')}"
                )
            notify(title, body)
        except Exception:  # pragma: no cover - a toast never costs a finished meeting
            log.debug("Could not announce the meeting result", exc_info=True)

    def _notify_meeting_failure(self, meeting_id: str, meeting_dir) -> None:
        """Tell the user the post-pass died and what survived it. Never raises."""
        try:
            from yazses.meeting import store
            from yazses.system.notify import notify

            live = len(store.read_live_lines(meeting_dir))
            survives = (
                f"The live transcript ({live} lines) and the recording were kept."
                if live else "The recording was kept."
            )
            notify(
                "YazSes — meeting post-pass failed",
                f"{survives}\nRetry: yazses meeting recover {meeting_id}\n{meeting_dir}",
            )
        except Exception:  # pragma: no cover - defensive
            log.debug("Could not announce the meeting failure", exc_info=True)

    def _watch_meeting(self, controller, interval: float | None = None) -> None:
        """Watchdog for a running meeting: the cap and the stall notice, without a chunk.

        Everything the controller does is driven by the mic callback, and a lost input
        device is precisely the case where the callback never runs again. This is the
        only thing that still looks. It ends when this controller is no longer the
        running meeting.
        """
        from yazses.meeting.stall import WATCH_INTERVAL_S, StallNotice

        notice = StallNotice()
        while self._meeting_controller is controller:
            self._meeting_watch_tick(controller, notice)
            time.sleep(WATCH_INTERVAL_S if interval is None else interval)

    def _meeting_watch_tick(self, controller, notice) -> None:
        """One watchdog pass: re-check the cap, then notify once per stall. Never raises."""
        try:
            controller.tick()
            if notice.observe(controller.stalled_s()):
                self._notify_meeting_stall(getattr(controller, "has_time_limit", True))
        except Exception:  # pragma: no cover - a watchdog never costs a running meeting
            log.debug("Meeting watchdog pass failed", exc_info=True)

    def _notify_meeting_stall(self, has_time_limit: bool = True) -> None:
        """Tell the user the running meeting has stopped hearing audio. Never raises."""
        try:
            from yazses.meeting.stall import STALL_TITLE, stall_body
            from yazses.system.notify import notify

            notify(STALL_TITLE, stall_body(has_time_limit))
        except Exception:  # pragma: no cover - a toast never costs a running meeting
            log.debug("Could not announce the meeting stall", exc_info=True)

    def _auto_stop_meeting(self, meeting_id: str) -> None:
        """Auto-stop hook fired from the controller when ``max_minutes`` is reached.

        Runs the normal stop path on a worker thread — the controller invokes this
        from the mic-callback thread, and stopping the mic stream from inside its own
        callback would deadlock PortAudio, so the actual stop is deferred here.
        """
        threading.Thread(
            target=lambda: self._handle_meeting_stop(None, only_id=meeting_id),
            name="meeting-autostop", daemon=True,
        ).start()

    def _handle_readback_speak(self, request: Request) -> dict[str, object]:
        """IPC: speak arbitrary text via the TTS backend (`yazses say "..."`)."""
        text = str(request.params.get("text", "")).strip()
        if not text:
            return {"ok": False, "reason": "empty text"}
        if self._tts is None:
            return {"ok": False, "reason": "TTS disabled — turn it on with `yazses features enable read-back` "
                                  "(it writes [tts] enabled and [accessibility] read_back)"}
        if self._speak_readback(text) is False:
            return {"ok": False, "reason": "the microphone is in use (a dictation, "
                                           "enrolment or spoken question); try again "
                                           "when it is done"}
        return {"ok": True, "backend": self._tts.name}

    def _maybe_read_back(self, text: str) -> None:
        """Speak the final dictation transcript back when read-back is enabled.

        Gated by ``[tts] enabled`` (``self._tts`` is None when dormant) and
        ``[accessibility] read_back != "off"``. Very long bursts are truncated to
        ``[tts] max_readback_chars`` (with an ellipsis). Commands are never read
        back — only this dictation path calls it.
        """
        if self._tts is None or self._config.accessibility.read_back == "off":
            return
        rb = text
        cap = self._config.tts.max_readback_chars
        if cap and len(rb) > cap:
            rb = rb[:cap].rstrip() + "…"
        if rb:
            proofback = getattr(self, "_proofback", None)
            if proofback is None:
                self._speak_readback(rb)
            else:
                # Interruptible Proofreading (ADR-v2-108): this read-back is of a burst
                # YazSes just typed, so a barge-in during it can address that text.
                session = proofback.start_readback(
                    injected=text, spoken=rb, stamp=self._last_dictation_monotonic
                )
                self._speak_readback(rb, proofback_session=session)

    def _speech_blocked(self) -> bool:
        """Whether speaking now would be recorded as the user's own voice.

        A hold or latched dictation, an enrolment, a Punch-In re-speak or a spoken
        question. The state must also not be overwritten by READBACK then: the
        watchers that end a latched recording read it. Caller holds ``self._lock``.
        """
        turn = getattr(self, "_side_mic_turn", None)
        return (
            self._state.state in (TrayState.RECORDING, TrayState.ENROLLING)
            or getattr(self, "_side_take", None) is not None
            or (turn is not None and turn.locked())
        )

    def _silence_readback(self) -> None:
        """Stop a read-back, playing or still queued, before the microphone opens."""
        tts = getattr(self, "_tts", None)
        if tts is None:
            return
        with self._lock:
            self._readback_seq += 1
            speaking = self._state.state == TrayState.READBACK
            if speaking or self._readback_live:
                try:
                    tts.cancel()
                except Exception:  # noqa: BLE001 - silencing must never break the caller
                    log.debug("Read-back cancel failed", exc_info=True)
            if speaking:
                self._state.state = self._resting_state()

    def _speak_readback(
        self, text: str, proofback_session: ReadbackSession | None = None
    ) -> bool:
        """Enter READBACK and speak *text* on a background thread.

        Runs off the hotkey loop so playback never blocks recording. The recorder
        is push-to-talk, so TTS audio is never auto-captured (echo-loop interlock);
        a hold during playback is treated as barge-in in ``_on_hold_start``.

        With ``[proofback]`` on, *proofback_session* is the read-back of a dictated
        burst; its timeline is fed by the backend's optional playback listener. Any
        other utterance (``yazses say``) passes ``None`` and can never be edited.

        A new utterance replaces the one playing: two at once would cut each other off
        sentence by sentence on the one output stream. Returns False, saying nothing,
        while the microphone is in use (:meth:`_speech_blocked`).
        """
        if self._tts is None:
            return False
        tts = self._tts
        proofback = getattr(self, "_proofback", None)
        with self._lock:
            if self._speech_blocked():
                log.info("Read-back skipped: the microphone is in use.")
                return False
            self._readback_seq += 1
            seq = self._readback_seq
            if self._state.state == TrayState.READBACK or self._readback_live:
                try:
                    tts.cancel()
                except Exception:  # noqa: BLE001 - a cancel must never break read-back
                    log.debug("Read-back cancel failed", exc_info=True)

        def _run() -> None:
            # One critical section decides whether this utterance still stands and
            # claims the backend's barge-in flag. A cancel issued before it makes
            # the numbers disagree; a cancel issued after it sets a flag `speak`
            # will no longer clear. There is no window between the two.
            with self._lock:
                if seq != self._readback_seq:
                    return
                if self._speech_blocked():
                    if self._state.state == TrayState.READBACK:
                        self._state.state = self._resting_state()
                    return
                begin = getattr(tts, "begin", None)
                if begin is not None:
                    try:
                        begin()
                    except Exception:  # noqa: BLE001 - a claim must never break read-back
                        log.debug("Read-back claim failed", exc_info=True)
                if proofback is not None:
                    # Inside the same section as READBACK, so a barge-in that sees
                    # READBACK also sees this utterance as the one playing.
                    set_listener = getattr(tts, "set_playback_listener", None)
                    if set_listener is not None:
                        try:
                            set_listener(
                                proofback_session.on_chunk
                                if proofback_session is not None else None
                            )
                        except Exception:  # noqa: BLE001 - never break read-back
                            log.debug("Read-back listener failed", exc_info=True)
                    proofback.playback_started(proofback_session)
                self._state.state = TrayState.READBACK
                self._readback_live += 1
            try:
                tts.speak(text)
            except Exception as exc:
                log.debug("Read-back error: %s", exc)
            finally:
                if proofback is not None:
                    proofback.playback_finished(proofback_session)
                with self._lock:
                    self._readback_live -= 1
                    # Not when a newer utterance has taken over READBACK.
                    if seq == self._readback_seq and self._state.state == TrayState.READBACK:
                        self._state.state = self._resting_state()

        threading.Thread(target=_run, daemon=True, name="readback").start()
        return True

    def _proofback_barge_in(self, proofback: ProofbackController, reading: bool) -> None:
        """A hold started: arm a proofreading target if it interrupted a read-back.

        *reading* is whether the tray was in READBACK when the key went down. Only
        then is the hold a barge-in (ADR-021: a specific signal, never a guess);
        every other hold disarms, so no target outlives the hold that made it.
        """
        try:
            if not reading:
                proofback.disarm()
                return
            result = proofback.barge_in()
        except Exception:  # noqa: BLE001 - proofreading must never block recording
            log.debug("Proofback barge-in failed", exc_info=True)
            return
        if result.target is not None:
            log.info("Proofback: read-back interrupted at word %d; the next burst "
                     "replaces the text from that word on.", result.word_index)
        elif result.word_index >= 0:
            # The fallback: the word is known but its place in the typed text is not
            # (a truncated read-back), so nothing is erased.
            log.info("Proofback: read-back interrupted at word %d, which cannot be "
                     "located in the typed text; dictation will not replace it.",
                     result.word_index)
        else:
            log.debug("Proofback: hold during read-back armed nothing (%s).", result.reason)
        log.debug("Proofback: interrupted word %r (%s).", result.word, result.reason)

    def _proofback_prepare(
        self,
        target: ProofTarget,
        text: str,
        injector: InjectorBackend,
        event: dict,
        *,
        streaming: bool,
    ) -> tuple[str, bool] | None:
        """Replace the interrupted span of the last burst with *text*, if allowed.

        Returns ``(text_to_type, False)`` when :func:`plan_replacement` refuses: nothing
        was erased, and the caller types the burst as ordinary dictation. Otherwise the
        replacement is applied here (:meth:`_proofback_apply`) and the result is
        ``(correction, True)`` when the correction landed — already typed, for the caller
        to record — or ``None`` when it did not.
        """
        from yazses.proofback.bargein import plan_replacement

        with self._lock:
            target_ok = self._state.target_ok
        plan = plan_replacement(
            target,
            text,
            current_stamp=self._last_dictation_monotonic,
            streaming=streaming,
            target_ok=target_ok,
        )
        event["proofback_word_index"] = target.word_index
        event["proofback_result"] = plan.reason
        if not plan.apply:
            log.info("Proofback: interrupted word %d not replaced (%s); typing the "
                     "burst as ordinary dictation.", target.word_index, plan.reason)
            return text, False
        if self._proofback_apply(target, plan.text, injector, event):
            return plan.text, True
        return None

    def _proofback_apply(
        self, target: ProofTarget, correction: str, injector: InjectorBackend, event: dict
    ) -> bool:
        """Erase the interrupted span, type *correction*, and recover if typing fails.

        Only backspaces from the end of the burst YazSes typed — the "scratch that"
        mechanism — so no caret is moved. :func:`yazses.inject.replace.run_replacement`
        runs the steps, each only if needed:

        1. erase ``target.erase_count`` characters;
        2. type the correction (paced under ``[srpace]``, as dictation is);
        3. if that failed: delete what of it certainly landed, and type the erased
           words back — they are known exactly, ``target.erased``;
        4. if the erase or the restore failed: put the erased words on the clipboard.

        :func:`settle_replacement` turns the step results into the undo records and the
        notice; this method applies its answer. Returns whether the correction landed.
        Never raises.

        A failure is also passed to ``_report_failure`` first, as Spoken Edit and
        Punch-In do (:meth:`_replace_last_burst`): it names the cause (a permission, a
        missing tool) and is rate-limited through the same record, so one broken
        injector is one cause toast whichever of the three features hit it. The outcome
        notice that follows says where the words are. Neither quotes them.
        """
        from yazses.inject.replace import run_replacement
        from yazses.proofback.bargein import REPLACED, settle_replacement

        def type_text(text: str, tally: InjectionTally) -> None:
            if not self._config.srpace.enabled:
                tally.inject(text)
            elif self._inject_paced(text, tally, event) is False:
                raise RuntimeError("the focused field does not take dictation")

        if self._config.fieldaware.enabled and self._config.srpace.enabled:
            # So the recovery cannot type the erased words into that field either.
            injector = _FieldGuardedInjector(injector, self._focused_field_refuses)
        steps = run_replacement(
            target, correction, injector, type_text=type_text, copy=self._rescue_to_clipboard
        )
        self._log_replacement_steps("Proofback", steps, len(correction))
        outcome = settle_replacement(
            target, correction, erased=steps.erased, typed=steps.typed,
            restored=steps.restored, copied=steps.copied,
        )
        event["proofback_result"] = outcome.result
        self._rewrite_undo_records(target.original, outcome.record)
        if outcome.result == REPLACED:
            event["final_text"] = correction
            log.info("Proofback: replaced %d chars from word %d.",
                     target.erase_count, target.word_index)
            return True
        event["injected"] = False
        event["discard_reason"] = "proofback_not_typed"
        if steps.error is not None:
            self._report_failure(steps.error, where="inject")
        # Lengths only: the words themselves stay out of the log above DEBUG.
        log.warning("Proofback: correction not typed (%s); %d erased chars %s.",
                    outcome.result, target.erase_count,
                    "typed back" if steps.restored else
                    "copied to the clipboard" if steps.copied else "NOT saved")
        with self._lock:
            self._state.last_error = f"proofreading correction not typed ({outcome.result})"
        if outcome.notice is not None:
            title, body = outcome.notice
            self._notify_mic(title, body.replace("Ctrl+V", self._paste_chord()), actions=False)
        return False

    def _replace_last_burst(
        self, last: str, new: str, injector: InjectorBackend, *, label: str, wording: Wording
    ) -> ReplacementOutcome:
        """Retype the whole last burst *last* as *new* — Spoken Edit and Punch-In.

        The same recovery rule as Interruptible Proofreading
        (:mod:`yazses.inject.replace`): if *new* cannot be typed after the erase, the
        erased words are typed back; failing that they go on the clipboard with a
        notice; failing that the notice points at the application's own undo. An erase
        that stopped part-way is never typed over. The ledger and ``[timeline]`` then
        say what is on screen — *new* when it landed, *last* when it was typed back,
        and nothing (the record is dropped) when the screen is uncertain, so the next
        "scratch that" can delete too little but never text before the dictation.

        Returns the :class:`~yazses.inject.replace.ReplacementOutcome`. Never raises.
        A failure is also passed to ``_report_failure``, which names its cause (a
        missing tool, a permission) and is rate-limited; the outcome notice that
        follows says where the words are. Neither quotes them.
        """
        from yazses.inject.replace import Span, run_replacement, settle_replacement

        span = Span(last)
        steps = run_replacement(span, new, injector, copy=self._rescue_to_clipboard)
        self._log_replacement_steps(label, steps, len(new))
        outcome = settle_replacement(
            span, new, erased=steps.erased, typed=steps.typed, restored=steps.restored,
            copied=steps.copied, wording=wording,
        )
        # `outcome.record` excludes the new text; for a whole-burst replacement the
        # new text simply takes the burst's place (`kept` is "").
        self._rewrite_undo_records(last, outcome.record + new if outcome.typed else outcome.record)
        if outcome.typed:
            return outcome
        if steps.error is not None:
            self._report_failure(steps.error, where="inject")
        log.warning("%s: not typed (%s); %d erased chars %s.", label, outcome.result,
                    len(last),
                    "typed back" if steps.restored else
                    "copied to the clipboard" if steps.copied else "NOT saved")
        try:
            with self._lock:
                self._state.last_error = f"{label.lower()} not typed ({outcome.result})"
        except Exception:  # noqa: BLE001 - bookkeeping must never break recovery
            log.debug("%s: last_error update failed", label, exc_info=True)
        if outcome.notice is not None:
            title, body = outcome.notice
            self._notify_mic(title, body.replace("Ctrl+V", self._paste_chord()), actions=False)
        return outcome

    @staticmethod
    def _rescue_to_clipboard(rescued: str) -> bool:
        """Put erased words on the clipboard for the user to paste back. Never raises."""
        try:
            from yazses.system.clipboard import set_clipboard

            return bool(set_clipboard(rescued))
        except Exception:  # noqa: BLE001 - recovery must never raise
            log.debug("Replacement: clipboard copy failed", exc_info=True)
            return False

    @staticmethod
    def _log_replacement_steps(label: str, steps: ReplacementSteps, replacement_len: int) -> None:
        """Log each failed replacement step by exception type — never its message.

        A backend's message can quote the text it was typing, so the message goes to
        DEBUG only, with the traceback.
        """
        if steps.erase_error is not None:
            log.warning("%s: erasing the old text failed (%s).", label,
                        type(steps.erase_error).__name__)
            log.debug("%s: erase failure", label, exc_info=steps.erase_error)
        if steps.type_error is not None:
            log.warning("%s: typing the new text failed after the erase "
                        "(%d of %d chars delivered; %s).", label, steps.delivered,
                        replacement_len, type(steps.type_error).__name__)
            log.debug("%s: typing failure", label, exc_info=steps.type_error)
        if steps.restore_error is not None:
            log.warning("%s: typing the erased words back failed (%s).", label,
                        type(steps.restore_error).__name__)
            log.debug("%s: restore failure", label, exc_info=steps.restore_error)

    def _erase_uncertain(self, error: PartialEraseError) -> str:
        """An undo's backspaces failed part-way: drop the history and say so.

        Some of the text may be gone already, so sending the same count again would
        delete what the user had before it.
        """
        self._forget_typed_text()
        self._sendto_last_burst = ""  # partly retracted: not for "send to"
        cause = error.__cause__ or error
        log.warning("Undo: the erase failed and may be partial (%s); history dropped.",
                    type(cause).__name__)
        log.debug("Undo: erase failure", exc_info=cause)
        self._report_failure(cause, where="inject")
        self._notify_mic(
            "⌨ Undo stopped part-way",
            "Some of the text may still be there. Delete the rest by hand; YazSes "
            "will not erase it again.",
            actions=False,
        )
        return "failed part-way: the undo history was dropped"

    def _rewrite_undo_records(self, original: str, record: str) -> None:
        """Make the newest undo records for the burst *original* say *record*.

        ``""`` drops the burst. Only when the newest entry *is* that burst — otherwise
        it is a record of something else and is left alone. Never raises.
        """
        if record == original:
            return
        if getattr(self, "_sendto_last_burst", None) == original:
            self._sendto_last_burst = record
        try:
            if self._ledger.last_text() == original:
                if record:
                    self._ledger.replace_last(record)
                else:
                    self._ledger.scratch_last()
            timeline = getattr(self, "_timeline", None)
            if timeline is not None:
                timeline.replace_last(original, record)
        except Exception:  # noqa: BLE001 - bookkeeping must never break the burst
            log.debug("Undo-record rewrite failed", exc_info=True)

    def _active_injector(self) -> InjectorBackend:
        """Return the remote injector while a remote session is up, else the local one.

        The session itself decides, not the tray state: `REMOTE_ACTIVE` is set once when
        the tunnel comes up, and every burst then moves the state through RECORDING and
        INJECTING, so checking it sent all dictation to the local machine. The remote
        injector exists exactly while a session does (`_handle_remote_start` sets it,
        `_handle_remote_stop` clears it).

        Waits first for an overlapped hold-end hotkey release (see
        `_release_hotkey_modifier_overlapped`), so no keystroke can overtake it.
        """
        self._await_hotkey_release()
        with self._lock:
            remote = self._remote_injector
        if remote is not None:
            return remote
        assert self._injector is not None
        return self._injector

    # ---- IPC handlers ------------------------------------------------------

    def _injection_backend_name(self) -> str | None:
        """The concrete injector in use. Wrappers (e.g. LinuxInjector) expose the
        selected primary via ``backend_name`` — prefer it so status/doctor report
        the real backend (ClipboardInjector, YdotoolInjector, …) rather than the
        opaque wrapper class."""
        from yazses.inject.auto import describe_injector

        if self._injector is None:
            return None
        return describe_injector(self._injector)

    def _report_failure(
        self,
        error: BaseException | str,
        where: str,
        *,
        lost_text: bool = False,
        text_maybe_partial: bool = False,
    ) -> object | None:
        """Tell the user what broke and what to do about it. Never raises.

        Every caller of this already logged the failure and set ``last_error``. Both
        are invisible: the log needs `yazses logs`, and ``last_error`` reaches only
        `yazses status` — the tray does not colour on it, so a microphone that will
        not open leaves the badge **idle blue** while nothing is typed. This is the
        only path on which the person holding the key finds out.

        Rate-limited by diagnosis slug: a broken microphone fails on every burst, and
        five identical toasts teach the user to dismiss YazSes notifications, which
        costs more than the suppressed repeats. Returns the ``Diagnosis`` when one was
        shown and None when it was suppressed, so callers (and tests) can tell the two
        apart.

        ``lost_text`` marks a failure that cost the user dictated words (the injector
        raised after the transcript existed). Such a failure is reported every time and
        says plainly that the text was not typed: the 300 s silence would otherwise leave
        the second lost sentence unannounced. ``text_maybe_partial`` softens that to "may
        not have been fully typed" when part of the text could already be on screen (a
        paced burst that landed its first clauses, a streaming commit); the absolute
        wording is used only when nothing was typed. The words are *not* copied to the
        clipboard here -- that overwrites whatever the user had copied, and is an
        owner decision.

        Wrapped whole, because it runs from the audio and hotkey threads on paths that
        are *already* handling a failure — an exception here would replace a fixable
        problem with an unfixable one.
        """
        try:
            from yazses.system import notify as notify_mod
            from yazses.system.diagnosis import REPEAT_SILENCE_S, diagnose, should_notify

            found = diagnose(error, where=where)
            with self._lock:
                # Wall clock, not monotonic: this record is persisted so a crash
                # loop cannot re-toast one fault five times, and a monotonic
                # reading from a dead process means nothing in a live one.
                fresh = should_notify(
                    found.slug,
                    time.time(),
                    self._diagnosed_at,
                    # Negative: "never silenced", whatever the clock's resolution.
                    silence_s=-1.0 if lost_text else REPEAT_SILENCE_S,
                )
            if not fresh:
                return None
            self._persist_shown_notices()

            # ADR-v2-132 asks whether the report offer should wait for a *repeated*
            # fault. The better rule falls out of the diagnosis itself: offer it only
            # when YazSes could not identify the failure. A recognised one already
            # carries the command that fixes it, and an issue about a missing ydotool
            # helps nobody -- least of all the person who now has two things to do.
            actions = None
            if found.report_worthy:
                actions = [notify_mod.NotifyAction("report", "Prepare a bug report")]

            # A named function, not a lambda with a default argument: `notify` declares
            # `on_action: Callable[[str], None] | None`, and the two-parameter lambda
            # neither matched that signature nor gave mypy a type to infer. `found` is
            # closed over rather than bound as a default -- there is exactly one call
            # here and it happens before the loop variable can change.
            diagnosis = found

            def _on_action(key: str) -> None:
                if key == "report":
                    self._prepare_bug_report(diagnosis)

            # A recognised fault carries no button, so there is nothing to answer and no
            # reason for it to outlive its own relevance -- it clears itself. Only the
            # unrecognised one, which offers to prepare a report, stays until you decide.
            urgency, expire_ms = notify_mod.toast_policy(bool(actions))
            body = found.body
            if lost_text:
                lead = (
                    "What you just said may not have been fully typed."
                    if text_maybe_partial
                    else "What you just said was not typed."
                )
                body = f"{lead} {body}"
            notify_mod.notify(
                found.title,
                body,
                urgency=urgency,
                expire_ms=expire_ms,
                actions=actions,
                on_action=_on_action,
            )
            return found
        except Exception:  # noqa: BLE001 - never mask the failure being reported
            log.debug("Could not report a failure to the user", exc_info=True)
            return None

    def _prepare_bug_report(self, diagnosis) -> bool:
        """Open GitHub's issue form, pre-filled. Sends nothing. Never raises.

        ADR-v2-132 option (b). **YazSes makes no request** — the browser does, to a page
        the user then reads and submits from their own account. So this adds no entry to
        ADR-019's egress inventory, and `tests/test_egress_inventory.py` should keep
        passing untouched; if it ever needed editing for this, the implementation went
        wrong.

        The body is assembled by the same `report.collect` the `yazses report` command
        uses, so redaction has one implementation rather than two. Returns whether a
        browser was reached, so a silent failure is distinguishable from a silent
        success — this runs from a toast, where there is nothing else to see.
        """
        try:
            from yazses.system import report as report_mod
            from yazses.system.browser import open_url

            paths = self._platform.paths
            gathered = report_mod.collect(
                config_file=paths.config_file,
                # `daemon.log`, the same name `yazses report` passes. Getting this
                # wrong costs nothing visible: `_log_tail` answers "<no log file>"
                # and the report is filed without the section that explains the bug.
                log_file=paths.log_dir / "daemon.log",
                data_dir=paths.data_dir,
                # Not a displayer: this builds a bug report. Eating the toast
                # that prompted the user to click "prepare a report" would be a
                # particularly unkind way to lose one.
                status=self._handle_status(
                    Request(method="status", params={"consume_notifications": False})
                ),
            )
            body = report_mod.summarise_for_issue(gathered, diagnosis=diagnosis)
            title = getattr(diagnosis, "title", "YazSes problem report")
            return bool(open_url(report_mod.issue_url(title, body)))
        except Exception:  # noqa: BLE001 - a toast button must never take the daemon down
            log.exception("Could not prepare a bug report")
            return False

    def _queue_notification(self, title: str, body: str) -> None:
        """Hold a toast the daemon cannot show, for the tray to collect.

        Registered with ``system.notify.set_fallback_sink`` at startup, so it only
        ever runs where ``notify-send`` is absent — Windows and macOS. Called from
        the audio and hotkey threads, hence the lock.

        The queue is bounded and drops the OLDEST on overflow: these are status
        messages, so a recent one ("switched back to your USB mic") is worth more
        than the tenth copy of an older one, and an unbounded queue behind a tray
        that has quit would grow for the life of the daemon.
        """
        with self._lock:
            self._pending_notifications.append({"title": title, "body": body})
            if len(self._pending_notifications) > _MAX_PENDING_NOTIFICATIONS:
                del self._pending_notifications[:-_MAX_PENDING_NOTIFICATIONS]

    def _peek_notifications(self) -> list[dict[str, str]]:
        """The queued toasts, left in place. Caller must hold ``self._lock``.

        A copy, not the live list: the caller serialises it outside the lock, and
        handing out the object the audio thread appends to is a race waiting to be
        found on a machine nobody is debugging.
        """
        return list(self._pending_notifications)

    def _drain_notifications(self) -> list[dict[str, str]]:
        """Take the queued toasts. Caller must hold ``self._lock``."""
        if not self._pending_notifications:
            return []
        pending = self._pending_notifications
        self._pending_notifications = []
        return pending

    def _handle_status(self, request: Request | None) -> dict[str, object]:
        # Only a caller that can *display* a toast may consume the queue. Default True
        # rather than False, and the direction is the whole compatibility story: the
        # daemon keeps running the build it started with until `yazses restart`, so an
        # older tray polling a newer daemon is an ordinary state after an upgrade. It
        # sends no flag. Defaulting to False would leave the queue undrained and the
        # tray re-showing the same toast every poll — a regression. Defaulting to True
        # means an unaware caller behaves exactly as it does today, and every skew
        # combination is no worse than the current one.
        consume = bool(
            (getattr(request, "params", None) or {}).get("consume_notifications", True)
        )
        with self._lock:
            # Same clock as the stamp in `run()` -- mixing the two yields a
            # difference that is neither.
            uptime = (
                (monotonic_including_suspend() - self._state.started_at)
                if self._state.started_at
                else 0.0
            )
            # Literal keys below, not `**` merged: the report redactor's guard
            # classifies every key it can see in this return (#644).
            active = self._active_engine_fields()
            return {
                "state": self._state.state.value,
                "ready": self._state.ready,
                # The version of the code THIS PROCESS is running, which is not the
                # version of the CLI asking. A daemon keeps running the build it
                # started with until it is restarted, so an upgrade leaves the two
                # disagreeing until `yazses restart` -- and nothing could see that
                # before this field existed.
                "version": _running_version(),
                # `[stt] model` as configured. What actually decodes can differ: a
                # Parakeet or Moonshine that is missing or fails to load falls back to
                # Whisper, and the engine below is the one that came up (#644).
                "model": self._config.stt.model,
                "engine": active["engine"],
                "engine_model": active["engine_model"],
                "engine_fallback": active["engine_fallback"],
                # `[stt] idle_unload_s` (ADR-029): whether the model above is in memory
                # now, and how long it has been idle. None at the default of 0, where the
                # model is never released and there is nothing to report -- the same
                # null-when-off shape as `handsfree` and `morse`. A block of its own
                # rather than more flat `engine_*` keys: those say *which* decoder came
                # up, this says whether it is resident, and the later ADR-029 units
                # (`latency`, `tts`, ...) report residency facts of the same kind.
                "stt_residency": self._stt_residency_payload(),
                # `[residency] latency_keep_alive_s` (ADR-029): the governor pool's loaded
                # models and idle times; null when there is no pool or keep-alive is 0.
                "latency_residency": self._latency_residency_payload(),
                "hotkey": self._resolved_hotkey(),
                "injection_backend": self._injection_backend_name(),
                "last_error": self._state.last_error,
                "uptime_s": round(uptime, 2),
                "platform": self._platform.name,
                "streaming_enabled": self._config.streaming.enabled,
                "commands_enabled": self._config.commands.enabled,
                # Resolved ADR-v2-011 role map; {} when [modality] is off.
                "modality_roles": dict(getattr(self, "_modality_roles", {})),
                "read_back": self._config.accessibility.read_back,
                "tts_backend": self._tts.name if self._tts is not None else None,
                "remote_connected": self._remote_forwarder is not None and self._remote_forwarder.is_connected(),
                # For the voice-activity overlay (yazses-overlay).
                "audio_level": round(self._state.audio_level, 6),
                "vad_threshold": self._config.accessibility.vad_threshold,
                # Audio-input health (device change + silent-streak resilience).
                "input_device": self._state.input_device or self._config.audio.device or None,
                "last_good_device": self._state.last_good_device,
                "silent_streak": self._state.silent_streak,
                # How many consecutive silent clips count as trouble. The tray needs this
                # to colour the icon on the same rule the daemon notifies on, instead of
                # calling a single discarded clip a fault.
                "silent_streak_threshold": self._config.audio.silent_streak_threshold,
                # "No text target" guard: True/False/None for the current burst (drives yellow).
                "target_ok": self._state.target_ok,
                # Command mode: True while the dedicated command key is held (drives purple).
                "command_mode": self._command_mode,
                # Confidence Ink (ADR-v2-001): feature state + last-burst count.
                "confidence_enabled": self._config.confidence.enabled,
                "low_confidence_last": self._last_low_confidence_words,
                # Meeting Mode (ADR-v2-127), for the tray's Start/Stop entries. `state`
                # already says "meeting" while capturing, but two things it cannot say
                # are whether the feature is even on and whether the post-pass is still
                # running -- and both are states in which a click must be refused with a
                # reason rather than silently doing nothing. Finalizing is invisible
                # otherwise: capture has ended, the state is back to IDLE, and the
                # transcript is still being written.
                "meeting_enabled": self._config.meeting.enabled,
                "meeting_active": self._meeting_controller is not None,
                "meeting_finalizing": self._meeting_finalizing,
                # The camera switch (#924): state, holders, failures. The tray's Camera
                # toggle and its held/released line read it; None if it cannot be read.
                "camera": self._camera_status_payload(),
                # Decode latency over a bounded recent window, per model (#296).
                # Percentiles, not a mean: decode time is right-skewed and it is
                # the slow tail you wait through. The count travels with it so a
                # p95 over six utterances cannot be read as a p95.
                "decode_latency": self._latency.as_dict(),
                "outcomes": self._outcomes.as_dict(),
                # Staged dictation (#294): what is pending review, if anything.
                "staged": self.staged_state(),
                # Toasts the daemon could not show itself (no libnotify — Windows and
                # macOS), handed to the tray to display natively. Drained by this read
                # so each one is delivered once — but ONLY for a caller that says it
                # can show them (see `consume` above). Every other reader gets the same
                # list and leaves it in place.
                #
                # It used to drain unconditionally, and `status` has fourteen callers.
                # The overlay polls it continuously alongside the tray and cannot
                # display a notification; whichever poll landed first took the toast
                # and it was simply lost. On Windows and macOS this queue is the only
                # notification channel there is.
                "notifications": (
                    self._drain_notifications() if consume else self._peek_notifications()
                ),
                # Hands-free health (#416) — `None` for anybody who has not enabled a
                # camera capability, which is the shipped default, and every reader treats
                # it as "nothing to report".
                #
                # A literal key with a null value rather than a key added conditionally
                # afterwards, and the difference is not cosmetic:
                # `tests/test_report_redacts_the_daemon_block.py` walks this function's
                # AST for the dict it *returns* and classifies every literal key in it as
                # machine fact or user prose. Assembling the payload into a local and
                # returning that found six keys instead of thirty-seven and quietly
                # switched a privacy guard off.
                "handsfree": self._handsfree_payload(),
                # Biosignal switches ([biosignal]): aggregate state only -- run state, signal
                # quality, the false-positive guard's state, the calibration verdict and
                # counts. None while the feature is off. Never a sample, threshold or
                # amplitude (`_biosignal_payload` whitelists what may pass).
                "biosignal": self._biosignal_payload(),
                # Implicit gaze refinement (#607): running or dormant, the reason, and two
                # counts (clicks seen, clicks paired with gaze). None while `[gaze_refine]` is
                # off. Never a coordinate, a timestamp or a window.
                "gaze_refine": self._gaze_refine_payload(),
                # Grants given after this daemon started, e.g. ["input_monitoring"]: the
                # hotkey tap was built without them and needs a restart (#578). A list of
                # fixed names, [] on every install where nothing was missing at start.
                "stale_permissions": self._stale_permissions(),
                # macOS: {"keyboard_capture", "input_monitoring", "microphone"} as this
                # process is answered ("ok" / "denied" / "unknown"); None elsewhere and
                # during start-up (#562).
                "permissions": self._permission_view(),
                # The overlay reads the dwell progress out of this to draw a ring before a
                # click fires. States, flags and a 0..1 fraction -- never a pose or position.
                "headpointer": self._headpointer_payload(),
                # Acoustic Context Profiles: the room scene and the gate in force, or None
                # while the feature is off or has judged no burst. Numbers and a label only.
                "acoustic": self._acoustic.status() if self._acoustic is not None else None,
                # Mouth-Sound Switch scan state, for the overlay's highlight: flags, an index
                # and the configured item labels -- never audio. None while the feature is off.
                "mouthswitch": self._mouthswitch_payload(),
                # Vocal Morse (ADR-v2-105): whether Morse mode is on and how it was entered,
                # for the CLI and the overlay. None while `[morsevox]` is off. States, flags
                # and a character count -- never a decoded character.
                "morse": self._morsevox.status() if self._morsevox is not None else None,
            }

    #: Counters `status` may carry from the biosignal runner: integers only, by name.
    _BIOSIGNAL_STATUS_COUNTS = ("blocks", "events", "intents", "accepted", "dropped",
                                "watchdog_trips", "backlogs_discarded", "detectors")

    @staticmethod
    def _biosignal_label(value: object) -> str | None:
        """A short fixed-vocabulary state label, or None for anything else (free text,
        numbers, long strings): a label is a name like ``good`` or ``suspended``, never
        prose, so nothing a user said or a path can ride along."""
        if isinstance(value, str) and 0 < len(value) <= 24:
            text = value.strip().lower()
            if text and all(c.isalnum() or c in "_- " for c in text):
                return text
        return None

    def _biosignal_payload(self) -> dict[str, object] | None:
        """Privacy-safe biosignal health for `status`, or None when the feature is off.

        Aggregate fields only, taken from ``runner.status()``: the run state, signal quality,
        the false-positive governor's state, the calibration verdict and event counts. No raw
        signal, no thresholds, no amplitudes -- each value is passed through a whitelist
        (fixed-vocabulary labels and integers), so a richer runner status cannot widen it by
        accident. Called with ``self._lock`` held by `status`; it only reads the runner's
        own snapshot (its lock is never held across a callback), takes no disk read and
        never raises.
        """
        runner = getattr(self, "_biosignal_runner", None)
        if runner is None:
            return None
        try:
            st = runner.status()
            if not isinstance(st, dict):
                return None
            pipeline = st.get("pipeline")
            pipeline = pipeline if isinstance(pipeline, dict) else {}
            governor = st.get("governor")
            calibration = st.get("calibration")
            if isinstance(calibration, dict):
                calibration = calibration.get("state")
            state = self._biosignal_label(st.get("state"))
            if state is None:
                state = "running" if st.get("running") else "stopped"
            out: dict[str, object] = {
                "state": state,
                "quality": self._biosignal_label(pipeline.get("quality", st.get("quality"))),
                "governor": self._biosignal_label(
                    governor.get("state") if isinstance(governor, dict) else governor),
                "calibration": self._biosignal_label(calibration),
                "squeeze_active": bool(st.get("squeeze_active")),
                "suspended": bool(pipeline.get("suspended", False)),
            }
            counts: dict[str, int] = {}
            for name in self._BIOSIGNAL_STATUS_COUNTS:
                value = st.get(name, pipeline.get(name))
                if isinstance(value, int) and not isinstance(value, bool):
                    counts[name] = value
            out["counts"] = counts
            dropped = st.get("dropped_reasons")
            if isinstance(dropped, dict):
                out["dropped_reasons"] = {
                    label: int(n) for k, n in list(dropped.items())[:8]
                    if (label := self._biosignal_label(k)) is not None
                    and isinstance(n, int) and not isinstance(n, bool)
                }
            return out
        except Exception:  # pragma: no cover - defensive; a status poll must not fail
            log.debug("biosignal status payload failed", exc_info=True)
            return None

    def _mouthswitch_payload(self) -> dict[str, object] | None:
        """The Mouth-Sound Switch's scan state for `status`, or None when it has no runner."""
        runtime = getattr(self, "_mouthswitch", None)
        if runtime is None:
            return None
        try:
            return runtime.status_payload()
        except Exception:  # pragma: no cover - defensive
            log.debug("mouth-switch status payload failed", exc_info=True)
            return None

    def _headpointer_payload(self) -> dict[str, object] | None:
        """The Head-Pointer's privacy-safe state for `status`, or None when it is not running.

        None for every install that has not turned it on, so the reply is unchanged for them.
        """
        runtime = getattr(self, "_headpointer", None)
        if runtime is None or not runtime.active:
            return None
        try:
            return runtime.command("status")
        except Exception:  # pragma: no cover - defensive
            log.debug("head-pointer status payload failed", exc_info=True)
            return None

    def _handsfree_payload(self) -> dict[str, object] | None:
        """Privacy-safe hands-free health for `yazses status`. Caller holds ``self._lock``.

        Names, states, ages and counts — never a gaze coordinate, head angle, blendshape
        score or landmark. `handsfree/observability.py` is where that is enforced: its facts
        record has nowhere to put one.

        Two things this must not do, because `status` is polled continuously by the tray and
        the overlay: no disk read and no subprocess. That is why the calibration check and
        the camera-permission probe are `doctor`'s job and are reported as *not determined*
        here rather than guessed at — the alternative is a monitor query on every poll.

        What the daemon uniquely knows is whether a runtime path for each capability was
        actually built, which is the difference between "your face switch is broken" and
        "your face switch was never constructed because the webcam deps are missing".
        """
        try:
            from yazses.handsfree.observability import (
                COVERED_UNREADABLE_REASON,
                PERCEPTION_COVERED,
                PERCEPTION_FAILED,
                PERCEPTION_RUNNING,
                PERCEPTION_STOPPED,
                as_payload,
            )
            from yazses.handsfree.probe import (
                facts_from_config,
                gaze_destructive_flags,
                gaze_target_facts,
            )

            facts = facts_from_config(self._config)
            if not facts.features_requested and not facts.safety_configured:
                return None
            # What a gaze target can be on this session (#418): a pure environment
            # classification, so unlike the calibration verdict it is safe on a status poll.
            # The flags are this daemon's own, so the "close this" rows say what it does.
            confirm, refuse = gaze_destructive_flags(self._config)
            facts = gaze_target_facts(
                facts, confirm_destructive=confirm, refuse_destructive_fallback=refuse
            )
            gaze_running = getattr(self, "_gaze_targeter", None) is not None
            # By module rather than by class name or `isinstance`: the name is a string
            # two files can agree on by accident, and importing the backend to compare
            # types would pull a camera module into a status poll.
            face_running = any(
                type(source).__module__.startswith("yazses.facegesture")
                for source in getattr(self, "_extra_activations", ()) or ()
            )
            head_runtime = getattr(self, "_headpointer", None)
            head_running = bool(getattr(head_runtime, "active", False))
            running = gaze_running or face_running or head_running
            # What the shared source can say about itself, but only for a consumer that
            # really leases it: Glance-Type gaze, once #396 moved it across. The source
            # is lazy, so "dormant" is the honest state before the first hold and is
            # *not* reported as a stopped camera. Channels and age are read only while
            # it is running — a dormant source's empty channel tuple would otherwise
            # print as "no face in view" for a camera nobody has opened yet.
            shared = None
            gaze_shared = gaze_running and getattr(self, "_gaze_on_shared_source", False)
            face_shared = face_running and getattr(self, "_face_on_shared_source", False)
            # The Head-Pointer has no own-capture path: `build_headpointer` takes the shared
            # source, so a running Head-Pointer *is* a shared consumer. Leaving it out made
            # a head-only install report "each consumer opens its own capture" -- false --
            # and no per-channel freshness at all.
            head_shared = head_running
            if gaze_shared or face_shared or head_shared:
                perception = getattr(self, "_perception", None)
                if perception is not None:
                    shared = perception.status()
            channels: tuple[str, ...] | None = None
            age_ms: float | None = None
            # A name and a kind word, never a value (#416): which processor is open, and
            # whether a failure was the camera, a dependency or the face model.
            backend_name = str(getattr(shared, "backend", "") or "") if shared is not None else ""
            failure_kind = (
                str(getattr(shared, "failure_kind", "") or "") if shared is not None else ""
            )
            if shared is None:
                reason = (
                    "each camera consumer opens its own capture today, so no shared "
                    "per-channel freshness is reported"
                )
            else:
                if shared.state.value == "running":
                    channels = shared.channels
                    if shared.last_sample_age_s is not None:
                        age_ms = shared.last_sample_age_s * 1000.0
                reason = (
                    f"shared camera source {shared.state.value}"
                    + (f" ({shared.failure_reason})" if shared.failure_reason else "")
                    + (
                        ""
                        if face_shared or head_shared
                        else "; the camera opens on the first gaze sample"
                    )
                )
            # A source that FAILED (camera taken, model missing) used to print as healthy
            # because a consumer existing was taken to mean the camera was open. A *dormant*
            # source stays "running" on purpose: Glance-Type is lazy, so it is the honest
            # pre-first-hold state, and the reason text says the camera has not opened.
            perception_state = PERCEPTION_RUNNING if running else PERCEPTION_STOPPED
            if running and shared is not None:
                if shared.state.value == "failed":
                    perception_state = PERCEPTION_FAILED
            switch = getattr(self, "_camera_switch_obj", None)
            if running and switch is not None and switch.covered:
                perception_state = PERCEPTION_COVERED
                reason = COVERED_UNREADABLE_REASON if switch.unreadable else ""
            # The Head-Pointer's own state and the pointer it would move -- the daemon is
            # the only process that holds them, and `status` printed "unknown" for both.
            head_facts: dict[str, Any] = {}
            if "headpointer" in facts.features_requested:
                head_facts = _head_facts(head_runtime)
            facts = dataclasses.replace(
                facts,
                perception_state=perception_state,
                perception_consumers=int(gaze_running) + int(face_running) + int(head_running),
                perception_channels=channels,
                perception_age_ms=age_ms,
                perception_backend=backend_name,
                perception_failure_kind=(
                    failure_kind if perception_state == PERCEPTION_FAILED else ""
                ),
                perception_reason=(
                    reason
                    if running else
                    "no camera consumer was built at start-up — `yazses doctor` says why"
                ),
                # A consumer that was never constructed is not a wired consumer *here*,
                # whatever the registry says about the build. Reporting the registry's
                # answer for a source this process does not hold would be the "printed OK
                # for something that cannot act" failure the row exists to end.
                # `*_wired` stays the registry's answer ("a runtime path exists in this
                # build"); whether this daemon *constructed* it is `*_built`. Overwriting
                # the first with the second told a user whose face switch simply lacked a
                # dependency that "nothing will happen ... nothing to fix locally".
                face_built=(
                    face_running if "facegesture" in facts.features_requested else None
                ),
                gaze_built=(
                    gaze_running if "gaze" in facts.features_requested else None
                ),
                **head_facts,
                # The live ACTIVE/PAUSED/FAULTED snapshot, when the global gate exists. The
                # facts record has always had a slot for it ("None outside the daemon"), but
                # nothing in the daemon filled it, so `status` and the settings panel could
                # only ever say the state was unknown. Names, flags and ages only.
                safety=_gate_status(getattr(self, "_handsfree_safety", None)),
                # What the face switch's select / confirm / cancel last did, one line each.
                switch_actions=_switch_action_lines(self),
                # What `handsfree pause` holds through the camera switch (gate off, #1017),
                # so the panel can show it paused and offer Resume. Names only.
                paused_inputs=_handsfree_paused_inputs(getattr(self, "_camera_switch", None))
                + _handsfree_paused_switches(self),
            )
            return as_payload(facts)
        except Exception:  # pragma: no cover - defensive
            log.debug("hands-free status payload failed", exc_info=True)
            return None

    def _handle_handsfree(self, request: Request) -> dict[str, object]:
        """IPC: `pause | resume` for every hands-free input at once (ADR-v2-148, #420).

        The emergency stop and the explicit re-arm behind the settings panel, the CLI and any
        voice/switch/tray path. Neither takes a pointer position: a user who cannot aim must
        be able to stop the pointer. Pause does the most it can in every configuration: with
        the global gate on it pauses every source; with it off it pauses each input that is
        running on its own -- the Head-Pointer, the microphone inputs, the `[emg]` switch, and
        the face switch and gaze (#1017), which it releases through the camera switch exactly
        as `camera off` does but on their own account, so neither `camera on` nor this resume
        undoes the other. The reply names the scope, so nobody believes an input stopped that
        did not.

        Resume never says "Resumed" while the gate's pause still holds (#1022): when the gate
        has sources and could arm none of them, the reply is not ok, names the refused
        sources, and the inputs that read only the pause flag (Vocal Joystick, Mouth-Sound
        Switch, Vocal Morse, Voice Mouse Grid) stay paused rather than being restarted under it.
        """
        action = str(request.params.get("action", ""))
        if action not in ("pause", "resume"):
            return {"ok": False, "reason": f"unknown action {action!r}"}
        gate = getattr(self, "_handsfree_safety", None)
        candidate = getattr(self, "_headpointer", None)
        runtime = candidate if candidate is not None and getattr(candidate, "active", False) else None
        scope: list[str] = []
        reasons: list[str] = []
        try:
            if action == "pause":
                if gate is not None:
                    gate.pause("paused by the user")
                    scope.append("all hands-free input")
                    if getattr(self, "_biosignal", None) is not None:
                        self._biosignal_check_gate()  # releases a held squeeze at once
                if runtime is not None:
                    runtime.command("pause")
                    if gate is None:
                        scope.append("Head-Pointer")
                if (joystick := getattr(self, "_vocaljoystick", None)) is not None:
                    joystick.toggle("pause", scope, reasons)  # closes its microphone
                if (switch := getattr(self, "_mouthswitch", None)) is not None:
                    switch.toggle("pause", scope, reasons)  # closes its microphone, ends a scan
                if (morse := getattr(self, "_morsevox", None)) is not None:
                    morse.toggle("pause", scope, reasons)  # ends Morse mode, closes its mic
                if gate is not None and getattr(self, "_mousegrid", None) is not None:
                    # Nothing to close: the grid reads the gate's flag on every open (#1022).
                    scope.append("Voice Mouse Grid")
                camera = getattr(self, "_camera_switch", None)
                if gate is None and camera is not None:
                    # No gate to stop them (#1017): release them as `camera off` would; the
                    # face switch ends any open hold as it lets go.
                    held = camera.withhold(_HANDSFREE_CAMERA_INPUTS)
                    scope.extend(_HANDSFREE_CAMERA_INPUTS[name] for name in held)
                if gate is None:
                    chords = getattr(self, "_gesture", None)
                    runner = getattr(chords, "runner", None)
                    if chords is not None and runner is not None:
                        # No gate for the chord engine to ask: pause it itself.
                        if not runner.engine.paused:
                            chords.command("pause")
                            self._handsfree_paused_gesture = True
                        if getattr(self, "_handsfree_paused_gesture", False):
                            scope.append("Gesture Chords")
                    self._handsfree_switches_paused = True
                    if getattr(self, "_emg_hold", None) is not None:
                        scope.append("EMG switch")
                # Last: ending a held squeeze transcribes its take on this thread.
                if (emg := getattr(self, "_emg_hold", None)) is not None:
                    emg.release()
                if not scope:
                    return {
                        "ok": False,
                        "reason": "nothing hands-free is running, and the global stop is off "
                        "(`[handsfree_safety] enabled = false`)",
                    }
                return {"ok": True, "scope": scope}
            # resume: clear the Head-Pointer's own fault and re-arm it first (that is what
            # tells the gate it may arm), then re-arm every other source the gate knows.
            ok = True
            self._handsfree_switches_paused = False
            if gate is None and getattr(self, "_emg_hold", None) is not None:
                scope.append("EMG switch")
            if getattr(self, "_handsfree_paused_gesture", False):
                self._handsfree_paused_gesture = False
                if (chords := getattr(self, "_gesture", None)) is not None:
                    chords.command("resume")
                    scope.append("Gesture Chords")
            if runtime is not None:
                result = runtime.command("resume")
                if result.get("ok"):
                    scope.append("Head-Pointer")
                else:
                    ok = False
                    reasons.append(str(result.get("reason") or "Head-Pointer would not re-arm"))
            if getattr(self, "_biosignal", None) is not None:
                # One explicit action lifts the false-positive guard's suspension too, and
                # lets the gate know the source is alive so the resume below can arm it.
                self._biosignal_release_governor()
                if gate is not None:
                    self._biosignal_heartbeat(gate)
            rearm = gate.resume() if gate is not None else None
            # The gate keeps the pause when it has sources and could arm none of them (#1022).
            # The inputs below read only that flag, so restarting them now would let them act
            # under a pause the status still reports, and a later gate-only stop (chord, face
            # switch) would find the flag already set: no edge, so their microphones stay open.
            held = gate is not None and bool(gate.status().user_paused)
            held_back: list[str] = []
            if (joystick := getattr(self, "_vocaljoystick", None)) is not None:
                if held:
                    held_back.append("Vocal Joystick")
                else:
                    # Opens its microphone; it is no gate source, so the gate arms nothing
                    # for it.
                    ok = joystick.toggle("resume", scope, reasons) and ok
            if (switch := getattr(self, "_mouthswitch", None)) is not None:
                if held:
                    held_back.append("Mouth-Sound Switch")
                else:
                    # Opens its microphone and listens for a pop; no scan starts until one
                    # is heard.
                    ok = switch.toggle("resume", scope, reasons) and ok
            if (morse := getattr(self, "_morsevox", None)) is not None:
                if held:
                    held_back.append("Vocal Morse")
                else:
                    # Reopens the level stream that listens for the entry hum, if that is on.
                    ok = morse.toggle("resume", scope, reasons) and ok
            if gate is not None and getattr(self, "_mousegrid", None) is not None:
                # Reads the gate's flag on every open, so it needs no restart (#1022).
                if held:
                    held_back.append("Voice Mouse Grid")
                else:
                    scope.append("Voice Mouse Grid")
            if gate is not None and getattr(self, "_emg_hold", None) is not None:
                # Reads the gate's pause on every squeeze, as the grid does.
                if held:
                    held_back.append("EMG switch")
                else:
                    scope.append("EMG switch")
            if (camera := getattr(self, "_camera_switch", None)) is not None and not held:
                # Only what a gate-off pause withheld (#1017): with the gate on nothing is, and
                # a held pause restores nothing. A camera the user switched off stays off, and
                # the scope says so.
                camera_on = camera.is_on
                for name in camera.restore(_HANDSFREE_CAMERA_INPUTS):
                    label = _HANDSFREE_CAMERA_INPUTS[name]
                    if name in camera.parked:
                        label += (" (not reopened: its camera index changed while a camera "
                                  "is covered; `yazses camera on` reopens it)")
                    scope.append(
                        label if camera_on
                        else f"{label} (the camera is off; `yazses camera on` reopens it)"
                    )
            if rearm is not None:
                scope.extend(n for n in rearm.armed if n not in scope)
                if getattr(self, "_biosignal", None) is not None:
                    # Resume the exposure clock now rather than at the watcher's next tick;
                    # `_biosignal_check_gate` only does so if the gate really lets it act.
                    self._biosignal_check_gate()
                if rearm.refused:
                    ok = False
                    reasons.append(
                        "not ready to re-arm: " + ", ".join(rearm.refused)
                        + (f" ({rearm.reason})" if rearm.reason else "")
                    )
            if held:
                # Never "Resumed" while the stop still holds: say so, and what it holds.
                ok = False
                reasons.append(
                    "the pause is still in force, because no input could re-arm"
                    + (f"; still paused: {', '.join(held_back)}" if held_back else "")
                )
            if not scope and not reasons:
                return {"ok": False, "reason": "nothing hands-free is running"}
            reply: dict[str, object] = {"ok": ok and bool(scope), "scope": scope}
            if reasons:
                reply["reason"] = "; ".join(reasons)
            return reply
        except Exception as exc:
            log.exception("hands-free %s raised", action)
            return {"ok": False, "reason": f"failed: {type(exc).__name__}"}

    def _handle_shutdown(self, _request: Request) -> dict[str, bool]:
        threading.Thread(target=self.shutdown, name="ipc-shutdown", daemon=True).start()
        return {"ok": True}

    def _handle_pin_mic(self, request: Request) -> dict[str, object]:
        """Pin capture to a mic by name (empty = follow OS default). Applies live."""
        device = str(request.params.get("device", "")).strip()
        try:
            self._apply_pin(device)
        except Exception as exc:
            log.exception("pin_mic failed")
            return {"ok": False, "error": str(exc)}
        return {"ok": True, "device": device}

    def _handle_recalibrate_mic(self, _request: Request) -> dict[str, object]:
        """Re-measure the active mic and write vad_threshold. Async (takes about 9 s)."""
        with self._lock:
            busy = self._state.state != TrayState.IDLE
        if busy:
            return {"ok": False, "reason": "busy — try again when idle"}
        threading.Thread(
            target=self._recalibrate_mic, name="tray-recalibrate", daemon=True
        ).start()
        return {"ok": True, "started": True}

    def _handle_inject(self, request: Request) -> dict[str, object]:
        text = str(request.params.get("text", ""))
        if not text:
            return {"ok": False, "reason": "empty text"}
        with self._lock:
            ready = self._state.ready
        if not ready or self._injector is None:
            return {"ok": False, "reason": "daemon still loading; try again in a moment"}
        self._forget_typed_text()
        self._injector.inject(text)
        return {"ok": True, "backend": type(self._injector).__name__}

    def _handle_remote_start(self, request: Request) -> dict[str, object]:
        host = str(request.params.get("host", ""))
        if not host:
            return {"ok": False, "reason": "host is required"}
        port = int(request.params.get("port", self._config.remote.ssh_port))
        key_file = str(request.params.get("key_file", self._config.remote.key_file))

        with self._lock:
            existing = self._remote_forwarder
            if existing is not None and existing.is_connected():
                return {
                    "ok": False,
                    "reason": "a remote session is already active; "
                    "run `yazses remote --stop` first",
                }
            self._remote_generation = generation = getattr(self, "_remote_generation", 0) + 1
            # A recording's watchers (toggle, auto-stop, the cap) read any other state
            # as "ended elsewhere" and would leave its microphone open.
            if self._state.state not in _REMOTE_KEEPS_STATES:
                self._state.state = TrayState.REMOTE_SETUP

        def _connect() -> None:
            try:
                fwd = RemoteForwarder(
                    agent_port=self._config.remote.agent_port,
                )
                fwd.connect(host=host, port=port, key_file=key_file)
                proxy = RemoteInjectorProxy(
                    host="127.0.0.1",
                    port=self._config.remote.agent_port,
                    token=fwd.token,
                    is_alive=fwd.is_connected,
                    on_uncertain=self._forget_typed_text,
                )
                with self._lock:
                    wanted = generation == self._remote_generation
                    if wanted:
                        self._remote_forwarder = fwd
                        self._remote_injector = proxy
                        # The session routes text whatever the state reads.
                        if self._state.state not in _REMOTE_KEEPS_STATES:
                            self._state.state = TrayState.REMOTE_ACTIVE
                if not wanted:
                    fwd.disconnect()
                    log.info("Remote session to %s was cancelled before it came up", host)
                    return
                log.info("Remote session active: %s", host)
            except Exception as exc:
                log.error("Remote connect failed: %s", exc)
                with self._lock:
                    # Compare-and-set: this runs on its own thread, long after the
                    # request. If the user has since started dictating or a meeting,
                    # that state is the truth and this failure does not own it.
                    # A stopped or replaced attempt owns neither the state nor
                    # the reported error.
                    if generation == self._remote_generation:
                        if self._state.state == TrayState.REMOTE_SETUP:
                            self._state.state = self._resting_state()
                        self._state.last_error = str(exc)

        threading.Thread(target=_connect, name="remote-connect", daemon=True).start()
        return {"ok": True, "state": "connecting"}

    def _handle_remote_stop(self, _request: Request) -> dict[str, object]:
        """Tear the SSH tunnel down -- and report honestly when it did not go down.

        `remote/local_proxy.py` is one of only two paths that can send what the user
        said off this machine (ADR-019), so "disconnected" is a privacy claim rather
        than a status line. A `disconnect()` that raises leaves the SSH child alive --
        `RemoteForwarder.disconnect` clears `_process` on its last line -- so the
        handle goes back instead of being dropped, or nothing could ever reach that
        tunnel again. It is restored only if no `remote_start` claimed the slot while
        we were outside the lock, which `disconnect()` blocking for up to five seconds
        leaves ample room for.
        """
        with self._lock:
            # Cancels a connect that is still in progress (see `_handle_remote_start`).
            self._remote_generation = getattr(self, "_remote_generation", 0) + 1
            fwd = self._remote_forwarder
            injector = self._remote_injector
            self._remote_forwarder = None
            self._remote_injector = None
            # Compare-and-set: only a remote session's own states go back to rest. An
            # unconditional IDLE here cancelled a dictation in progress and hid a
            # running meeting.
            if self._state.state in (TrayState.REMOTE_SETUP, TrayState.REMOTE_ACTIVE):
                self._state.state = self._resting_state()
        if fwd is not None:
            try:
                fwd.disconnect()
            except Exception as exc:
                log.warning("Remote disconnect raised: %s", exc)
                with self._lock:
                    if self._remote_forwarder is None:
                        self._remote_forwarder = fwd
                        self._remote_injector = injector
                return {"ok": False, "reason": f"disconnect failed: {exc}"}
        return {"ok": True}

    def _handle_remote_status(self, _request: Request) -> dict[str, object]:
        with self._lock:
            connected = (
                self._remote_forwarder is not None
                and self._remote_forwarder.is_connected()
            )
            return {
                "connected": connected,
                "state": self._state.state.value,
            }

    def _handle_enroll_start(self, _request: Request) -> dict[str, object]:
        with self._lock:
            if self._state.state not in (TrayState.IDLE, TrayState.PAUSED):
                return {"ok": False, "reason": f"cannot enroll in state {self._state.state.value}"}
            self._state.state = TrayState.ENROLLING

        def _enroll() -> None:
            try:
                from yazses.accessibility.enroll import run_wizard
                run_wizard(config_path=self._platform.paths.config_file)
                # Reload config so the new thresholds take effect
                self._config = load_config(self._platform.paths.config_file)
                if self._padding_buffer is not None:
                    self._padding_buffer = PreSpeechRingBuffer(
                        padding_ms=self._config.accessibility.pre_speech_padding_ms,
                        sample_rate=self._config.audio.sample_rate,
                    )
            except Exception as exc:
                log.error("Enrollment error: %s", exc)
                with self._lock:
                    self._state.last_error = str(exc)
            finally:
                with self._lock:
                    if self._state.state == TrayState.ENROLLING:
                        self._state.state = TrayState.IDLE

        threading.Thread(target=_enroll, name="enroll", daemon=True).start()
        return {"ok": True, "state": "enrolling"}

    def _handle_streaming_enable(self, _request: Request) -> dict[str, object]:
        self._config.streaming.enabled = True
        if self._stream_engine is None and self._engine is not None:
            self._stream_engine = StreamingEngine(
                self._engine,
                self._config.streaming.partial_interval_ms,
            )
        return {"ok": True, "streaming_enabled": True}

    def _handle_streaming_disable(self, _request: Request) -> dict[str, object]:
        self._config.streaming.enabled = False
        return {"ok": True, "streaming_enabled": False}

    def _handle_mark_last_wrong(self, request: Request) -> dict[str, object]:
        if self._corpus is None:
            return {"ok": False, "reason": "learning capture is off — turn it on with "
                                  "`yazses features enable learning`"}
        params = request.params if isinstance(request.params, dict) else {}
        correction = params.get("correction")
        flagged = self._corpus.mark_last_wrong(correction)
        return {"ok": flagged}

    def _handle_ask_human(self, request: Request) -> dict[str, object]:
        """Ask the user a question out loud on an agent's behalf (ADR-020 §1, §4).

        Lives here rather than in the MCP server because this process owns the
        three things the feature turns on: the microphone, the knowledge of
        whether a hold is in progress, and the injector that must **not** fire —
        the answer travels back to the caller and is never typed into whatever the
        user had open.

        Every refusal is returned as data, never raised: the caller is an agent on
        the other side of a JSON-RPC socket, and it needs the reason to decide
        whether to ask again.
        """
        from yazses.mcp.ask import AskHumanService, Refusal

        params = request.params if isinstance(request.params, dict) else {}
        question = str(params.get("question") or "")
        caller = str(params.get("caller") or "an agent")
        timeout_s = float(params.get("timeout_s") or 30.0)

        # One budget for the daemon's lifetime: the service is rebuilt per request, so
        # a budget built inside it would start empty every time (audit AGT-01). A
        # changed `[mcp] ask_human_per_hour` is applied in place, keeping what is spent.
        limit = self._config.mcp.ask_human_per_hour
        budget = self._ask_human_budget
        budget.max_per_hour = limit

        # An exchange owns the speaker and the microphone from the first word of the
        # question to the end of the answer. A second one would be spoken into the
        # first one's recording, and its words handed to the wrong caller.
        mcp_on = self._config.mcp.ask_human
        if mcp_on and self._mic_holds_other_voices():
            return {
                "ok": False,
                "reason": "A meeting or voice enrolment is being recorded; nothing is "
                          "asked aloud or listened to during it. Try again later.",
                "retry_after_s": None,
                "deferred": True,
            }
        turn = self._side_mic_turn
        if mcp_on and not turn.acquire(blocking=False):
            return {
                "ok": False,
                "reason": "The microphone is busy with another spoken question or a "
                          "Punch-In re-speak; try again shortly.",
                "retry_after_s": HOLD_RETRY_S,
                "deferred": True,
            }

        speaker = self._ask_human_speaker()
        if mcp_on:
            with self._lock:
                self._ask_human_hold_seq = self._hold_seq

        def take_the_speaker() -> None:
            # Only for an admitted question: a refused one leaves read-back playing.
            # A read-back still playing would cut the question off and be recorded
            # into the answer.
            self._silence_readback()
            # A switch scan naming items on the same voice would cancel the question.
            switch = getattr(getattr(self, "_mouthswitch", None), "runner", None)
            if switch is not None:
                try:
                    switch.hush()
                except Exception:  # noqa: BLE001 - silencing must never break the question
                    log.debug("Mouth-Sound Switch hush failed", exc_info=True)
            # Claim the utterance in the same step as reading the hold count, on the
            # thread that will speak: a hold from here on cancels the question even if
            # `speak` has not been entered yet (see `_speak_readback`).
            with self._lock:
                if self._hold_seq != self._ask_human_hold_seq:
                    raise Refusal(
                        "A dictation started before the question was spoken; try "
                        "again shortly.",
                        retry_after_s=HOLD_RETRY_S,
                        deferred=True,
                    )
                begin = getattr(speaker, "begin", None)
                if begin is not None:
                    try:
                        begin()
                    except Exception:  # noqa: BLE001 - a claim must never break the question
                        log.debug("ask_human speech claim failed", exc_info=True)

        service = AskHumanService(
            budget=budget,
            speaker=speaker,
            listener=self._ask_human_listener,
            max_per_hour=self._config.mcp.ask_human_per_hour,
            enabled=self._config.mcp.ask_human,
            # A hold means the user is speaking right now. `_state.state` is the
            # same field the tray reads, so this cannot drift from what the user
            # sees.
            is_holding=lambda: self._state.state == TrayState.RECORDING,
            clock=time.monotonic,
            interrupted=lambda: self._hold_seq != self._ask_human_hold_seq,
            before_speaking=take_the_speaker,
        )
        try:
            return {"ok": True, "answer": service.ask(question, caller=caller, timeout_s=timeout_s)}
        except Refusal as refusal:
            return {
                "ok": False,
                "reason": str(refusal),
                "retry_after_s": refusal.retry_after_s,
                "deferred": refusal.deferred,
            }
        finally:
            if mcp_on:
                turn.release()

    def _mic_holds_other_voices(self) -> bool:
        """Whether an open recording would put other speech into an agent's answer.

        A meeting records other people, and what they say may never reach an agent
        (ADR-019). Enrolment would record the spoken question as the user's voice.
        """
        with self._lock:
            return (
                self._meeting_controller is not None
                or self._state.state == TrayState.ENROLLING
            )

    def _ask_human_speaker(self):
        """The TTS backend, or one that raises if speech is unavailable.

        Raising is right: a question the user never heard must not be recorded as
        asked, and `AskHumanService` turns the failure into a refusal that does not
        spend the caller's budget.
        """
        tts = getattr(self, "_tts", None)
        if tts is not None:
            return tts

        class _Unavailable:
            #: `AskHumanService` refuses a "null" voice with a message saying how to
            #: install one, without opening the microphone.
            name = "null"

            def speak(self, text: str) -> None:
                raise RuntimeError(
                    "no text-to-speech backend is configured "
                    "(`yazses features enable read-back` installs one)"
                )

        return _Unavailable()

    def _ask_human_listener(self, timeout_s: float) -> str:
        """Record one answer and transcribe it, **without touching the injector**.

        Uses the recorder's own start/stop rather than the hold-to-talk path on
        purpose: `_on_hold_end` is where transcription becomes typing, and this
        answer must reach the caller instead. Reusing it would type the user's
        reply into whatever window happened to be focused.

        The recorder is always stopped, including on failure — leaving the stream
        open would hold the microphone against the next real dictation.

        It ends when the answer does (#640): after speech and then
        ``[mcp] ask_human_end_silence_s`` of quiet, with no answer when nothing is said
        within ``ask_human_no_speech_s``, and at the caller's timeout at the latest.
        Speech is the dictation gate the hands-free watcher polls: the live level from
        ``_on_audio_chunk`` against ``[accessibility] vad_threshold``. The decision
        itself is :class:`yazses.endpoint.answer.AnswerEndpoint`, which is pure.
        """
        from yazses.endpoint.answer import NO_SPEECH, AnswerEndpoint

        recorder, engine = self._recorder, self._engine
        if recorder is None or engine is None:
            # Both are built during startup. An empty answer is the honest result
            # when there is nothing to record with — the caller already treats ""
            # as "no answer given" and falls back accordingly.
            log.warning("Cannot ask for a spoken answer before capture and STT are ready.")
            return ""

        mcp = self._config.mcp
        threshold = self._config.accessibility.vad_threshold
        started = time.monotonic()
        judge = AnswerEndpoint(
            started_at=started,
            timeout_s=timeout_s,
            end_silence_s=mcp.ask_human_end_silence_s,
            no_speech_s=mcp.ask_human_no_speech_s,
        )
        outcome: str | None = None
        # A meeting can start while the question is being read out.
        if self._mic_holds_other_voices():
            log.info("ask_human: a meeting or enrolment started; not listening.")
            return ""
        # A hold that barged in on the question and was already released leaves the
        # recorder free, but the user has spoken over the question: do not listen.
        asked_at = self._ask_human_hold_seq
        if asked_at is not None and self._hold_seq != asked_at:
            log.info("ask_human: a hold interrupted the question; not listening.")
            return ""
        token = self._start_side_recording()
        if token is None:
            log.info("ask_human: a dictation is using the microphone; not listening.")
            return ""
        try:
            self._prefetch_stt_engine()
            while outcome is None and self._side_take is token:
                time.sleep(_ASK_HUMAN_POLL_S)
                with self._lock:
                    level = self._state.audio_level
                outcome = judge.observe(time.monotonic(), level >= threshold)
        finally:
            audio = self._stop_side_recording(token)
            if audio is not None:
                with self._lock:
                    self._state.audio_level = 0.0  # the answer is over; the overlay calms down
        if audio is None:
            log.info("ask_human: a dictation started while listening; no answer is taken.")
            return ""
        log.info("ask_human: listening ended (%s) after %.1f s.", outcome,
                 time.monotonic() - started)
        if self._mic_holds_other_voices():
            log.info("ask_human: a meeting or enrolment started while listening; "
                     "no answer is taken.")
            return ""
        if outcome == NO_SPEECH:
            # Nothing crossed the gate, so there is nothing to decode -- and decoding a
            # quiet room is how Whisper hands back the words it was primed with (#598).
            return ""
        if not len(audio):
            return ""
        return (engine.transcribe(audio) or "").strip()

    # ---- Signals & helpers -------------------------------------------------

    def _build_macro_context(self) -> MacroContext:
        """Resolve dynamic macro placeholders at injection time.

        date/time reflect the moment of dispatch. Clipboard capture is a P2
        item (left empty in P1), so ``${clipboard}`` resolves to "" for now.
        """
        from datetime import datetime
        now = datetime.now()
        return MacroContext(
            clipboard="",
            date=now.strftime("%Y-%m-%d"),
            time=now.strftime("%H:%M"),
            author=self._config.macros.author,
        )

    def _configure_logging(self) -> None:
        level_name = self._config.general.log_level.upper()
        level = logging.getLevelNamesMapping().get(level_name)
        if level is None:
            raise ValueError(f"Invalid log_level in config: {self._config.general.log_level!r}")
        fmt = "%(asctime)s %(levelname)s %(name)s: %(message)s"
        logging.basicConfig(level=level, format=fmt)

        # Persist a rotating diagnostic log so `yazses start` (detached, stdout
        # to /dev/null) still leaves a record. Metadata only at INFO — the
        # transcript text is logged at DEBUG only, never in the default file.
        from yazses.system.private_files import private_dir
        from yazses.system.private_log import PrivateRotatingFileHandler

        log_dir = self._platform.paths.log_dir
        target = log_dir / "daemon.log"
        # Adding to the root logger is additive and permanent, so a second call
        # writes every line twice and reaches the 1 MB rotation threshold twice as
        # fast -- halving how much history a bug report can carry. Measured: one
        # call gave one handler, two calls gave two, both on the same file.
        root = logging.getLogger()
        for existing in root.handlers:
            if getattr(existing, "baseFilename", None) == str(target.absolute()):
                existing.setLevel(level)
                return
        try:
            # Owner-only, like every other plaintext store: at DEBUG this file holds the
            # dictated text, and the process umask (022) would make it world-readable.
            # The handler also keeps the file private across rotation, which re-creates it.
            private_dir(log_dir)
            handler = PrivateRotatingFileHandler(target, maxBytes=1_000_000, backupCount=3)
            handler.setFormatter(logging.Formatter(fmt))
            handler.setLevel(level)
            logging.getLogger().addHandler(handler)
            log.info("Logging to %s", target)
        except OSError as exc:
            log.warning("Could not open log file in %s: %s", log_dir, exc)

    def _install_signal_handlers(self) -> None:
        def _cleanup(_signum: int, _frame: FrameType | None) -> None:
            self.shutdown()

        signal.signal(signal.SIGTERM, _cleanup)
        signal.signal(signal.SIGINT, _cleanup)

    def _resolved_hotkey(self) -> str:
        key = self._config.hotkey.key
        return self._platform.default_hotkey if key == "auto" else key

    def _shutdown(self) -> None:
        # Drop the sink first: it points at this instance, and notify() is module
        # level, so leaving it set would queue toasts onto a dead daemon (and keep
        # it alive) in any process that builds a second one — tests, most of all.
        try:
            from yazses.system.notify import set_fallback_sink

            set_fallback_sink(None)
        except Exception:
            log.debug("clearing the notification sink failed", exc_info=True)
        # Biosignal source: `shutdown()` already stopped it on the paths that go through
        # there; stopping again is idempotent (watcher halted, held squeeze released, ledger
        # saved) and covers the paths that reach `run()`'s finally without it. Never skips
        # what follows.
        biosignal = getattr(self, "_biosignal", None)
        if biosignal is not None:
            try:
                biosignal.stop()
            except Exception:
                log.exception("Biosignal source stop raised")
        # A burst being transcribed or typed on another thread would die with the
        # process. Waited for here, while the injector, the streaming engine, the corpus
        # writer and the instance lock it uses are all still up. It starts nothing.
        if not self._bursts_in_flight().wait_idle(_INFLIGHT_WAIT_S):
            log.warning("A dictation was still being transcribed or typed after %d s; "
                        "stopping without waiting for the rest of it.", int(_INFLIGHT_WAIT_S))
        if self._voicehealth:
            try:
                self._voicehealth.close()
            except Exception:
                log.exception("Vocal-Strain Guard close raised")
        if self._predict is not None:
            try:
                self._predict.close()  # stops the worker; never waits on a generation
            except Exception:
                log.exception("Predictive completion close raised")
        if self._timers is not None:
            # A pending voice timer has nothing to report to a desktop that is
            # going away, and its thread must not hold the process open.
            try:
                self._timers.shutdown()
            except Exception:
                log.exception("Voice timer shutdown raised")
        if self._stream_engine is not None:
            try:
                self._stream_engine.stop()  # join the decode loop before exit
            except Exception:
                log.exception("Streaming engine stop raised")
        if self._device_monitor is not None:
            try:
                self._device_monitor.stop()
            except Exception:
                log.exception("Device monitor stop raised")
        for detector in (self._target_detector, self._profile_detector,
                         self._role_detector):
            if detector is None:
                continue
            tracker = getattr(detector, "_atspi", None)
            if tracker is not None:
                try:
                    tracker.stop()
                except Exception:
                    log.exception("AT-SPI tracker stop raised")
        if self._overlay_proc is not None:
            try:
                self._overlay_proc.terminate()
            except Exception:
                log.exception("Overlay terminate raised")
        if self._tray_proc is not None:
            try:
                self._tray_proc.terminate()
            except Exception:
                log.exception("Tray terminate raised")
        if self._edit_watcher is not None:
            try:
                self._edit_watcher.cancel()
            except Exception:
                log.exception("Edit watcher cancel raised")
        if self._gaze_refinement is not None:
            try:
                self._gaze_refinement.stop()  # click hook off, camera lease back
            except Exception:
                log.exception("Gaze refinement stop raised")
        cover_watch: CoverWatch | None = getattr(self, "_cover_watch", None)
        if cover_watch is not None:
            try:
                cover_watch.stop()  # no probe or resume while cameras are closing
            except Exception:
                log.exception("Covered-camera watch stop raised")
        camera_switch = getattr(self, "_camera_switch_obj", None)
        if camera_switch is not None:
            try:
                camera_switch.end_probes()  # an idle probe moves no owner from here on
            except Exception:
                log.exception("Camera switch stop raised")
        # ADR-v2-148 shutdown order: suppress actions first, release backends afterwards,
        # so nothing can fire into a half-closed pointer sink -- and before the camera
        # source below is closed under the Head-Pointer's lease.
        if (emg := getattr(self, "_emg_hold", None)) is not None:
            emg.close()  # as in `shutdown()`: the gate's stop must not type a held squeeze
        if self._handsfree_safety is not None:
            try:
                self._handsfree_safety.shutdown("daemon shutting down")
            except Exception:
                log.exception("Hands-free safety shutdown raised")
        if self._gesture is not None:
            try:
                self._gesture.stop()  # tokens released, freeze dropped, camera lease back
            except Exception:
                log.exception("Gesture Chords stop raised")
        if self._headpointer is not None:
            try:
                self._headpointer.stop()
            except Exception:
                log.exception("Head-Pointer stop raised")
        if self._vocaljoystick is not None:
            try:
                self._vocaljoystick.stop()  # microphone stream closed, pointer sink released
            except Exception:
                log.exception("Vocal Joystick stop raised")
        if self._mouthswitch is not None:
            try:
                self._mouthswitch.stop()  # microphone stream closed, scan ended, sink released
            except Exception:
                log.exception("Mouth-Sound Switch stop raised")
        if self._morsevox is not None:
            try:
                self._morsevox.stop()  # Morse mode ended, microphone stream closed
            except Exception:
                log.exception("Vocal Morse stop raised")

        if self._mousegrid is not None:
            try:
                self._mousegrid.close()  # releases the pointer sink, if one was opened
            except Exception:
                log.exception("Mouse grid close raised")
        if self._gaze_targeter is not None:
            try:
                self._gaze_targeter.close()  # release the camera
            except Exception:
                log.exception("Gaze targeter close raised")
        if self._perception is not None:
            try:
                # Whatever the lease bookkeeping says: a consumer that forgot to
                # release must not leave the webcam open or its loop alive.
                self._perception.close()
            except Exception:
                log.exception("Shared camera source close raised")
        if self._meeting_recorder is not None:
            try:
                self._meeting_recorder.stop()
                if self._meeting_controller is not None:
                    self._meeting_controller.stop_capture()
            except Exception:
                log.exception("Meeting recorder stop raised")
            if (meeting_lock := getattr(self, "_meeting_lock", None)) is not None:
                meeting_lock.release()
        # The push-to-talk recorder: a hold still in progress left its input stream open
        # until process exit. Stop it (idempotent, closes the stream even if stop() raises)
        # and drop the audio -- a take cut off by shutdown is never typed. Before the IPC
        # server, pid file and lock steps so the lock stays released last.
        if self._recorder is not None:
            try:
                self._recorder.stop()
            except Exception:
                log.exception("Recorder stop raised")
        if self._corpus is not None:
            try:
                self._corpus.stop()
            except Exception:
                log.exception("Corpus writer stop raised")
        if self._remote_forwarder is not None:
            try:
                self._remote_forwarder.disconnect()
            except Exception:
                log.exception("Remote forwarder disconnect raised")
        if self._ipc_server is not None:
            try:
                self._ipc_server.shutdown()
            except Exception:
                log.exception("IPC server shutdown raised")
        if self._pid_file_is_ours():
            try:
                self._platform.lifecycle.clear_pid()
            except Exception:
                log.exception("Lifecycle clear_pid raised")
        # LAST, and on purpose. The lock is what a successor waits on before it binds its
        # own IPC socket and writes its own pid file (`_replace_older_daemon` polls it
        # every 0.25 s). Released any earlier, a successor could take over while this
        # process was still tearing down -- and the unlink and `clear_pid()` above would
        # then delete the *successor's* socket and pid file, leaving a healthy daemon
        # that no client can reach and `yazses status` cannot find (measured: a ~0.37 s
        # window on every takeover).
        if self._instance_lock is not None:
            try:
                self._instance_lock.release()
            except Exception:
                log.exception("Instance lock release raised")

    def _pid_file_is_ours(self) -> bool:
        """False only when a pid file names a *different* process than this one.

        A belt to the lock-last ordering in `_shutdown`: where that ordering does not
        hold (a crash path, a platform without a lock primitive), a pid file that
        already carries another process's id belongs to its successor and is not ours
        to delete. Anything unreadable, empty or absent counts as ours, so a stale file
        is still cleared. Both places a lifecycle backend may keep it are read: the
        pid module's own location (Linux) and ``paths.pid_file`` (the others).
        """
        from yazses.system.pid import read_pid_file

        try:
            paths = self._platform.paths
            recorded = [read_pid_file(paths.data_dir)]
            try:
                recorded.append(int(paths.pid_file.read_text(encoding="utf-8").strip()))
            except (ValueError, OSError):
                recorded.append(None)
        except Exception:  # noqa: BLE001 - a stand-in platform: nothing to compare
            return True
        for other in recorded:
            if other is not None and other != os.getpid():
                log.info("Leaving the pid file alone: it names pid %d, not this process.", other)
                return False
        return True


def run() -> None:
    """Entry point used by `yazses-daemon` and `python -m yazses.main`."""
    try:
        # First run: carry any stranded pre-#330 config over before seeding, then
        # seed the recommended feature set if no config exists. Both no-op once a
        # valid config is in place — never override user choices.
        from yazses.system.firstrun import ensure_recommended_config, migrate_legacy_config

        migrate_legacy_config()
        ensure_recommended_config()
    except Exception as exc:  # noqa: BLE001 — config seeding must never block startup
        log.warning("Could not prepare the config file: %s", exc)
    _report_config_problems()
    _report_snap_interfaces()
    try:
        Daemon().run()
    except KeyboardInterrupt:
        sys.exit(0)


def _report_snap_interfaces() -> None:
    """Warn -- in the log *and* on the desktop -- about a crippled snap install.

    This is the single largest source of "I installed it and nothing happened".
    Both interfaces the snap needs are manual-connect, a snap cannot connect its
    own, and without them the daemon starts perfectly: the model loads, the
    state machine reaches IDLE, `yazses status` says healthy, and the microphone
    is never opened or the key is never seen.

    The desktop notification is the load-bearing half. A snap installed from App
    Center or the snapcraft.io web button never passes through a terminal, so
    every existing signal -- the log line, the store description, `doctor` --
    reaches only a user who already suspects something and knows where to look.
    Whoever the toast reaches has not been told anything yet.

    Never raises: this is diagnostics on the startup path.
    """
    try:
        from yazses.system.snap import connection_advice, missing_interfaces

        missing = missing_interfaces()
        if not missing:
            return
        advice = connection_advice(missing)
        for line in advice.splitlines():
            log.warning("%s", line)
        try:
            from yazses.system.notify import notify

            plugs = ", ".join(plug for plug, _ in missing)
            notify(
                "YazSes cannot hear you yet",
                f"Missing permission: {plugs}. Run `yazses doctor` in a terminal "
                "for the one command that fixes it.",
            )
        except Exception:  # noqa: BLE001 — a toast must never block startup
            pass
    except Exception:  # noqa: BLE001 — diagnostics must never block startup
        pass


def _report_config_problems() -> None:
    """Say out loud what was wrong with config.toml, before anything else is logged.

    The config loader repairs what it can and falls back for the rest, so the daemon runs
    either way — but silently running on a value the user did not write is how a config
    drifts for days without anyone noticing. Naming each fault at startup puts it in the
    log the user will read when something feels off, and `yazses doctor` shows the same
    list on demand.
    """
    try:
        from yazses.config import load_config_checked
        from yazses.platform import get_platform

        loaded = load_config_checked(get_platform().paths.config_file)
        if not loaded.problems:
            return
        repaired = sum(1 for p in loaded.problems if p.repaired)
        log.warning(
            "config.toml has %d problem(s) — %d repaired, %d fell back to defaults. "
            "Run `yazses doctor` for the list.",
            len(loaded.problems), repaired, len(loaded.problems) - repaired,
        )
        for problem in loaded.problems:
            log.warning("  config.toml: %s", problem)
    except Exception:  # noqa: BLE001 — diagnostics must never block startup
        pass
