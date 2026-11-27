"""Window names, window titles and participant names are content, not log metadata.

`daemon.log` is metadata-only at the default level, and `yazses report` bundles its tail
for a public issue, dropping only DEBUG records. Voice window focus wrote the spoken name
and the matched window title (a document, a mail subject, a person) at INFO, meeting
enrollment wrote the participant's name, and the spoken name also went into the corpus
column `intent_action`, which is stored unencrypted.
"""
from __future__ import annotations

import logging

from yazses.windowctl.focus import WindowRef, match_window

SENTINEL = "quixotrel"


def _assert_only_at_debug(caplog) -> None:
    shared = [
        r.getMessage() for r in caplog.records
        if r.levelno >= logging.INFO and SENTINEL in r.getMessage().lower()
    ]
    assert not shared, shared
    # Positive control: the capture sees the logger at all.
    assert any(SENTINEL in r.getMessage().lower() for r in caplog.records)


def test_an_ambiguous_window_query_logs_no_names_above_debug(caplog):
    caplog.set_level(logging.DEBUG, logger="yazses.windowctl.focus")
    windows = [
        WindowRef(id="1", title=f"{SENTINEL} notes alpha"),
        WindowRef(id="2", title=f"{SENTINEL} notes gamma"),
    ]
    assert match_window(f"{SENTINEL} notes", windows) is None
    _assert_only_at_debug(caplog)


def test_two_windows_with_one_title_log_no_names_above_debug(caplog):
    caplog.set_level(logging.DEBUG, logger="yazses.windowctl.focus")
    windows = [WindowRef(id="1", title=SENTINEL), WindowRef(id="2", title=SENTINEL)]
    assert match_window(SENTINEL, windows) is None
    _assert_only_at_debug(caplog)


class _Windows:
    def __init__(self, windows):
        self._windows = windows

    def list_windows(self):
        return self._windows

    def focus(self, window_id):
        return True

    def perform(self, action):
        return False


def _focus(mocker, caplog, windows):
    from yazses.config import Config
    from yazses.core.daemon import Daemon
    from yazses.platform import get_platform

    mocker.patch("yazses.system.notify.notify")
    daemon = Daemon(config=Config(), platform=get_platform())
    daemon._window_backend = _Windows(windows)
    caplog.set_level(logging.DEBUG, logger="yazses.core.daemon")
    caplog.set_level(logging.DEBUG, logger="yazses.windowctl.focus")
    event: dict = {}
    assert daemon._try_window_focus(f"focus {SENTINEL}", event) is True
    return event


def test_voice_focus_that_matches_nothing(mocker, caplog):
    event = _focus(mocker, caplog, [])
    assert event["intent_action"] == "focus"
    _assert_only_at_debug(caplog)

    # Without a notifier, `notify` logs the toast at INFO unless told not to.
    from yazses.system.notify import notify as sent

    assert sent.call_args.kwargs["log_body"] is False


def test_voice_focus_that_activates_a_window(mocker, caplog):
    event = _focus(mocker, caplog, [WindowRef(id="1", title=SENTINEL)])
    assert event["intent_action"] == "focus"
    assert "discard_reason" not in event
    _assert_only_at_debug(caplog)


def test_enrolling_a_participant_logs_no_name_above_debug(tmp_path, caplog):
    import json

    import numpy as np

    from yazses.config import MeetingConfig
    from yazses.meeting import participants, store
    from yazses.meeting.session import WavFileSink
    from yazses.voiceprint.embedding import Embedding

    class _Embedder:
        def embed(self, audio, sample_rate=16000):
            return Embedding(vector=np.array([1.0, 0.0], dtype="float32"))

    class _Cipher:
        def encrypt(self, data):
            return data

    cfg = MeetingConfig(
        output_dir=str(tmp_path / "meetings"),
        participants_dir=str(tmp_path / "participants"),
    )
    meeting = store.new_meeting(cfg, "m1")
    words = [{"speaker": "speaker_0", "start": 0.0, "end": 2.0, "text": "hello"}]
    (meeting / "transcript.json").write_text(json.dumps({
        "text": "hello", "language": "en", "diarized": True,
        "speakers": {"speaker_0": "Speaker 1"}, "words": words, "utterances": words,
    }), encoding="utf-8")
    sink = WavFileSink(meeting / "audio.wav", sample_rate=1000)
    sink.write(np.ones(2000, dtype="float32"))
    sink.close()

    caplog.set_level(logging.DEBUG, logger="yazses.meeting.participants")
    participants.enroll_participant(
        meeting, "speaker_0", SENTINEL.title(),
        embedder=_Embedder(), cipher=_Cipher(), config=cfg, sample_rate=1000,
    )
    _assert_only_at_debug(caplog)
