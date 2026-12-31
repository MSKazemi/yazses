"""Routes into command mode other than the command key silence its "not set" warning."""
from __future__ import annotations

import pytest

from yazses.config import Config
from yazses.system.command_routes import other_command_routes
from yazses.system.features import enable_caveat


def _cfg(**sections) -> Config:
    cfg = Config()
    for name, values in sections.items():
        for key, value in values.items():
            setattr(getattr(cfg, name), key, value)
    return cfg


def test_a_default_config_has_no_other_route():
    assert other_command_routes(Config()) == []


@pytest.mark.parametrize("sections", [
    {"emg": {"device_port": "/dev/ttyUSB0"}},
    {"emg": {"ble_address": "AA:BB:CC:DD:EE:FF"}},
    {"facegesture": {"enabled": True, "mode": "command"}},
    {"facegesture": {"enabled": True,
                     "switches": [{"gesture": "brow_raise", "intent": "hold_to_command"}]}},
    {"biosignal": {"enabled": True, "source": "synthetic"}},
    {"whispermode": {"enabled": True}},
])
def test_a_configured_route_silences_the_warning(sections):
    cfg = _cfg(**sections)
    assert other_command_routes(cfg)
    assert enable_caveat("spelling", cfg) is None


@pytest.mark.parametrize("sections", [
    {"emg": {"device_port": "/dev/ttyUSB0", "mode": "full_text"}},
    {"emg": {"device_port": "/dev/ttyUSB0"}, "modality": {"enabled": True, "preset": "voice-only"}},
    # The router counts only a serial band (or a biosignal one) as `emg`.
    {"emg": {"ble_address": "AA:BB:CC:DD:EE:FF"}, "modality": {"enabled": True}},
    {"facegesture": {"mode": "command"}},
    {"facegesture": {"enabled": True, "mode": "full_text"}},
    {"biosignal": {"enabled": True}},
    {"biosignal": {"source": "synthetic"}},
    {"biosignal": {"enabled": True, "source": "synthetic", "emg": False}},
    {"biosignal": {"enabled": True, "source": "synthetic", "mode_map": {"on": "full_text"}}},
    {"whispermode": {"enabled": True, "command_channel": False}},
])
def test_an_inactive_route_keeps_the_warning(sections):
    cfg = _cfg(**sections)
    assert other_command_routes(cfg) == []
    assert "command_key is not set" in (enable_caveat("spelling", cfg) or "")
