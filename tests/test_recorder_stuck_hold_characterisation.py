"""Characterisation of a hold that is never released (#816, synthetic check S4, gap G3).

This pins what the recorder does TODAY when audio keeps arriving long past
``max_record_seconds`` and nothing calls ``stop()``. It is a characterisation for #816
invariant I3 ("bounded hold"), not a statement of what the behaviour should be.

Whether the cap should close the stream, and whether ``[facegesture] max_hold_s`` should
default to a non-zero value under the hands-free gate, is open maintainer question Q2 in
``design/research/2026-11-05-emergency-stop-and-unintended-activation-threat-model.md``.
Both would change a default, so they are outside this test's authority. These tests pin
today's behaviour so that a future decision shows up as a visible diff here.

Nothing opens a real audio device and nothing sleeps: ``_callback`` is driven directly with
synthetic blocks, and ``recorder._sd`` is patched for the one ``start()`` call, as
``tests/test_night_n02_recorder_max_seconds_cap.py`` does. The ``max_hold_s`` release itself
is already covered, at the detector, by ``tests/test_facegesture_stuck_open.py``; only the
default is pinned here.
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


def _open_recorder(mocker) -> tuple[AudioRecorder, MagicMock]:
    stream = MagicMock()
    fake_sd = MagicMock()
    fake_sd.InputStream.return_value = stream
    mocker.patch.object(recorder, "_sd", return_value=fake_sd)
    rec = AudioRecorder(sample_rate=SR, max_seconds=CAP_S)
    rec.start()
    return rec, stream


def test_a_hold_far_past_the_cap_keeps_the_stream_open(mocker):
    rec, stream = _open_recorder(mocker)

    # Ten times the cap, with no stop() and no release.
    for _ in range(10 * CAP_SAMPLES // BLOCK):
        rec._callback(_block(), BLOCK, None, 0)

    # Current behaviour: the cap only drops audio. Nothing stops or closes the stream,
    # and the recorder still owns it. (Q2: should the cap close it?)
    stream.stop.assert_not_called()
    stream.close.assert_not_called()
    assert rec._stream is stream
    assert rec.truncated is True


def test_samples_past_the_cap_are_dropped_and_the_kept_audio_is_exactly_the_cap(mocker):
    rec, stream = _open_recorder(mocker)

    for _ in range(10 * CAP_SAMPLES // BLOCK):
        rec._callback(_block(), BLOCK, None, 0)

    assert rec._n_samples == CAP_SAMPLES
    assert sum(len(c) for c in rec._chunks) == CAP_SAMPLES

    audio = rec.stop()  # the release the hold never got on its own
    assert len(audio) == CAP_SAMPLES
    assert audio.dtype == np.float32
    # Only the explicit stop() closes the stream.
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
    stream.close.assert_not_called()


def test_max_hold_s_is_off_by_default():
    # Q2: whether this should be non-zero under the hands-free gate is a maintainer call.
    assert FacegestureConfig().max_hold_s == 0.0
    assert GestureSwitch().max_hold_s == 0.0


def test_max_hold_s_when_set_releases_a_stuck_hold_once():
    # A face resting above the release threshold never lets go on its own; with the limit
    # set the switch releases it exactly once and does not refire. Fuller coverage lives in
    # tests/test_facegesture_stuck_open.py; this is the same fact in one place beside S4.
    sw = GestureSwitch(0.5, 0.35, max_hold_s=2.0)
    events = [sw.update(0.9, now_s=i * 0.1) for i in range(100)]
    assert [e for e in events if e is not None] == ["start", "end"]
    assert sw.last_end_reason == "max_hold"
