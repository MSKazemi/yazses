"""With `[stt] language` empty, the filter uses the language Whisper detected."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from tests.decoder_stack import needs_faster_whisper
from yazses.core.daemon import Daemon


def _spoken(configured: str, detected: object, task: str | None = None) -> str:
    daemon = SimpleNamespace(_config=SimpleNamespace(stt=SimpleNamespace(language=configured)))
    return Daemon._spoken_language(daemon, SimpleNamespace(last_language=detected), task)


@pytest.mark.parametrize(
    ("configured", "detected", "task", "expected"),
    [
        ("", "de", None, "de"),
        ("auto", "de", None, "de"),
        ("en", "de", None, "en"),
        ("de-DE", "", None, "de"),
        ("", None, None, ""),
        ("", "de", "translate", "en"),
    ],
)
def test_spoken_language(configured, detected, task, expected):
    assert _spoken(configured, detected, task) == expected


@needs_faster_whisper
def test_engine_records_the_detected_language():
    import numpy as np

    from yazses.stt.faster_whisper import FasterWhisperEngine

    engine = FasterWhisperEngine.__new__(FasterWhisperEngine)
    engine._language, engine._beam_size = "", 0
    engine._model = SimpleNamespace(
        transcribe=lambda audio, **kw: ([], SimpleNamespace(language="de"))
    )
    engine.transcribe(np.zeros(16, dtype="float32"))
    assert engine.last_language == "de"
