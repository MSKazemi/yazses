"""In hold-to-talk, ``max_record_seconds`` ends the recording as if the hold were released (#1020).

Before this, the cap only dropped audio: the microphone stayed open for as long as a stuck
key or a face resting above its release threshold held the hold, and nothing was typed
until the release. Now the recorder tells the daemon (``on_cap``), the daemon closes the
stream and transcribes what was captured through the release path, and the hold's own
release is a no-op. Toggle mode keeps its own cap watcher (``_toggle_watch``).

No real audio: ``recorder._sd`` is a MagicMock and the audio callback is driven directly
with synthetic blocks, as in ``tests/test_stray_hold_release_types_nothing.py``. The cap
handler runs on a ``record-cap`` thread; each test joins it before asserting.
"""
from __future__ import annotations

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

    def inject(self, text):
        self.injected.append(text)

    def inject_backspaces(self, count):
        pass

    def inject_key_sequence(self, keys):
        pass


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
    # Wired as `Daemon.__init__` wires the real one.
    d._recorder = AudioRecorder(SR, CAP_S, on_chunk=d._on_audio_chunk, on_cap=d._on_record_cap)
    d._engine = _Engine()
    d._padding_buffer = None
    d._injector = _Injector()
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


def test_the_cap_ends_the_hold_and_transcribes_once(sd):
    d = _daemon(sd)
    d._on_hold_start(0)
    assert d._state.state is TrayState.RECORDING

    _speak(d, 3 * CAP_S)  # the key is still down; nothing has released it
    _join_cap_threads()

    stream = _stream(sd)
    stream.stop.assert_called_once()
    stream.close.assert_called_once()
    assert d._recorder.has_clip is False, "the microphone is still open"
    assert d._engine.calls == 1
    # The pipeline pads the clip before the decode; what was kept up to the cap is
    # compared with a released take in the new-hold test below.
    assert d._engine.lengths[0] >= CAP_S * SR
    assert len(d._injector.injected) == 1
    assert d._state.state is not TrayState.RECORDING


def test_the_release_after_the_cap_is_a_no_op(sd, caplog):
    caplog.set_level("INFO", logger="yazses.core.daemon")
    d = _daemon(sd)
    d._on_hold_start(0)
    _speak(d, 2 * CAP_S)
    _join_cap_threads()
    state = d._state.state
    streak = d._silent_streak.streak

    d._on_hold_end()  # the key (or the face switch's "end") finally comes up

    assert d._engine.calls == 1, "the release transcribed a second time"
    assert len(d._injector.injected) == 1, "the release typed a second time"
    assert d._silent_streak.streak == streak, "the release counted as a silent clip"
    assert d._state.state is state
    assert d._state.last_error in (None, "")
    assert _stream(sd).close.call_count == 1
    assert "max_record_seconds ended it" in caplog.text
    # Consumed once: a further stray release takes the ordinary stray path.
    assert d._hold_capped is False


def test_a_new_hold_after_the_cap_records_and_types_normally(sd):
    d = _daemon(sd)
    d._on_hold_start(0)
    _speak(d, 2 * CAP_S)
    _join_cap_threads()
    d._on_hold_end()  # the capped hold's release

    d._on_hold_start(0)
    assert d._state.state is TrayState.RECORDING
    _speak(d, 0.5)
    d._on_hold_end()

    assert d._engine.calls == 2
    # Same padding on both: the capped take is exactly the cap, the released one 0.5 s.
    capped, released = d._engine.lengths
    assert capped - released == CAP_S * SR - SR // 2
    assert len(d._injector.injected) == 2


def test_a_lost_release_does_not_swallow_the_next_holds_release(sd):
    d = _daemon(sd)
    d._on_hold_start(0)
    _speak(d, 2 * CAP_S)
    _join_cap_threads()
    # The capped hold's key-up never arrives; the next press clears the pending no-op.
    d._on_hold_start(0)
    _speak(d, 0.5)
    d._on_hold_end()
    assert d._engine.calls == 2
    assert len(d._injector.injected) == 2


def test_a_cap_for_a_burst_that_already_ended_does_nothing(sd):
    d = _daemon(sd)
    d._on_hold_start(0)
    seq = d._hold_seq
    _speak(d, 0.5)
    d._on_hold_end()  # released before the cap thread got to run
    d._on_hold_start(0)  # and a new hold is already recording

    d._end_capped_hold(seq)  # the stale cap

    assert d._state.state is TrayState.RECORDING, "a stale cap ended the next hold"
    assert d._hold_capped is False
    assert d._engine.calls == 1


def test_release_racing_the_cap_ends_the_burst_exactly_once(sd):
    for _ in range(50):
        d = _daemon(sd)
        d._on_hold_start(0)
        _speak(d, 0.5)
        seq = d._hold_seq
        barrier = threading.Barrier(2)

        def cap(d=d, seq=seq, barrier=barrier) -> None:
            barrier.wait()
            d._end_capped_hold(seq)

        def release(d=d, barrier=barrier) -> None:
            barrier.wait()
            d._on_hold_end()

        threads = [threading.Thread(target=cap), threading.Thread(target=release)]
        for th in threads:
            th.start()
        for th in threads:
            th.join(timeout=10)
            assert not th.is_alive()
        assert d._engine.calls == 1
        assert len(d._injector.injected) == 1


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
    seq = d._hold_seq

    d._end_capped_hold(seq)  # what the recorder's cap would schedule

    assert ended == [], "the recorder cap ended a latched toggle recording"
    assert d._state.state is TrayState.RECORDING
    assert d._hold_capped is False
    assert d._toggle.latched


def test_the_daemon_wires_the_cap_into_its_dictation_recorder():
    # A source check, as tests/test_headpointer_daemon_wiring.py does: building the real
    # pipeline loads a speech model. Without this argument the cap is the old drop-only cap.
    import inspect

    source = inspect.getsource(Daemon._build_pipeline)
    start = source.index("self._recorder = AudioRecorder(")
    call = source[start:source.index(")", start)]
    assert "on_cap=self._on_record_cap" in call
