"""A diarizer that raises must not cost the transcript, or the recording.

Speaker labels are an optional extra computed after the slow decode. The error used to
escape `transcribe_file`, so `yazses transcribe --diarize` wrote nothing and a meeting
got no batch transcript. A meeting also has to keep its audio then: finalize deletes it
by default, and the labels can only be retried from the recording.
"""
from __future__ import annotations

import dataclasses

import numpy as np

from yazses.config import MeetingConfig
from yazses.meeting import recover, store
from yazses.meeting.controller import MeetingController
from yazses.postprocess.prosody import Word
from yazses.recimport.pipeline import transcribe_file

SR = 1000
TEXT = "hello there general kenobi"


class _Engine:
    def transcribe(self, audio, sample_rate=16000):
        return TEXT

    def transcribe_words(self, audio, sample_rate=16000, initial_prompt=None, task=None):
        return TEXT, [
            Word("hello", 0.0, 0.4, 0.9), Word("there", 0.5, 0.9, 0.9),
            Word("general", 2.0, 2.6, 0.9), Word("kenobi", 2.7, 3.1, 0.9),
        ]


class _BrokenDiarizer:
    def diarize(self, audio, sample_rate=16000):
        raise RuntimeError("out of memory in clustering")


def _config(tmp_path):
    return dataclasses.replace(MeetingConfig(output_dir=str(tmp_path)), diarize=True)


def _audio():
    return np.full(4 * SR, 0.5, dtype="float32")


def test_the_transcript_survives_and_says_why_it_is_unlabelled(tmp_path):
    result = transcribe_file(
        None, _config(tmp_path), audio=_audio(), sample_rate=SR,
        engine=_Engine(), diarizer=_BrokenDiarizer(),
    )
    assert result.text.lower().startswith("hello there")
    assert result.diarized is False
    assert "out of memory" in result.diarization_error


def test_a_meeting_keeps_its_recording_when_labelling_fails(tmp_path):
    config = _config(tmp_path)
    assert config.retain_audio is False
    folder = store.new_meeting(config, "m1")
    controller = MeetingController(
        config, folder, "m1", engine=_Engine(), is_silent=lambda c: False,
        diarizer=_BrokenDiarizer(), sample_rate=SR,
    )
    controller.start()
    info = controller.finalize(_audio())

    assert info["audio_kept"] is True
    assert info["diarized"] is False
    assert store.read_meta(folder)["diarization_failed"] is True
    summary = "\n".join(info["summary"])
    assert "speaker labelling failed" in summary
    assert "meeting recover" in summary
    assert info["diarization_failed"] is True
    # The reason is in the meeting folder; the log it would otherwise point at rotates.
    assert "out of memory" in store.read_meta(folder)["diarization_error"]
    assert "out of memory" in summary


def test_the_stored_reason_is_one_short_line():
    assert store.error_line("boom\n  at frame 1\n  at frame 2") == "boom"
    assert len(store.error_line("x" * 5000)) <= 200
    assert store.error_line("") == ""


def test_the_retry_it_advises_is_offered_and_accepted(tmp_path):
    """`recover` refuses a finished meeting, so the advice would be a dead end."""
    config = _config(tmp_path)
    folder = store.new_meeting(config, "m3")
    from yazses.meeting.session import WavFileSink

    sink = WavFileSink(folder / recover.AUDIO, SR)
    sink.write(_audio())
    sink.close()
    store.write_meta(folder, {"id": "m3", "status": "done", "diarization_failed": True})

    assert recover.recovery_refusal(folder, store.read_meta(folder)) is None
    (listed,) = store.list_meetings(config)
    advice = "\n".join(store.recovery_advice(listed))
    assert "speakers were not separated" in advice
    assert "meeting recover m3" in advice

    (folder / recover.AUDIO).unlink()
    (listed,) = store.list_meetings(config)
    assert store.recovery_advice(listed) == []


def test_recover_reports_a_second_failure(tmp_path):
    config = _config(tmp_path)
    folder = store.new_meeting(config, "m2")
    from yazses.meeting.session import WavFileSink

    sink = WavFileSink(folder / recover.AUDIO, SR)
    sink.write(_audio())
    sink.close()
    info = recover.recover_meeting(
        folder, config, engine=_Engine(), diarizer=_BrokenDiarizer(), sample_rate=SR,
    )
    assert info["diarization_failed"] is True
    assert info["audio_kept"] is True
