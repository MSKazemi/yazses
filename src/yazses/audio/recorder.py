from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from functools import partial
from typing import TYPE_CHECKING

import numpy as np

if TYPE_CHECKING:  # annotations only -- never imported at runtime by this block
    import sounddevice as sd

    from yazses.audio.resample import StreamResampler

log = logging.getLogger(__name__)


def _devices():
    """``audio.devices``, imported at first use.

    The daemon imports this module at start, and ``tests/test_base_weight_budget.py``
    holds how many modules a start may load.
    """
    from yazses.audio import devices

    return devices


def _sd():
    """Import sounddevice on first use, not at import time.

    `import sounddevice` calls `Pa_Initialize()` **during the import**, and on a host
    with no usable audio system that raises rather than returning an empty device list:

        sounddevice.PortAudioError: Error initializing PortAudio:
        Internal PortAudio error [PaErrorCode -9986]

    Because `core/daemon.py` imports this module at its own module scope, that made
    `import yazses.core.daemon` itself impossible there -- an unhandled traceback from a
    line nobody called, on a machine that may only ever have wanted `yazses transcribe`,
    which needs no microphone at all. Measured on a Windows Server 2022 host with no
    audio device: **45 test files could not even be collected**, which is a large part
    of why regressions keep reaching Windows unseen. A stopped Windows Audio service, an
    RDP session without audio redirection, a container and a CI runner all look the same
    way to PortAudio.

    `audio/devices.py` already imports it inside each function for this reason, which is
    why `yazses doctor` and `yazses audio devices` report the problem instead of dying of
    it. This is the same rule applied to the module that was the exception: the failure
    belongs to whoever asks to open a microphone, not to whoever imports the file.
    """
    import sounddevice as sd

    return sd

# Opening the mic can fail transiently when the audio server (PipeWire/Pulse)
# is briefly busy — e.g. another stream is being torn down. Retrying after a
# short pause recovers automatically instead of requiring a daemon restart.
#
# The pause is not free, and that is the part this used to get wrong. By the
# time `start()` is called the key is already down, the tray is already green
# and the earcon has already told an eyes-free user to speak. Whatever they say
# during the pause is gone: there is no buffer to recover it from, because the
# stream that would fill one is the stream that failed to open.
#
# Measured on a real machine (`daemon.log`, 2026-08-18→20): 12 failed opens in
# 149 bursts (8%), and *every one* recovered on the second attempt — only
# "attempt 1/3" ever appears. The server was busy for far less than the flat
# 300 ms this waited, so the wait was many times longer than the fault it was
# waiting out. The delays are front-loaded instead: the first retry is quick,
# and the second is sized so the cumulative budget stays at the previous 600 ms
# — nothing that used to recover on the third attempt now fails instead.
_OPEN_RETRY_DELAYS_S: tuple[float, ...] = (0.05, 0.55)
# Derived, so a change to one can never leave the other behind.
_OPEN_ATTEMPTS = len(_OPEN_RETRY_DELAYS_S) + 1

# A stream that has been open this long without one callback is stalled, not quiet: a
# working input delivers its first block within a fraction of this, even from a silent
# room. Shorter takes prove nothing -- a quick tap can end before the first block.
_STALL_AFTER_S = 1.0


def _ended_on_its_own(stream: object) -> bool:
    """Had PortAudio already stopped ``stream`` before we asked it to? Pure.

    `sounddevice` streams expose ``active`` as a real ``bool``; it goes False when the
    stream stops without ``stop()`` being called -- which is how a device that was
    unplugged or switched mid-recording looks from here. Only an explicit ``False``
    counts: an object without the attribute, or one whose ``active`` is not a bool
    (a test double), is treated as a normal stop, never as a lost device.
    """
    try:
        return getattr(stream, "active", True) is False
    except Exception:
        return False


def _close_quietly(stream: object) -> None:
    """Stop and close ``stream``, logging rather than raising (teardown must not crash)."""
    for name in ("stop", "close"):
        try:
            getattr(stream, name)()
        except Exception as exc:
            log.warning("Error during mic stream %s: %s", name, exc)
    _devices().release_portaudio(stream)


def _refresh_device_list() -> None:
    """Re-initialise PortAudio before the last open attempt, if nothing else is using it.

    A microphone unplugged and plugged back in is invisible to PortAudio's cached device
    list. With the device monitor off (`[audio] device_change_notify = false`) nothing
    else refreshes it, and every later recording failed until the daemon restarted.
    """
    try:
        _devices().reinit_portaudio(_sd())
    except Exception as exc:  # PortAudio will not even import; the open reports that
        log.debug("Could not refresh the audio device list: %s", exc)


class AudioRecorder:
    def __init__(
        self,
        sample_rate: int = 16000,
        max_seconds: int = 90,
        on_chunk: Callable[[np.ndarray], None] | None = None,
        accumulate: bool = True,
        device: str | int | None = None,
        on_cap: Callable[[], None] | None = None,
    ) -> None:
        self._sample_rate = sample_rate
        self._max_seconds = max_seconds
        self._on_chunk = on_chunk
        # Meeting mode streams chunks to disk via ``on_chunk`` and does not need the
        # in-memory buffer; ``accumulate=False`` keeps memory bounded over a long run
        # (hold-to-talk keeps the default ``True``). ``max_seconds=0`` disables the cap.
        self._accumulate = accumulate
        # Pinned input device: a name substring (``[audio] device``) resolved fresh at
        # each ``start()``, an explicit PortAudio index, or None to follow the OS
        # default. Mutable so the daemon's auto-heal can retarget a live recorder.
        self.device = device
        # Name of the device actually opened by the last ``start()`` — the daemon
        # records this as "last-good" when the clip yields usable audio.
        self.current_device_name: str | None = None
        # Set after the first ``on_chunk`` exception of a recording so it logs once.
        self._on_chunk_failed = False
        # The pinned name last reported as missing, so the fallback is warned once.
        self._missing_pin: str | None = None
        # True when the last ``stop()`` found the stream had already ended on its own --
        # the device was unplugged or switched mid-recording, so everything said after
        # that point is missing from the clip. Read it after ``stop()``; it is how a
        # caller tells a dead stream from a quiet microphone (both hand back little or
        # no audio). Reset by ``start()``.
        self.stream_interrupted = False
        # True once ``max_seconds`` has started dropping audio in the current recording:
        # everything said past the cap is missing from the clip. Set by the first
        # callback that would exceed the cap (which logs one warning per recording),
        # read after ``stop()`` like ``stream_interrupted``, and reset by ``start()``.
        self.truncated = False
        # Called once per recording, on the stream thread, when ``max_seconds`` starts
        # dropping audio (#1020). The recorder cannot close its own stream from inside
        # the callback (PortAudio forbids it, and a stream that stops itself looks like
        # a lost device to ``stop()``), so it tells its owner, which ends the recording
        # with ``stop()`` from another thread. Must not block. Without one, a recording
        # past the cap keeps the stream open and drops what arrives until ``stop()``.
        self._on_cap = on_cap
        # True when the last ``stop()`` found a stream that had been open for at least
        # ``_STALL_AFTER_S`` and never delivered a block: the device or the audio server
        # stalled. Read after ``stop()``, reset by ``start()``.
        self.stream_stalled = False
        self._callback_seen = False
        self._opened_at = 0.0
        # Set only while the open stream runs at another rate than ``sample_rate``.
        self._resampler: StreamResampler | None = None
        # (device, rate) pairs already announced, so each is logged at INFO once.
        self._announced_rates: set[tuple[str | None, int]] = set()
        self._chunks: list[np.ndarray] = []
        self._n_samples = 0
        self._stream: sd.InputStream | None = None
        # ``start()`` can run on one thread (the X11 hotkey's hold timer) while
        # ``stop()`` runs on another (the key-up). ``_lock`` guards the ``_stream``
        # hand-over and ``_stop_generation`` counts the ``stop()`` calls, so a ``start()``
        # that finishes opening the device after a ``stop()`` already ran can tell and
        # close what it opened instead of leaving a live microphone nobody owns.
        self._lock = threading.Lock()
        self._stop_generation = 0

    def _resolve_device(self) -> int | None:
        """Resolve ``self.device`` to a PortAudio index (or None = OS default)."""
        dev = self.device
        if isinstance(dev, int):
            return dev
        if not isinstance(dev, str) or not dev.strip():
            return None
        # Name substring: resolve against a fresh device list so a hotplug index
        # shift can't break the pin. No match → None → fall back to OS default.
        from yazses.audio.devices import list_input_devices, resolve_input_device

        index = resolve_input_device(dev, list_input_devices())
        if index is None and self._missing_pin != dev:
            # Recording from another microphone than the pinned one looks like a quiet
            # or dead mic from the outside, so name the reason.
            log.warning(
                "Pinned input device %r was not found; recording from the OS default "
                "input instead. List the inputs with: yazses audio devices",
                dev,
            )
        self._missing_pin = dev if index is None else None
        return index

    def _opened_device_name(self, index: int | None) -> str | None:
        """Best-effort name of the device at ``index`` (or the OS default)."""
        try:
            from yazses.audio.devices import current_default_input_name

            if index is None:
                return current_default_input_name()
            info = _sd().query_devices(index)
            return str(info.get("name")) if info else None
        except Exception:
            return None

    def _open_stream(
        self, device_index: int | None, rate: int
    ) -> tuple[sd.InputStream, StreamResampler | None]:
        """Open (not start) an input stream at ``rate``, resampling if that is needed."""
        resampler = None
        callback: Callable[..., None] = self._callback
        if rate != self._sample_rate:
            # Bound to this stream, so a late callback of an older one cannot reach it.
            from yazses.audio.resample import StreamResampler

            resampler = StreamResampler(rate, self._sample_rate)
            callback = partial(self._resampled_callback, resampler)
        stream = _sd().InputStream(
            samplerate=rate,
            channels=1,
            dtype="float32",
            callback=callback,
            device=device_index,
        )
        return stream, resampler

    def start(self) -> None:
        with self._lock:
            generation = self._stop_generation
            # A stream still held here would be orphaned by the new one (a second
            # ``start()`` with no ``stop()`` between): close it rather than leak it.
            previous, self._stream = self._stream, None
        if previous is not None:
            _close_quietly(previous)
        # Reset only once the old stream is closed: its callback would otherwise append
        # to the new recording.
        self._chunks = []
        self._n_samples = 0
        self._on_chunk_failed = False
        self.truncated = False
        self.stream_interrupted = False
        self.stream_stalled = False
        self._callback_seen = False
        last_exc: Exception | None = None
        for attempt in range(1, _OPEN_ATTEMPTS + 1):
            if attempt == _OPEN_ATTEMPTS:
                _refresh_device_list()
            stream: sd.InputStream | None = None
            try:
                # Held across resolve and open: the device monitor re-initialises
                # PortAudio from another thread, which would shift the index or close
                # the stream between these lines.
                with _devices().portaudio_lock():
                    device_index = self._resolve_device()
                    (stream, resampler), rate = _devices().open_at_supported_rate(
                        partial(self._open_stream, device_index),
                        self._sample_rate,
                        partial(self._query_input, device_index),
                    )
                    stream.start()
                    _devices().hold_portaudio(stream)
            except Exception as exc:  # PortAudioError and friends
                last_exc = exc
                if stream is not None:
                    # Opened but would not start: the handle still holds the device,
                    # which can make the retry fail with "device busy".
                    try:
                        stream.close()
                    except Exception as close_exc:
                        log.debug("Closing the unstarted mic stream failed: %s", close_exc)
                pause = (
                    _OPEN_RETRY_DELAYS_S[attempt - 1]
                    if attempt <= len(_OPEN_RETRY_DELAYS_S)
                    else 0.0
                )
                # Name the cost. "Microphone open failed … (attempt 1/3)" alone reads
                # as a hiccup that was recovered, which is how 12 real occurrences went
                # unexamined: the retry was documented, the dropped speech never was.
                log.warning(
                    "Microphone open failed (attempt %d/%d): %s%s",
                    attempt,
                    _OPEN_ATTEMPTS,
                    exc,
                    f" — retrying in {round(pause * 1000)} ms; anything said during "
                    "that pause is not captured." if pause else "",
                )
                if pause:
                    time.sleep(pause)
                continue
            with self._lock:
                aborted = self._stop_generation != generation
                superseded = None
                if not aborted:
                    superseded, self._stream = self._stream, stream
                    self._resampler = resampler
                    self._opened_at = time.monotonic()
            if superseded is not None:
                _close_quietly(superseded)
            if aborted:
                # ``stop()`` ran while the device was opening (the key was released
                # during the open). Nobody will call ``stop()`` again for this stream,
                # so it is ours to close; otherwise the microphone stays open.
                log.info("Recording was stopped while the microphone was opening; closing it.")
                _close_quietly(stream)
                with self._lock:
                    if self._stream is None:
                        # Callbacks that fired before the close must not become a stale clip.
                        self._chunks = []
                        self._n_samples = 0
                return
            self.current_device_name = self._opened_device_name(device_index)
            log.debug("Audio recording started (device=%s)", self.current_device_name)
            if rate != self._sample_rate:
                self._announce_rate(rate)
            return
        raise RuntimeError(
            f"Could not open microphone after {_OPEN_ATTEMPTS} attempts: {last_exc}"
        ) from last_exc

    def _query_input(self, index: int | None) -> object:
        return _sd().query_devices(index, "input")

    def _announce_rate(self, rate: int) -> None:
        key = (self.current_device_name, rate)
        level = logging.DEBUG if key in self._announced_rates else logging.INFO
        self._announced_rates.add(key)
        log.log(
            level,
            "Input device %r does not accept %d Hz; capturing at %d Hz and resampling.",
            self.current_device_name,
            self._sample_rate,
            rate,
        )

    def _resampled_callback(
        self,
        resampler: StreamResampler,
        indata: np.ndarray,
        frames: int,
        time_info: object,
        status: sd.CallbackFlags,
    ) -> None:
        """Convert a block captured at the device's rate, then treat it like any other."""
        self._callback_seen = True
        block = resampler.process(indata)
        if not block.size:  # too little input yet for one output sample
            if status:
                log.warning("Audio callback status: %s", status)
            return
        self._callback(block.reshape(-1, 1), block.size, time_info, status)

    def _callback(
        self,
        indata: np.ndarray,
        frames: int,
        time_info: object,
        status: sd.CallbackFlags,
    ) -> None:
        self._callback_seen = True
        if status:
            log.warning("Audio callback status: %s", status)
        if self._max_seconds and (self._n_samples + frames) > self._max_seconds * self._sample_rate:
            if not self.truncated:
                # The cap used to drop audio with no trace at all: the take simply
                # stopped growing while the user kept talking. Say so once per
                # recording, naming the cap and what was kept.
                self.truncated = True
                log.warning(
                    "Recording reached the %d s cap (max_seconds); %.2f s were captured "
                    "and anything said after that is not recorded.",
                    self._max_seconds,
                    self._n_samples / self._sample_rate,
                )
                if self._on_cap is not None:
                    try:
                        self._on_cap()
                    except Exception:
                        # Same reason as ``on_chunk`` below: an exception escaping the
                        # callback aborts the stream, which ``stop()`` reads as a lost
                        # device and discards the take.
                        log.warning("on_cap consumer raised", exc_info=True)
            return
        self._n_samples += frames
        chunk = indata.copy().flatten()
        if self._accumulate:
            self._chunks.append(chunk)
        if self._on_chunk is not None:
            try:
                self._on_chunk(chunk)
            except Exception:
                # PortAudio's callback is registered with ``error=paAbort``: an exception
                # escaping here aborts the stream and the take dies mid-recording, which
                # ``stop()`` would then report as a lost input device. The chunk is already
                # retained above, so a consumer bug costs only its own processing.
                if not self._on_chunk_failed:
                    self._on_chunk_failed = True  # once per recording, not per chunk
                    log.warning(
                        "on_chunk consumer raised; recording continues "
                        "(further errors this take are not logged)",
                        exc_info=True,
                    )

    @property
    def has_clip(self) -> bool:
        """True while recording, or while a clip is held that ``stop()`` has not handed over."""
        return self._stream is not None or bool(self._chunks)

    def _flush_resampler(self, resampler: StreamResampler) -> None:
        """Keep the last milliseconds the resampling filter was still holding back.

        Only for the buffered clip: ``on_chunk`` is a stream-thread callback and is not
        called from the thread that stops the recording.
        """
        if not self._accumulate or self.truncated:
            return
        tail = resampler.flush()
        if self._max_seconds:
            tail = tail[: max(0, self._max_seconds * self._sample_rate - self._n_samples)]
        if tail.size:
            self._chunks.append(tail)
            self._n_samples += tail.size

    def close_stream(self) -> None:
        """Close the microphone but keep the clip for a later ``stop()`` (#1020).

        For a recording that has to end before its owner can use what it captured: the
        daemon closes a hold-to-talk stream at ``max_seconds`` but types the clip only on
        the key-up, so the text never lands while the hotkey is still held.
        ``stream_interrupted`` and ``stream_stalled`` are set here, as ``stop()`` would
        set them, and the later ``stop()`` keeps them.
        """
        self._close_open_stream()

    def _close_open_stream(self) -> None:
        """Stop and close the open stream, if any, and record how it ended."""
        with self._lock:
            self._stop_generation += 1
            stream, self._stream = self._stream, None
            resampler, self._resampler = self._resampler, None
        if stream is None:
            # Nothing to close. What an earlier close found (``close_stream()``, then this
            # ``stop()``) still describes the clip that is about to be handed over.
            return
        open_s = time.monotonic() - self._opened_at
        interrupted = _ended_on_its_own(stream)
        stalled = not interrupted and not self._callback_seen and open_s >= _STALL_AFTER_S
        if stalled:
            log.warning(
                "Microphone stream stalled: it was open for %.1f s and delivered no "
                "audio at all.",
                open_s,
            )
        if interrupted:
            log.warning(
                "Microphone stream ended before recording was stopped (input device "
                "removed or switched mid-recording?); %.2f s were captured and "
                "anything said after that is missing.",
                self._n_samples / self._sample_rate,
            )
        # stop() and close() are separate on purpose. A stream whose device vanished
        # mid-recording is the one most likely to make stop() raise, and when both
        # sat in one `try` that skipped close(): the PortAudio handle leaked on
        # exactly the path that most needs a clean slate for the next start().
        try:
            stream.stop()
        except Exception as exc:  # never let teardown crash the pipeline
            log.warning("Error stopping mic stream: %s", exc)
        try:
            stream.close()
        except Exception as exc:
            log.warning("Error closing mic stream: %s", exc)
        _devices().release_portaudio(stream)
        if resampler is not None:
            self._flush_resampler(resampler)
        self.stream_interrupted = interrupted
        self.stream_stalled = stalled

    def stop(self) -> np.ndarray:
        self._close_open_stream()
        # Hand the clip over once, under the lock, so two stop() calls racing each other
        # (a release and a cap, #1020) cannot both get it. A second stop() with no start()
        # between them must not return the previous dictation either: a stray
        # hold-release once had it typed again.
        with self._lock:
            chunks, self._chunks = self._chunks, []
            self._n_samples = 0
        if not chunks:
            return np.array([], dtype="float32")
        audio = np.concatenate(chunks)
        log.debug("Audio captured: %.2f seconds", len(audio) / self._sample_rate)
        return audio
