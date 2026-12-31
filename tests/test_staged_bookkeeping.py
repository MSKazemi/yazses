"""Staged mode: untyped text is not recorded as typed, and no burst is lost."""

from __future__ import annotations

import threading

import pytest

from tests.test_staged_streaming_interaction import _daemon
from yazses.commands.grammar import classify
from yazses.ipc.protocol import Request
from yazses.staged.buffer import StagedBuffer


def _staged_daemon(mocker, text: str = "hello world"):
    d = _daemon(mocker, staged=True, text=text)
    d._config.staged.spoken_commit = True
    d._injector.reset_mock()  # drop the live partial `_daemon` seeds
    d._stream_injector = None
    d._config.streaming.enabled = False
    d._edit_watcher = mocker.MagicMock()
    return d


def _recorded(d) -> dict:
    return d._corpus.write.call_args.args[0]


@pytest.mark.parametrize(
    "text", ["hello world", "take that back", "discard that", "commit that"]
)
def test_an_utterance_that_types_nothing_is_not_recorded_as_typed(mocker, text):
    d = _staged_daemon(mocker, text)
    d._on_hold_end()
    d._injector.inject.assert_not_called()
    assert _recorded(d)["injected"] is False
    d._edit_watcher.watch.assert_not_called()


def test_a_delivered_spoken_commit_is_recorded_as_typed(mocker):
    d = _staged_daemon(mocker, "commit that")
    d._staged.stage("buffered words")
    d._on_hold_end()
    assert _recorded(d)["injected"] is True
    d._edit_watcher.watch.assert_called_once()


def test_an_undelivered_spoken_commit_is_not_recorded_as_typed(mocker):
    d = _staged_daemon(mocker, "commit that")
    d._injector.inject.side_effect = RuntimeError("no ydotool")
    d._staged.stage("buffered words")
    d._on_hold_end()
    assert d._staged.chunks == ["buffered words"]
    assert _recorded(d)["injected"] is False
    d._edit_watcher.watch.assert_not_called()


def test_a_held_command_is_not_recorded_as_typed(mocker):
    d = _staged_daemon(mocker)
    d._staged.stage("pending")
    event: dict = {"injected": True}
    assert d._hold_while_staged(classify("press enter"), event)
    assert event["injected"] is False


class _PausingList(list):
    """Stalls the first ``clear()`` so another thread can try to stage in the gap."""

    def __init__(self, *items: str) -> None:
        super().__init__(items)
        self.clearing = threading.Event()
        self.staged = threading.Event()

    def __eq__(self, other: object) -> bool:
        return list.__eq__(self, other)

    __hash__ = None  # type: ignore[assignment]  # a list is unhashable

    def clear(self) -> None:
        self.clearing.set()
        self.staged.wait(0.5)  # times out when stage() is correctly locked out
        super().clear()


def test_a_burst_staged_during_a_commit_is_not_lost():
    chunks = _PausingList("first")
    buffer = StagedBuffer(chunks=chunks)

    def _stage() -> None:
        chunks.clearing.wait(5)
        buffer.stage("second")
        chunks.staged.set()

    other = threading.Thread(target=_stage)
    other.start()
    result = buffer.commit()
    other.join(5)

    assert result.chunks == ("first",)
    assert list(buffer.chunks) == ["second"]


def test_a_refused_cli_commit_puts_back_what_it_took(mocker):
    d = _staged_daemon(mocker)
    d._injector.inject.side_effect = RuntimeError("no ydotool")
    d._staged.stage("one")
    d._staged.stage("two")
    d._handle_staged(Request(method="staged", params={"action": "commit"}, id=1))
    assert d._staged.chunks == ["one", "two"]
