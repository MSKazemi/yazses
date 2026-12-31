"""Own-capture gaze must judge the present, not a frame queued since the last read."""
from __future__ import annotations

import threading
from collections import deque

import pytest

from yazses.gaze.l2cs import L2csGazeBackend
from yazses.gaze.mediapipe_backend import MediapipeGazeBackend


class Clock:
    now = 100.0

    def __call__(self) -> float:
        return self.now


class QueueingCamera:
    """A driver with four buffers: it stops filling when full and hands out the oldest."""

    def __init__(self, clock: Clock) -> None:
        self.clock = clock
        self.looking_at = "left"
        self.queue: deque[str] = deque()
        self.grabbed = 0

    def fill(self) -> None:
        while len(self.queue) < 4:
            self.queue.append(self.looking_at)

    def _next(self) -> str:
        self.grabbed += 1
        if self.queue:
            return self.queue.popleft()
        self.clock.now += 0.033  # waits for the camera
        return self.looking_at

    def grab(self) -> bool:
        self._next()
        return True

    def read(self):
        return True, self._next()


def _backend(cls):
    clock = Clock()
    camera = QueueingCamera(clock)
    backend = cls.__new__(cls)  # no model, no device
    backend._camera_lock = threading.RLock()
    backend._camera_off = False
    backend._camera_failure = ""
    backend._camera_index = 0
    backend._cap = camera
    backend._clock = clock
    backend._read_at = clock.now
    return backend, camera, clock


@pytest.mark.parametrize("cls", [MediapipeGazeBackend, L2csGazeBackend])
def test_a_read_after_a_pause_shows_the_present(cls):
    backend, camera, clock = _backend(cls)
    assert backend._read_frame() == "left"
    camera.fill()  # queued right after the first hold
    camera.looking_at = "right"
    clock.now += 30.0
    assert backend._read_frame() == "right"


@pytest.mark.parametrize("cls", [MediapipeGazeBackend, L2csGazeBackend])
def test_back_to_back_reads_drop_no_frames(cls):
    backend, camera, clock = _backend(cls)
    for _ in range(3):
        backend._read_frame()
    assert camera.grabbed == 3


@pytest.mark.parametrize("cls", [MediapipeGazeBackend, L2csGazeBackend])
def test_a_driver_that_queues_nothing_costs_one_frame(cls):
    backend, camera, clock = _backend(cls)
    clock.now += 30.0
    backend._read_frame()
    assert camera.grabbed == 2
