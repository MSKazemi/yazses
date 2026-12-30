"""`streaming_disable` during a hold must not type the text twice."""

from __future__ import annotations

import numpy as np

from yazses.config import Config
from yazses.core.daemon import Daemon
from yazses.ipc.protocol import Request
from yazses.platform import get_platform


class _Rec:
    def start(self):
        pass

    def stop(self):
        return np.full(16000, 0.5, dtype="float32")


def test_disabling_streaming_mid_hold_still_commits_over_the_partials(mocker, sandbox_paths):
    cfg = Config()
    cfg.filters.disfluency.enabled = False
    cfg.commands.enabled = False
    cfg.streaming.enabled = True
    d = Daemon(config=cfg, platform=get_platform())
    d._recorder, d._engine, d._padding_buffer = _Rec(), mocker.MagicMock(), None
    d._injector = mocker.MagicMock()
    d._earcon = mocker.MagicMock()
    d._stream_engine = mocker.MagicMock()
    d._stream_engine.commit.return_value = "hello world"
    d._stream_engine.get_partial.return_value = None
    stream_injector = mocker.patch("yazses.core.daemon.StreamingInjector").return_value
    d._state.ready = True

    d._on_hold_start(0)
    d._handle_streaming_disable(Request(method="streaming_disable", params={}, id=1))
    d._on_hold_end()

    stream_injector.commit.assert_called_once()
    d._injector.inject.assert_not_called()
