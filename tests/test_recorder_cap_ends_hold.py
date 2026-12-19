"""In hold-to-talk, ``max_record_seconds`` closes the microphone (#1020).

Before this, the cap only dropped audio: the microphone stayed open for as long as a stuck
key or a face resting above its release threshold held the hold. Now the recorder tells
the daemon (``on_cap``) and the daemon closes the stream. What happens to the text depends
on what holds the hold (the maintainer's refined decision on #1020):

* a **keyboard** hold keeps the clip; the real key-up transcribes and types it on the
  listener thread, so no text is typed while the hotkey (a Right Ctrl, a Right Alt) is
  still down. A key-up that never arrives: the next press drops the untyped clip with a
  warning, because typing it then would put it under the key just pressed.
* a **face-switch or biosignal** hold holds no key: the cap transcribes and types at once,
  and the switch's own later release is a no-op.

Toggle mode keeps its own cap watcher (``_toggle_watch``).

No real audio: ``recorder._sd`` is a MagicMock and the audio callback is driven directly
with synthetic blocks, as in ``tests/test_stray_hold_release_types_nothing.py``. The cap
handler runs on a ``record-cap`` thread; each test joins it before asserting.
"""
from __future__ import annotations

import logging
import threading

import numpy as np
import pytest

from yazses.audio import recorder
from yazses.audio.recorder import AudioRecorder
from yazses.config import Config
from yazses.core.daemon import Daemon
from yazses.platform import get_platform
from yazses.platform.base import TrayState

SR = 16000
CAP_S = 1


@pytest.fixture()
def sd(mocker):
    fake = mocker.MagicMock(name="sounddevice")
    mocker.patch.object(recorder, "_sd", return_value=fake)
    return fake


class _Engine:
    def __init__(self) -> None:
        self.calls = 0
        self.lengths: list[int] = []

    def transcribe(self, audio, *args, **kwargs):
        self.calls += 1
        self.lengths.append(int(audio.size))
        return "this sentence is written by my voice"


class _Injector:
    def __init__(self) -> None:
        self.injected: list[str] = []
        self.threads: list[threading.Thread] = []

    def inject(self, text):
        self.injected.append(text)
        self.threads.append(threading.current_thread())

    def inject_backspaces(self, count):
        pass

    def inject_key_sequence(self, keys):
        pass


class _Earcon:
    def __init__(self) -> None:
        self.played: list[str] = []

    def play(self, name, *args, **kwargs):
        self.played.append(name)


_DAEMONS: list[Daemon] = []


@pytest.fixture(autouse=True)
def _cleanup():
    yield
    while _DAEMONS:
        d = _DAEMONS.pop()
        d._stop_event.set()
        d._toggle_gen += 1
    for t in threading.enumerate():
        if t.name in ("record-cap", "toggle-watch"):
            t.join(timeout=5)
            assert not t.is_alive()


def _daemon(sd, cfg: Config | None = None) -> Daemon:
    cfg = cfg or Config()
    cfg.filters.disfluency.enabled = False
    cfg.streaming.enabled = False
    cfg.injection.continuation_window_ms = 0
    cfg.audio.max_record_seconds = CAP_S
    d = Daemon(config=cfg, platform=get_platform())
    _DAEMONS.append(d)
    # Wired as `Daemon._build_pipeline` wires the real one.
    d._recorder = AudioRecorder(SR, CAP_S, on_chunk=d._on_audio_chunk, on_cap=d._on_record_cap)
    d._engine = _Engine()
    d._padding_buffer = None
    d._injector = _Injector()
    d._earcon = _Earcon()
    d._state.target_ok = True
    d._detect_target_async = lambda: None
    d._state.state = TrayState.IDLE
    return d


def _speak(d: Daemon, seconds: float) -> None:
    """Feed ``seconds`` of loud audio in 0.25 s blocks, as PortAudio would."""
    block = SR // 4
    for _ in range(int(seconds * 4)):
        d._recorder._callback(np.full((block, 1), 0.5, dtype=np.float32), block, None, None)


def _join_cap_threads() -> None:
    for t in threading.enumerate():
        if t.name == "record-cap":
            t.join(timeout=5)
            assert not t.is_alive()


def _stream(sd):
    return sd.InputStream.return_value


def _capped_key_hold(d: Daemon) -> None:
    d._on_hold_start(0)
    assert d._state.state is TrayState.RECORDING
    _speak(d, 3 * CAP_S)  # the key is still down; nothing has released it
    _join_cap_threads()


# --- a keyboard hold: the microphone closes at the cap, the key-up types -----------------


def test_the_cap_closes_the_microphone_and_types_nothing_while_the_key_is_held(sd):
    d = _daemon(sd)
    _capped_key_hold(d)

    stream = _stream(sd)
    stream.stop.assert_called_once()
    stream.close.assert_called_once()
    assert d._recorder._stream is None, "the microphone is still open"
    assert d._engine.calls == 0, "transcribed while the key is still down"
    assert d._injector.injected == [], "typed while the key is still down"
    assert d._state.state is not TrayState.RECORDING
    assert d._earcon.played == ["recording_start", "recording_stop"]


def test_the_key_up_types_the_kept_take_once_on_the_listener_thread(sd):
    d = _daemon(sd)
    _capped_key_hold(d)

    d._on_hold_end()  # the key finally comes up, on the hotkey listener's thread

    assert d._engine.calls == 1
    assert len(d._injector.injected) == 1
    assert d._injector.threads == [threading.current_thread()]
    assert d._earcon.played.count("recording_stop") == 1, "the stop earcon played twice"
    assert _stream(sd).close.call_count == 1

    streak = d._silent_streak.streak
    d._on_hold_end()  # a further stray release is the ordinary no-op
    assert d._engine.calls == 1 and len(d._injector.injected) == 1
    assert d._silent_streak.streak == streak


def test_the_kept_take_is_exactly_the_cap(sd):
    d = _daemon(sd)
    _capped_key_hold(d)
    d._on_hold_end()
    d._on_hold_start(0)
    _speak(d, 0.5)
    d._on_hold_end()

    assert d._engine.calls == 2
    # The pipeline pads both the same way: the capped take is the cap, the other 0.5 s.
    capped, released = d._engine.lengths
    assert capped - released == CAP_S * SR - SR // 2


def test_a_press_after_a_lost_key_up_drops_the_untyped_take(sd, caplog):
    caplog.set_level(logging.WARNING, logger="yazses.core.daemon")
    d = _daemon(sd)
    _capped_key_hold(d)

    d._on_hold_start(0)  # the key-up never reached us; this press is down right now
    assert d._state.state is TrayState.RECORDING
    assert "never released, so it was not typed" in caplog.text
    _speak(d, 0.5)
    d._on_hold_end()

    assert d._engine.calls == 1, "the dropped take was transcribed"
    assert d._engine.lengths[0] < CAP_S * SR
    assert len(d._injector.injected) == 1


def test_a_capped_command_key_hold_keeps_command_mode_for_its_key_up_only(sd):
    d = _daemon(sd)
    d._command_mode = True  # as `_on_command_hold_start` sets it
    _capped_key_hold(d)
    assert d._command_mode is False
    assert d._capped_command_mode is True

    d._on_hold_start(0)  # an ordinary dictation press: the command take is dropped
    assert d._command_mode is False
    assert d._capped_command_mode is False


def test_a_switch_release_does_not_type_a_take_waiting_for_its_key_up(sd):
    d = _daemon(sd)
    _capped_key_hold(d)

    d._on_switch_hold_end()  # a face switch's stray release, while the key is still down

    assert d._engine.calls == 0 and d._injector.injected == []
    d._on_hold_end()  # the key-up
    assert d._engine.calls == 1 and len(d._injector.injected) == 1


# --- a face-switch hold: no key is down, so the cap types at once ------------------------


def test_a_switch_hold_is_transcribed_at_the_cap_and_its_release_is_a_no_op(sd, caplog):
    caplog.set_level(logging.INFO, logger="yazses.core.daemon")
    d = _daemon(sd)
    d._on_switch_hold_start(0)
    _speak(d, 3 * CAP_S)
    _join_cap_threads()

    assert _stream(sd).close.call_count == 1
    assert d._engine.calls == 1
    assert len(d._injector.injected) == 1
    assert d._injector.threads[0].name == "record-cap"

    d._on_switch_hold_end()  # the face finally relaxes
    assert d._engine.calls == 1, "the release transcribed a second time"
    assert len(d._injector.injected) == 1, "the release typed a second time"
    assert d._hold_capped is False
    assert "max_record_seconds ended it" in caplog.text

    d._on_switch_hold_start(0)  # and the next hold works as usual
    assert d._state.state is TrayState.RECORDING
    _speak(d, 0.5)
    d._on_switch_hold_end()
    assert d._engine.calls == 2 and len(d._injector.injected) == 2


def test_a_new_hold_waits_for_the_capped_take_still_being_transcribed(sd):
    # Review B1: a press during the capped transcription opened the microphone while the
    # capped burst's pipeline was still running, and its end then set the tray to idle
    # with the new recording open.
    d = _daemon(sd)
    entered, gate = threading.Event(), threading.Event()
    real = d._engine.transcribe

    def slow(audio, *args, **kwargs):
        if d._engine.calls == 0:
            entered.set()
            assert gate.wait(10)
        return real(audio, *args, **kwargs)

    d._engine.transcribe = slow
    d._on_switch_hold_start(0)
    _speak(d, 2 * CAP_S)
    assert entered.wait(5)
    d._on_switch_hold_end()  # swallowed

    press = threading.Thread(target=d._on_switch_hold_start, args=(0,))
    press.start()
    press.join(timeout=0.3)
    assert press.is_alive(), "the new hold did not wait for the capped burst"
    assert d._recorder._stream is None, "a second microphone opened mid-pipeline"

    gate.set()
    press.join(timeout=10)
    assert not press.is_alive()
    _join_cap_threads()
    assert d._state.state is TrayState.RECORDING, "the capped pipeline reset the new burst"
    assert d._recorder._stream is not None
    _speak(d, 0.5)
    d._on_switch_hold_end()
    assert d._engine.calls == 2 and len(d._injector.injected) == 2
    assert d._state.state is not TrayState.RECORDING
    assert d._recorder._stream is None


# --- ordering and races ------------------------------------------------------------------


def test_a_cap_during_a_release_does_not_end_the_burst_twice(sd, monkeypatch):
    # Review B2: the release had already taken the burst but had not left RECORDING yet
    # when the cap fired; the cap ended it as well and it was typed twice.
    d = _daemon(sd)
    entered, gate = threading.Event(), threading.Event()
    real = d._release_hotkey_modifier_overlapped

    def slow() -> None:  # the synchronous ydotool release, or the 1 s poll-thread join
        entered.set()
        assert gate.wait(10)
        real()

    monkeypatch.setattr(d, "_release_hotkey_modifier_overlapped", slow)
    d._on_hold_start(0)
    _speak(d, CAP_S - 0.25)  # just under the cap
    release = threading.Thread(target=d._on_hold_end)
    release.start()
    assert entered.wait(5)
    _speak(d, 1)  # the stream is still open: the cap fires now
    _join_cap_threads()
    gate.set()
    release.join(timeout=10)
    assert not release.is_alive()
    _join_cap_threads()

    assert d._engine.calls == 1
    assert len(d._injector.injected) == 1
    assert d._hold_capped is False
    assert d._capped_clip is False


def test_a_cap_for_a_burst_that_already_ended_does_nothing(sd):
    d = _daemon(sd)
    d._on_hold_start(0)
    seq = d._cap_seq
    _speak(d, 0.5)
    d._on_hold_end()  # released before the cap thread got to run
    assert d._cap_seq is None
    d._on_hold_start(0)  # and a new hold is already recording

    d._end_capped_hold(seq)  # the stale cap

    assert d._state.state is TrayState.RECORDING, "a stale cap ended the next hold"
    assert d._capped_clip is False and d._hold_capped is False
    assert d._engine.calls == 1


@pytest.mark.parametrize("switch", [False, True], ids=["key", "face-switch"])
def test_release_racing_the_cap_ends_the_burst_exactly_once(sd, switch):
    for _ in range(30):
        d = _daemon(sd)
        start = d._on_switch_hold_start if switch else d._on_hold_start
        end = d._on_switch_hold_end if switch else d._on_hold_end
        start(0)
        _speak(d, 0.5)
        seq = d._cap_seq
        assert seq is not None
        barrier = threading.Barrier(2)

        def cap(d=d, seq=seq, barrier=barrier) -> None:
            barrier.wait()
            d._end_capped_hold(seq)

        def release(end=end, barrier=barrier) -> None:
            barrier.wait()
            end()

        threads = [threading.Thread(target=cap), threading.Thread(target=release)]
        for th in threads:
            th.start()
        for th in threads:
            th.join(timeout=10)
            assert not th.is_alive()
        if d._capped_clip:  # the cap won on a key hold: the key-up has already been used
            d._on_hold_end()
        assert d._engine.calls == 1
        assert len(d._injector.injected) == 1
        assert d._recorder._stream is None


def test_a_tap_latched_turn_is_transcribed_at_the_cap(sd):
    # `[autostop]`: the tap's key is already up, so nothing is waiting for a key-up.
    cfg = Config()
    cfg.autostop.enabled = True
    d = _daemon(sd, cfg)
    d._autostop = d._build_autostop(d._config)
    assert d._autostop is not None
    d._on_hold_start(0)
    d._autostop._down, d._autostop._latched = False, True  # a tap latched it open
    _speak(d, 2 * CAP_S)
    _join_cap_threads()
    assert d._engine.calls == 1 and len(d._injector.injected) == 1
    assert not d._autostop.latched
    assert d._capped_clip is False and d._hold_capped is False


# --- a cap landing inside a release (re-review N-a) ---------------------------------------


def _autostop_daemon(sd) -> Daemon:
    cfg = Config()
    cfg.autostop.enabled = True
    d = _daemon(sd, cfg)
    d._autostop = d._build_autostop(d._config)
    assert d._autostop is not None
    return d


def _cap_inside_the_release(d: Daemon, monkeypatch) -> None:
    """Fire the cap after the release's first checks and before its burst lock.

    `_autostop_defer_end` runs in exactly that window, so the cap is injected there.
    """
    def defer_end() -> bool:
        seq = d._cap_seq
        assert seq is not None
        d._end_capped_hold(seq)
        return False

    monkeypatch.setattr(d, "_autostop_defer_end", defer_end)


def test_a_cap_inside_a_command_key_up_still_runs_the_take_as_a_command(sd, monkeypatch, caplog):
    caplog.set_level(logging.WARNING, logger="yazses.core.daemon")
    d = _autostop_daemon(sd)
    d._on_command_hold_start(0)
    _speak(d, 0.5)
    _cap_inside_the_release(d, monkeypatch)

    d._on_command_hold_end()  # the key-up, with the cap landing part-way through it

    assert d._engine.calls == 1
    # A command take: an unmatched phrase is ignored, never typed as dictation.
    assert d._injector.injected == [], "the command was typed as dictation"
    assert d._capped_clip is False and d._capped_command_mode is False
    assert d._command_mode is False
    assert d._recorder._stream is None

    d._on_hold_start(0)  # the next press finds nothing left over
    assert "never released" not in caplog.text


def test_a_cap_inside_a_dictation_key_up_types_the_take_once(sd, monkeypatch):
    d = _autostop_daemon(sd)
    d._on_hold_start(0)
    _speak(d, 0.5)
    _cap_inside_the_release(d, monkeypatch)
    d._on_hold_end()
    assert d._engine.calls == 1 and len(d._injector.injected) == 1
    assert d._capped_clip is False


def test_a_cap_inside_a_switch_release_ends_the_hold_once(sd, monkeypatch):
    d = _autostop_daemon(sd)
    d._on_switch_hold_start(0)
    _speak(d, 0.5)
    _cap_inside_the_release(d, monkeypatch)
    streak = d._silent_streak.streak

    d._on_switch_hold_end()  # the cap transcribes the hold inside this release

    assert d._engine.calls == 1 and len(d._injector.injected) == 1
    assert d._silent_streak.streak == streak, "a second end counted a silent clip"
    assert d._hold_capped is False and d._capped_clip is False


# --- biosignal: a squeeze during a capped decode keeps its heartbeat (re-review N-b) -----


def test_a_squeeze_waiting_for_a_capped_take_counts_as_a_busy_runner(sd):
    d = _daemon(sd)
    d._biosignal_lock = threading.Lock()
    d._handsfree_safety = None
    entered, gate = threading.Event(), threading.Event()
    real = d._engine.transcribe

    def slow(audio, *args, **kwargs):
        if d._engine.calls == 0:
            entered.set()
            assert gate.wait(10)
        return real(audio, *args, **kwargs)

    d._engine.transcribe = slow
    d._biosignal_mode_start("full_text")
    _speak(d, 2 * CAP_S)
    assert entered.wait(5)  # the cap is transcribing the squeeze's take
    d._biosignal_mode_end()  # the squeeze lets go: a no-op

    press = threading.Thread(target=d._biosignal_mode_start, args=("full_text",))
    press.start()
    press.join(timeout=0.3)
    assert press.is_alive(), "the new squeeze did not wait for the capped take"
    # `_biosignal_heartbeat` samples a runner blocked in our callback as alive.
    assert d._biosignal_callbacks > 0, "a squeeze waiting on the cap lets the source go stale"

    gate.set()
    press.join(timeout=10)
    assert not press.is_alive()
    _join_cap_threads()
    assert d._biosignal_callbacks == 0
    assert d._state.state is TrayState.RECORDING
    _speak(d, 0.5)
    d._biosignal_mode_end()
    assert d._engine.calls == 2 and len(d._injector.injected) == 2


# --- toggle mode and wiring --------------------------------------------------------------


def test_toggle_mode_leaves_the_cap_to_its_own_watcher(sd, monkeypatch):
    cfg = Config()
    cfg.hotkey.mode = "toggle"
    d = _daemon(sd, cfg)
    d._toggle = d._build_toggle(d._config)
    ended: list[str] = []
    monkeypatch.setattr(d, "_on_hold_end", lambda **kw: ended.append("end"))

    d._on_toggle_press(0)
    d._on_toggle_release()
    assert d._toggle.latched
    seq = d._cap_seq

    d._end_capped_hold(seq)  # what the recorder's cap would schedule

    assert ended == [], "the recorder cap ended a latched toggle recording"
    assert d._state.state is TrayState.RECORDING
    assert d._capped_clip is False and d._hold_capped is False
    assert d._recorder._stream is not None
    assert d._toggle.latched


def test_the_daemon_wires_the_cap_into_its_dictation_recorder():
    # A source check, as tests/test_headpointer_daemon_wiring.py does: building the real
    # pipeline loads a speech model. Without this argument the cap is the old drop-only cap.
    import inspect

    source = inspect.getsource(Daemon._build_pipeline)
    start = source.index("self._recorder = AudioRecorder(")
    call = source[start:source.index(")", start)]
    assert "on_cap=self._on_record_cap" in call
