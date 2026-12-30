"""Audio input-device enumeration and name-based resolution.

The recorder normally follows PortAudio's *current default* input device (opening
``sd.InputStream`` with no ``device=``). That silently breaks when the OS re-picks a
different default — e.g. plugging in a USB-C monitor that exposes an audio endpoint —
because capture switches to a wrong/quiet source and every clip is gated as silence.

This module lets a mic be pinned by **name substring** (``[audio] device``) and resolved
freshly at each recording, so a hotplug that shifts device *indices* can't break the pin.
The pure functions take an injected device list so tests never touch real hardware.
"""
from __future__ import annotations

import logging
import threading
import weakref
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import TypeVar

log = logging.getLogger(__name__)

_T = TypeVar("_T")

# Re-initialising PortAudio closes every open stream in the process and invalidates the
# handles Python still holds, and an open attempted while it is down fails. The device
# monitor re-initialises every few seconds from its own thread, so "is anything using
# PortAudio?" has to be answered under the same lock that opening a stream takes: asking
# the daemon for its state first and re-initialising afterwards leaves a gap in which a
# hold-to-talk press, the re-calibrate recording or a spoken read-back can start.
_PA_LOCK = threading.RLock()
#: What is using PortAudio right now: open streams and playback/recording markers. Weak,
#: so an object dropped without being released cannot block re-initialisation for ever.
_PA_USERS: weakref.WeakSet[object] = weakref.WeakSet()
#: Set while the last re-initialisation failed, so the warning is logged once per outage.
_reinit_failed = False


class _Use:
    """Marker for a PortAudio use that has no stream object of its own to register."""


def portaudio_lock() -> threading.RLock:
    """The lock to hold while opening a stream, so no re-initialisation runs under it."""
    return _PA_LOCK


def hold_portaudio(user: object) -> None:
    """Register ``user`` (normally an open stream): no re-initialisation until released."""
    with _PA_LOCK:
        try:
            _PA_USERS.add(user)
        except TypeError:  # unhashable or not weak-referenceable: nothing to track
            log.debug("Cannot track a %s as a PortAudio user", type(user).__name__)


def release_portaudio(user: object) -> None:
    """Release what :func:`hold_portaudio` registered. Safe to call for anything.

    Takes no lock: closing a stream must never wait on another thread's open (shutdown
    stops streams), and a release racing a re-initialisation only makes that one skip.
    """
    try:
        _PA_USERS.discard(user)
    except TypeError:  # not weak-referenceable, so it was never registered
        pass


@contextmanager
def portaudio_in_use() -> Iterator[None]:
    """Keep PortAudio initialised for the duration of a playback or one-shot recording."""
    use = _Use()
    hold_portaudio(use)
    try:
        yield
    finally:
        release_portaudio(use)


@dataclass(frozen=True)
class InputDevice:
    """One capture-capable audio device."""

    index: int
    name: str
    channels: int
    is_default: bool = False


def _default_input_index() -> int | None:
    """PortAudio's current default *input* device index, or None. Best-effort."""
    try:
        import sounddevice as sd

        dev = sd.default.device
        # sd.default.device is (input_idx, output_idx); -1 means "unset". It is an
        # ``_InputOutputPair`` -- indexable but neither a list nor a tuple -- so test for
        # indexing, not for a sequence type: ``int(pair)`` raised and made this always None.
        indexable = hasattr(dev, "__getitem__") and not isinstance(dev, (str, bytes))
        idx = dev[0] if indexable else dev
        idx = int(idx)
        return idx if idx >= 0 else None
    except Exception:  # pragma: no cover - depends on the audio backend
        return None


def list_input_devices(
    query=None, default_index: int | None = None, default_name: str | None = None
) -> list[InputDevice]:
    """Return every capture-capable device.

    ``query`` defaults to ``sd.query_devices`` and must return the full PortAudio
    device list (a sequence of dicts). The OS default input is marked by ``default_index``
    when available, else by ``default_name`` (some ALSA setups leave the index unset but
    expose a named ``"default"`` device). Both default hints are read from PortAudio when
    omitted; all three are injectable so tests run without an audio backend.
    """
    if query is None:
        import sounddevice as sd

        query = sd.query_devices
    # A caller-supplied hint of either kind is used as given: PortAudio is consulted
    # only when neither was passed.
    if default_index is None and default_name is None:
        default_index = _default_input_index()
        if default_index is None:
            default_name = current_default_input_name()

    try:
        raw = query()
    except Exception as exc:  # pragma: no cover - hardware/backend dependent
        log.debug("query_devices failed: %s", exc)
        return []

    dname = (default_name or "").strip().lower()
    devices: list[InputDevice] = []
    for idx, info in enumerate(raw):
        # PortAudio indexes devices by their position in the full list; that index
        # is what ``sd.InputStream(device=...)`` expects, so preserve it.
        if int(info.get("max_input_channels", 0)) > 0:
            name = str(info.get("name", f"device {idx}"))
            is_default = (idx == default_index) or (
                default_index is None and bool(dname) and name.lower() == dname
            )
            devices.append(
                InputDevice(
                    index=idx,
                    name=name,
                    channels=int(info.get("max_input_channels", 0)),
                    is_default=is_default,
                )
            )
    return devices


def default_input_name(devices: list[InputDevice]) -> str | None:
    """Name of the default input device among ``devices``, or None."""
    for dev in devices:
        if dev.is_default:
            return dev.name
    return None


def current_default_input_name() -> str | None:
    """The OS default input device's name *right now*, or None. Best-effort.

    Used by the device-change monitor. Reads live state from PortAudio rather than a
    cached list, so it reflects a default that flipped since the daemon started.
    """
    try:
        import sounddevice as sd

        info = sd.query_devices(kind="input")
    except Exception:  # pragma: no cover - hardware/backend dependent
        return None
    if not info:
        return None
    name = info.get("name") if isinstance(info, dict) else None
    return str(name) if name else None


def match_input_devices(name: str, devices: list[InputDevice]) -> list[InputDevice]:
    """Every device ``name`` selects, in the order :func:`resolve_input_device` sees them.

    Split out from the resolver so that "which device is this?" and "is that the only
    one?" are answered by the same code. The daemon only ever needs the first match, but
    `yazses audio use` has to be able to say *how many* there are: a name matching more
    than one device resolves by PortAudio enumeration order, which is precisely what a
    hotplug or a reboot reshuffles — so an ambiguous pin keeps the failure mode that
    pinning exists to remove, while looking like it fixed it.

    Case-insensitive, exact matches first. An exact match is never ambiguous with the
    substrings it happens to sit inside (``default`` inside ``sysdefault``).
    """
    needle = (name or "").strip().lower()
    if not needle:
        return []
    exact = [d for d in devices if d.name.lower() == needle]
    if exact:
        return exact
    return [d for d in devices if needle in d.name.lower()]


def resolve_input_device(name: str, devices: list[InputDevice]) -> int | None:
    """Resolve a pinned device ``name`` to a PortAudio index against ``devices``.

    Matching is case-insensitive: an exact name wins, otherwise the first
    substring match (in device order). Returns ``None`` when ``name`` is blank or
    nothing matches — the caller then falls back to the OS default device.
    """
    matches = match_input_devices(name, devices)
    return matches[0].index if matches else None


def reinit_portaudio(sd=None) -> bool:
    """Re-initialise PortAudio so hotplugged devices become visible.

    ``sd.query_devices`` caches the device list at initialisation, so a mic added
    after the daemon started is otherwise invisible. Terminating and re-initialising
    refreshes it. Does nothing while anything holds PortAudio (:func:`hold_portaudio`,
    :func:`portaudio_in_use`), and an open in progress on another thread finishes first.
    Best-effort and never raises; returns True when PortAudio was re-initialised.

    The two halves fail separately on purpose. If ``Pa_Initialize`` fails once (the
    audio service is restarting), PortAudio stays down, and the *next* ``terminate``
    raises "not initialized"; with both calls in one ``try`` that skipped the
    initialise for ever, so no microphone could be opened until the daemon restarted.
    """
    global _reinit_failed
    with _PA_LOCK:
        if len(_PA_USERS):
            log.debug("PortAudio is in use; not re-initialising it")
            return False
        try:
            if sd is None:
                import sounddevice

                sd = sounddevice
        except Exception as exc:  # pragma: no cover - hardware/backend dependent
            log.debug("PortAudio is unavailable: %s", exc)
            return False
        try:
            sd._terminate()
        except Exception as exc:
            log.debug("PortAudio terminate failed: %s", exc)
        try:
            sd._initialize()
        except Exception as exc:
            if not _reinit_failed:
                log.warning(
                    "The audio system could not be re-initialised (%s). No microphone "
                    "can be opened until it comes back; trying again later.",
                    exc,
                )
            _reinit_failed = True
            return False
        if _reinit_failed:
            _reinit_failed = False
            log.info("The audio system is available again.")
        return True


#: The rate the speech models take, and the only one capture is converted to.
_SPEECH_RATE = 16000
#: PortAudio's ``paInvalidSampleRate``.
_PA_INVALID_SAMPLE_RATE = -9997
#: Rates tried, after the device's own default, when the wanted one is refused.
_COMMON_CAPTURE_RATES = (48000, 44100, 32000, 96000, 22050, 8000)


def is_sample_rate_refusal(exc: BaseException) -> bool:
    """Did PortAudio refuse to open a stream because of its sample rate? Pure.

    ``sounddevice.PortAudioError`` carries the PortAudio error code as its second
    argument; the message is checked too, for a wrapper that kept only the text.
    """
    args: tuple[object, ...] = getattr(exc, "args", ())
    if len(args) > 1 and args[1] == _PA_INVALID_SAMPLE_RATE:
        return True
    return "invalid sample rate" in str(exc).lower()


def fallback_sample_rates(device_info: object, wanted: int) -> list[int]:
    """Rates to try when ``wanted`` is refused: the device's default first. Pure.

    ``device_info`` is a ``query_devices`` entry, or anything else (None) when the
    device could not be queried, which leaves the common rates.
    """
    try:
        native = int(round(float(device_info["default_samplerate"])))  # type: ignore[index]
    except (KeyError, TypeError, ValueError, OverflowError):
        native = 0
    rates: list[int] = []
    for rate in (native, *_COMMON_CAPTURE_RATES):
        if rate > 0 and rate != wanted and rate not in rates:
            rates.append(rate)
    return rates


def open_at_supported_rate(
    open_at: Callable[[int], _T], wanted: int, device_info: Callable[[], object]
) -> tuple[_T, int]:
    """``(open_at(rate), rate)`` for ``wanted``, or else for a rate the device accepts.

    Another rate is tried only when ``wanted`` is 16 kHz and it is refused *for its
    sample rate*; every other failure is raised unchanged, so a busy or missing device
    behaves as before. A refused ``[audio] sample_rate`` other than 16000 is raised too:
    converting to it would only hand the speech model audio it cannot read. When no rate
    is accepted, the refusal of ``wanted`` is what is raised. The caller resamples when
    the returned rate differs from ``wanted``.
    """
    try:
        return open_at(wanted), wanted
    except Exception as refusal:
        if wanted != _SPEECH_RATE or not is_sample_rate_refusal(refusal):
            raise
        try:
            info = device_info()
        except Exception as exc:  # pragma: no cover - hardware/backend dependent
            log.debug("Could not query the input device: %s", exc)
            info = None
        for rate in fallback_sample_rates(info, wanted):
            try:
                return open_at(rate), rate
            except Exception as exc:
                if not is_sample_rate_refusal(exc):
                    raise
        raise


#: Names PortAudio reports for a *route* rather than a microphone. On ALSA and
#: PipeWire these are virtual entries that forward to whichever device is current,
#: so the name stays the same when the hardware behind it changes.
_ROUTING_ALIASES = frozenset({"default", "pipewire", "pulse", "sysdefault"})


def is_routing_alias(name: str | None) -> bool:
    """True when *name* is a route rather than a microphone.

    This used to be why the device-change watcher could not see a switch on a typical
    Linux desktop: it detects a change by comparing this name over time, and against
    an alias it compared ``default`` with ``default`` for ever.

    The reason recorded here for leaving it that way — "reading through the alias
    needs a PipeWire or PulseAudio client library, which is a dependency this project
    does not take on" — had stopped being true. :func:`default_source_behind_alias`
    reads through it with ``wpctl``, the same way this project already reaches
    ``notify-send`` and ``wl-copy``, and it was added for ``yazses audio status`` and
    ``doctor``. The capability arrived for the diagnostics and the watcher was never
    moved onto it, so a limitation that was real when written outlived its cause and
    went on reading as a decision. :func:`effective_default_input_name` is that move.

    This predicate is still what decides *whether* to look behind the name, so it
    stays. The streak-based half of the guard was never affected either way: it
    counts outcomes, not names.
    """
    return (name or "").strip().lower() in _ROUTING_ALIASES


def alias_pin_advice(behind_name, devices) -> str:
    """How to actually pin the microphone hiding behind a routing alias. Pure.

    `yazses audio status` resolves the alias through wpctl and prints the real device --
    "Raptor Lake-P/U/H cAVS Digital Microphone" -- directly above "Pin a real one to be
    sure: yazses audio use <name>". That reads as an instruction to type the name it just
    showed you, and on this machine that name **cannot be pinned**: it comes from the
    sound server's graph, while `audio use` matches against PortAudio's capture list,
    which offers only `sof-hda-dsp: - (hw:0,0)`, `pipewire`, `sysdefault` and `default`.

    `audio use` warns on a name it cannot match and then pins it anyway -- deliberately,
    so a hotplugged device can be pinned before it appears. The combination is the
    problem: the pin is accepted, never resolves, capture silently falls back to the
    alias, and the user believes they fixed the exact thing the pin exists to prevent.

    So the advice is derived from whether the name resolves, rather than assumed.

    ``devices`` is the PortAudio input list; ``behind_name`` may be None when wpctl is
    absent, which is ordinary rather than an error.
    """
    selectable = [d.name for d in devices if not is_routing_alias(d.name)]
    if behind_name:
        # A name that resolves is not automatically worth pinning: on a PipeWire box
        # `default` can sit behind `pipewire`, which is another alias. Offering it would
        # reproduce the very failure this advice exists to prevent, one layer down.
        if is_routing_alias(behind_name):
            return "Pin one of the hardware names from `yazses audio devices`."
        if resolve_input_device(behind_name, devices) is not None:
            return f'Pin it with:  yazses audio use "{behind_name}"'
        return (
            "That name comes from the sound server, not from the capture list, so "
            "`yazses audio use` cannot select it.\n                 Pin a hardware name "
            "from `yazses audio devices` instead."
        )
    if not selectable:
        return (
            "Every input this machine offers is a routing alias, so there is nothing to "
            "pin — capture will follow whatever the OS points at."
        )
    return "Pin one of the names from `yazses audio devices`."


def parse_wpctl_default_source(text: str):
    """``(name, volume)`` of the starred source in ``wpctl status`` output, or None.

    Pure, so the parsing is tested without PipeWire. Only the ``Sources:`` block and
    the ``[Audio/Source]`` rows of ``Filters:`` are considered -- ``Sinks:`` has the
    same row shape and its own starred default, and reporting a speaker as the
    microphone would be worse than saying nothing.

    WirePlumber 0.5 lists every node with a ``node.link-group`` under ``Filters:``
    instead, including the Bluetooth headset microphone it creates as a loopback.
    Those rows carry ``node.name`` and a media class but no volume, so ``volume`` is
    None for them.

    Returns None when nothing is marked default: which source is current is then
    genuinely unknown, and guessing is how a diagnostic starts lying.
    """
    import re

    section = ""
    for line in (text or "").splitlines():
        stripped = line.strip(" \u2502\u251c\u2514\u2500")
        if stripped.endswith(":"):
            section = stripped.rstrip(":").strip().lower()
            continue
        if section == "filters":
            m = re.search(r"\*\s*\d+\.\s*(.+?)\s*\[Audio/Source\]", line)
            if m:
                return (m.group(1).strip(), None)
        if section != "sources" or "*" not in line:
            continue
        m = re.search(r"\*\s*\d+\.\s*(.+?)\s*\[vol:\s*([0-9.]+)", line)
        if m:
            return (m.group(1).strip(), float(m.group(2)))
    return None


def default_source_behind_alias(run=None, inspect=None):
    """Best-effort ``(name, volume)`` of the device the OS default alias points at.

    ``default`` names a route, not a microphone (see :func:`is_routing_alias`), so on
    a PipeWire desktop this is the only way to say *which* microphone is being used.
    Shells out to ``wpctl``, the way this project already reaches ``notify-send`` and
    ``wl-copy``: used when present, absent without complaint, never required and
    never raising into a caller.

    A microphone found under ``Filters:`` is only named by its ``node.name`` there,
    which for Bluetooth contains the hardware address. ``wpctl inspect`` supplies the
    ``node.description`` instead; ``volume`` stays None.
    """
    import re
    import subprocess

    def _default_run():
        return subprocess.run(
            ["wpctl", "status"], capture_output=True, text=True, timeout=3
        ).stdout

    def _default_inspect(node_id):
        return subprocess.run(
            ["wpctl", "inspect", node_id], capture_output=True, text=True, timeout=3
        ).stdout

    try:
        status = (run or _default_run)()
        found = parse_wpctl_default_source(status)
    except Exception:  # pragma: no cover - depends on the host having wpctl
        return None
    if not found or found[1] is not None:
        return found
    try:
        row = re.search(rf"\*\s*(\d+)\.\s*{re.escape(found[0])}\s+\[Audio/Source\]", status)
        details = (inspect or _default_inspect)(row.group(1))
        described = re.search(r'node\.description = "(.+)"', details)
        if described:
            return (described.group(1), None)
    except Exception:  # pragma: no cover - the node name is still a usable answer
        pass
    return found


def effective_default_input_name(*, poll=None, behind=None) -> str | None:
    """The default input spelled as something that *changes when the microphone does*.

    This is what makes the device-change watcher work on an ordinary Linux desktop.
    :func:`current_default_input_name` asks PortAudio, and on ALSA/PipeWire the answer
    is ``default`` -- a route, not a microphone (:func:`is_routing_alias`). The watcher
    detects a switch by comparing that string over time, so it compared ``default``
    with ``default`` for ever and could not fire, on the configuration most users have.

    Reading through the alias was previously described here as needing a PipeWire or
    PulseAudio client library. It does not, and has not since
    :func:`default_source_behind_alias` was added for ``yazses audio status`` and
    ``doctor``: those shell out to ``wpctl``, which is already how this project reaches
    ``notify-send`` and ``wl-copy``. The capability arrived for the diagnostics and the
    watcher was never moved onto it. Measured on a PipeWire laptop, ``wpctl status``
    takes ~30 ms, and it is consulted only while idle and only when the name actually
    is an alias -- so a real device name still costs one PortAudio query, as before.

    Only the **name** is returned, never the ``(name, volume)`` pair
    :func:`parse_wpctl_default_source` produces. Comparing the pair would make turning
    the input gain down look exactly like somebody unplugging the microphone, and the
    resulting notification would name a device that had not changed.

    Returns ``None`` -- "cannot tell" -- when the name is an alias and nothing can see
    behind it. Deliberately not the alias string: on a host where ``wpctl`` comes and
    goes, falling back to ``default`` would make the comparison oscillate between
    ``default`` and the real name and announce a device change on every flap.
    :func:`device_changed` already treats ``None`` as "no opinion", so unknown stays
    quiet, which is the same net behaviour this watcher had before -- inert rather
    than wrong.
    """
    getter = poll or current_default_input_name
    name = getter()
    if not name or not is_routing_alias(name):
        return name
    resolver = behind or default_source_behind_alias
    try:
        resolved = resolver()
    except Exception:  # pragma: no cover - resolver is already best-effort
        return None
    if not resolved:
        return None
    real = resolved[0] if isinstance(resolved, tuple) else resolved
    return str(real) if real else None
