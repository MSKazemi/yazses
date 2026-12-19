"""A hold that is never released (#816, synthetic check S4, gap G3; decided in #1020).

This file first pinned the old behaviour: past ``max_record_seconds`` the recorder dropped
every sample but kept the microphone stream open until something called ``stop()``, so in
hold-to-talk a stuck key or a face resting above its release threshold kept a live
microphone for as long as the hold lasted. The maintainer chose option 1 in #1020 (open
question Q2 in
``design/research/2026-11-05-emergency-stop-and-unintended-activation-threat-model.md``):
the cap ends the recording as if the hold were released.

The recorder still cannot close its own stream from inside the audio callback, so the split
is: the recorder tells its owner once (``on_cap``), and the owner ends the recording. These
tests pin the recorder's half, including ``close_stream()``, which closes the microphone
but keeps the clip for a keyboard hold's key-up. The daemon's half -- the stream closes, a
key hold is typed on its key-up and a face-switch hold at once, each exactly once -- is in
``tests/test_recorder_cap_ends_hold.py``.

Nothing opens a real audio device and nothing sleeps: ``_callback`` is driven directly with
synthetic blocks, and ``recorder._sd`` is patched for the one ``start()`` call, as
``tests/test_night_n02_recorder_max_seconds_cap.py`` does.
"""
from __future__ import annotations

from unittest.mock import MagicMock

import numpy as np

from yazses.audio import recorder
from yazses.audio.recorder import AudioRecorder
from yazses.config import FacegestureConfig
from yazses.facegesture.detector import GestureSwitch

SR = 100  # tiny rate so a 2 s cap is 200 samples
BLOCK = 50
CAP_S = 2
CAP_SAMPLES = CAP_S * SR


def _block() -> np.ndarray:
    return np.full((BLOCK, 1), 0.1, dtype=np.float32)


def _open_recorder(mocker, on_cap=None) -> tuple[AudioRecorder, MagicMock]:
    stream = MagicMock()
    fake_sd = MagicMock()
    fake_sd.InputStream.return_value = stream
    mocker.patch.object(recorder, "_sd", return_value=fake_sd)
    rec = AudioRecorder(sample_rate=SR, max_seconds=CAP_S, on_cap=on_cap)
    rec.start()
    return rec, stream


def test_the_cap_tells_the_owner_once_per_recording(mocker):
    caps: list[int] = []
    rec, _stream = _open_recorder(mocker, on_cap=lambda: caps.append(rec._n_samples))

    for _ in range(10 * CAP_SAMPLES // BLOCK):  # ten times the cap, with no release
        rec._callback(_block(), BLOCK, None, 0)

    assert caps == [CAP_SAMPLES], "the owner must hear of the cap exactly once"
    rec.stop()
    rec.start()  # a new take re-arms it
    for _ in range(10 * CAP_SAMPLES // BLOCK):
        rec._callback(_block(), BLOCK, None, 0)
    assert caps == [CAP_SAMPLES, CAP_SAMPLES]


def test_under_the_cap_the_owner_hears_nothing(mocker):
    caps: list[None] = []
    rec, _stream = _open_recorder(mocker, on_cap=lambda: caps.append(None))
    for _ in range(CAP_SAMPLES // BLOCK):  # exactly at the cap is still kept
        rec._callback(_block(), BLOCK, None, 0)
    assert caps == []
    assert rec.truncated is False


def test_an_owner_that_raises_does_not_abort_the_stream(mocker):
    def boom() -> None:
        raise RuntimeError("owner bug")

    rec, stream = _open_recorder(mocker, on_cap=boom)
    for _ in range(10 * CAP_SAMPLES // BLOCK):
        rec._callback(_block(), BLOCK, None, 0)  # must not raise into PortAudio
    assert rec.truncated is True
    assert len(rec.stop()) == CAP_SAMPLES


def test_without_an_owner_the_stream_stays_open_until_stop(mocker):
    # A recorder nobody listens to (enrollment, a test) keeps the old contract: the cap
    # drops audio and only ``stop()`` closes the stream. The daemon's dictation recorder
    # always has an owner, so this no longer describes hold-to-talk.
    rec, stream = _open_recorder(mocker)

    for _ in range(10 * CAP_SAMPLES // BLOCK):
        rec._callback(_block(), BLOCK, None, 0)

    stream.stop.assert_not_called()
    stream.close.assert_not_called()
    assert rec._stream is stream
    assert rec.truncated is True


def test_samples_past_the_cap_are_dropped_and_the_kept_audio_is_exactly_the_cap(mocker):
    rec, stream = _open_recorder(mocker, on_cap=lambda: None)

    for _ in range(10 * CAP_SAMPLES // BLOCK):
        rec._callback(_block(), BLOCK, None, 0)

    assert rec._n_samples == CAP_SAMPLES
    assert sum(len(c) for c in rec._chunks) == CAP_SAMPLES

    audio = rec.stop()  # what the owner does on hearing of the cap
    assert len(audio) == CAP_SAMPLES
    assert audio.dtype == np.float32
    stream.stop.assert_called_once()
    stream.close.assert_called_once()


def test_further_blocks_after_the_cap_change_nothing(mocker):
    rec, stream = _open_recorder(mocker)
    for _ in range(CAP_SAMPLES // BLOCK):
        rec._callback(_block(), BLOCK, None, 0)
    assert rec.truncated is False  # exactly at the cap is still kept

    kept = rec._n_samples
    chunks = len(rec._chunks)
    for _ in range(100):
        rec._callback(_block(), BLOCK, None, 0)

    assert rec._n_samples == kept == CAP_SAMPLES
    assert len(rec._chunks) == chunks
    assert rec.truncated is True


def test_close_stream_closes_the_microphone_but_keeps_the_clip_for_stop(mocker):
    rec, stream = _open_recorder(mocker, on_cap=lambda: None)
    for _ in range(10 * CAP_SAMPLES // BLOCK):
        rec._callback(_block(), BLOCK, None, 0)

    rec.close_stream()
    stream.stop.assert_called_once()
    stream.close.assert_called_once()
    assert rec._stream is None
    assert rec.has_clip, "the kept clip was lost with the stream"

    audio = rec.stop()  # the key-up, later
    assert len(audio) == CAP_SAMPLES
    stream.close.assert_called_once()  # not closed twice
    assert rec.has_clip is False
    assert rec.stop().size == 0


def test_how_the_stream_ended_survives_from_close_stream_to_stop(mocker):
    rec, stream = _open_recorder(mocker, on_cap=lambda: None)
    rec._callback(_block(), BLOCK, None, 0)
    stream.active = False  # the device vanished before the cap closed the stream
    rec.close_stream()
    assert rec.stream_interrupted is True
    rec.stop()
    assert rec.stream_interrupted is True, "stop() forgot what close_stream() found"
    rec.start()
    assert rec.stream_interrupted is False  # a new take starts clean


def test_two_racing_stops_hand_the_clip_over_once(mocker):
    import threading

    for _ in range(50):
        rec, _stream = _open_recorder(mocker)
        for _ in range(CAP_SAMPLES // BLOCK):
            rec._callback(_block(), BLOCK, None, 0)
        got: list[int] = []
        barrier = threading.Barrier(2)

        def stop(rec=rec, barrier=barrier) -> None:
            barrier.wait()
            got.append(len(rec.stop()))

        threads = [threading.Thread(target=stop) for _ in range(2)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=10)
        assert sorted(got) == [0, CAP_SAMPLES]


def test_max_hold_s_is_off_by_default():
    # #1020 took option 1 only; a non-zero default (option 2) was not taken.
    assert FacegestureConfig().max_hold_s == 0.0
    assert GestureSwitch().max_hold_s == 0.0
