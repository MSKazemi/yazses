"""A commit or a final decode that fails must not take the dictated text with it (#796).

Injected fakes only: fake recorder, fake stream engine, mock injector.
"""

from __future__ import annotations

import numpy as np
import pytest

from yazses.config import Config
from yazses.core.daemon import Daemon
from yazses.inject.streaming import StreamingInjector
from yazses.platform import get_platform
from yazses.stt.streaming import StreamingEngine

PARTIAL = "hello "


class _Rec:
    has_clip = True
    stream_interrupted = False
    device = None

    def stop(self):
        t = np.arange(16000) / 16000
        return (0.3 * np.sin(2 * np.pi * 220 * t)).astype("float32")


def _daemon(mocker, *, staged: bool = True):
    cfg = Config()
    cfg.streaming.enabled = False
    cfg.staged.enabled = staged
    cfg.staged.spoken_commit = True
    d = Daemon(config=cfg, platform=get_platform())
    d._recorder = _Rec()
    d._engine = mocker.MagicMock()
    d._engine.transcribe.return_value = "commit that"
    d._injector = mocker.MagicMock(name="injector")
    d._padding_buffer = None
    d._corpus = mocker.MagicMock()
    d._notify_mic = mocker.MagicMock()
    d._notify_staged = mocker.MagicMock()
    d._report_failure = mocker.MagicMock()
    d._maybe_retune_threshold = mocker.MagicMock()
    d._recheck_input_block = mocker.MagicMock()
    d._staged.stage("first burst")
    d._staged.stage("second burst")
    return d


KEPT = ["first burst", "second burst"]


def test_a_successful_spoken_commit_empties_the_buffer(mocker):
    d = _daemon(mocker)
    d._on_hold_end()
    d._injector.inject.assert_called_once()
    assert d._staged.chunks == []


def test_a_failed_injection_keeps_the_staged_bursts(mocker):
    d = _daemon(mocker)
    d._injector.inject.side_effect = RuntimeError("ydotool is not running")
    d._on_hold_end()
    assert d._staged.chunks == KEPT


def test_a_field_that_refuses_dictation_keeps_the_staged_bursts(mocker):
    d = _daemon(mocker)
    d._config.fieldaware.enabled = True
    d._fieldaware_shape = mocker.MagicMock(return_value=None)
    d._on_hold_end()
    d._injector.inject.assert_not_called()
    assert d._staged.chunks == KEPT


@pytest.mark.parametrize(("copied", "kept"), [(False, KEPT), (True, [])])
def test_no_text_target_keeps_the_bursts_only_if_the_clipboard_failed(mocker, copied, kept):
    mocker.patch("yazses.system.clipboard.set_clipboard", return_value=copied)
    d = _daemon(mocker)
    d._config.injection.target_guard = "clipboard"
    d._state.target_ok = False
    d._state.target_block = None
    d._on_hold_end()
    d._injector.inject.assert_not_called()
    assert d._staged.chunks == kept


# ---- the streaming final decode ---------------------------------------------


def test_commit_raises_when_the_final_decode_fails(mocker):
    decoder = mocker.MagicMock()
    decoder.decode_window.side_effect = RuntimeError("decoder broke")
    engine = StreamingEngine(decoder)
    engine.push(np.zeros(16000, dtype="float32"))
    with pytest.raises(RuntimeError, match="decoder broke"):
        engine.commit()


def _streaming_daemon(mocker, *, staged: bool):
    d = _daemon(mocker, staged=staged)
    d._config.streaming.enabled = True
    d._stream_engine = mocker.MagicMock()
    d._stream_engine.commit.side_effect = RuntimeError("decoder broke")
    si = StreamingInjector(d._injector)
    si.inject_partial(PARTIAL)
    d._stream_injector = si
    d._note_silent_discard = mocker.MagicMock()
    return d


def test_a_failed_final_decode_leaves_the_partials_and_is_reported(mocker):
    d = _streaming_daemon(mocker, staged=False)
    d._on_hold_end()
    d._injector.inject_backspaces.assert_not_called()
    d._report_failure.assert_called_once()
    d._note_silent_discard.assert_not_called()


def test_a_failed_final_decode_in_staged_mode_still_removes_the_partials(mocker):
    d = _streaming_daemon(mocker, staged=True)
    d._on_hold_end()
    d._injector.inject_backspaces.assert_called_once_with(len(PARTIAL))
    assert d._staged.chunks == KEPT
