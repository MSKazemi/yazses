"""A level measured on the default input must not pass for the pinned microphone's."""
from __future__ import annotations

import logging
import sys
import types

import numpy as np

from yazses.audio import devices
from yazses.system import miclevel


def test_a_missing_pinned_microphone_is_named(monkeypatch, caplog):
    fake = types.SimpleNamespace(
        rec=lambda frames, **_kw: np.zeros((frames, 1), dtype="float32"),
        wait=lambda: None,
        query_devices=lambda *_a: {},
    )
    monkeypatch.setitem(sys.modules, "sounddevice", fake)
    monkeypatch.setattr(devices, "list_input_devices", lambda: [])
    with caplog.at_level(logging.WARNING, logger=miclevel.__name__):
        miclevel.record(0.1, device="USB Podcast Mic")
    assert "'USB Podcast Mic' was not found" in caplog.text
