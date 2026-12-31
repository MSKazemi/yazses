"""A hold or a half-heard hum must not outlive the input that started it."""
from __future__ import annotations

import asyncio
import sys
import types

from yazses.morsevox.mode import ModeConfig, MorseMode
from yazses.platform.emg import backend as serial_mod
from yazses.platform.emg.ble_backend import BLEEMGBackend


class _SerialError(OSError):
    pass


def _serial_that_reads(monkeypatch, *steps):
    """Fake pyserial: ``readline`` plays ``steps`` (bytes, or a callable)."""
    queue = list(steps)

    class _Port:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def readline(self):
            step = queue.pop(0)
            return step() if callable(step) else step

    fake = types.SimpleNamespace(Serial=_Port, SerialException=_SerialError)
    monkeypatch.setattr(serial_mod, "serial", fake)
    monkeypatch.setattr(serial_mod, "_SERIAL_AVAILABLE", True)


def _unplugged():
    raise _SerialError("device disconnected")


def test_serial_device_lost_during_a_hold_ends_it(monkeypatch):
    _serial_that_reads(monkeypatch, b"HOLD_START\n", _unplugged)
    events: list[str] = []
    serial_mod.EMGBackend(
        "/dev/fake",
        on_hold_start=lambda n: events.append("start"),
        on_hold_end=lambda: events.append("end"),
    ).run()
    assert events == ["start", "end"]


def test_serial_stop_during_a_hold_does_not_end_it(monkeypatch):
    events: list[str] = []
    backend = serial_mod.EMGBackend(
        "/dev/fake",
        on_hold_start=lambda n: events.append("start"),
        on_hold_end=lambda: events.append("end"),
    )

    def _stop():
        backend.stop()
        return b""

    _serial_that_reads(monkeypatch, b"HOLD_START\n", _stop)
    backend.run()
    assert events == ["start"]


def test_ble_link_lost_during_a_hold_ends_it(monkeypatch):
    class _Client:
        is_connected = True

        def __init__(self, address):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def start_notify(self, uuid, handler):
            handler(None, bytearray(b"HOLD_START\n"))
            self.is_connected = False

        async def stop_notify(self, uuid):
            raise AssertionError("not called on a dropped link")

    monkeypatch.setitem(sys.modules, "bleak", types.SimpleNamespace(BleakClient=_Client))
    events: list[str] = []
    backend = BLEEMGBackend(
        "AA:BB",
        on_hold_start=lambda n: events.append("start"),
        on_hold_end=lambda: events.append("end"),
    )
    asyncio.run(backend._run_async())
    assert events == ["start", "end"]


def test_stopping_forgets_a_half_heard_entry_hum():
    mode = MorseMode(ModeConfig(on_level=0.1, off_level=0.06, entry_hum_ms=1000.0,
                                min_hum_samples=5))
    for t in range(0, 600, 20):
        assert mode.push(float(t), 0.5).entered is None
    mode.exit(600.0)  # the stream closes (pause, device re-scan)
    # Much later, a sound far shorter than the entry hum.
    for t in range(60_000, 60_200, 20):
        assert mode.push(float(t), 0.5).entered is None
