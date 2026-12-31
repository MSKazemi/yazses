"""The clipboard fallback repeats a failed request only if nothing was sent."""

import subprocess
from types import SimpleNamespace

import pytest

from yazses.inject import portal
from yazses.inject import ydotool as yd
from yazses.inject.clipboard import CopiedAfterPartialTyping
from yazses.inject.sent import nothing_was_sent
from yazses.inject.unicode import UnicodeInjectorError
from yazses.platform.linux.injector import LinuxInjector
from yazses.system.diagnosis import INJECT, diagnose


def _exit(tool: str, stderr: str) -> subprocess.CalledProcessError:
    return subprocess.CalledProcessError(1, [tool, "key"], stderr=stderr)


def _not_installed() -> Exception:
    error = yd.YdotoolCliError("ydotool is not installed")
    error.__cause__ = FileNotFoundError("ydotool")
    return error


NOTHING_SENT = [
    FileNotFoundError("xdotool"),
    PermissionError("xdotool"),
    ValueError("ydotool: unknown key"),
    UnicodeInjectorError("cannot open /dev/uinput"),
    portal.PortalUnavailable("no portal"),
    yd.YdotoolOptionError("unrecognised option"),
    _not_installed(),
    _exit("xdotool", "Error: Can't open display: (null)\nFailed creating new xdo instance\n"),
    _exit("wtype", "Wayland connection failed\n"),
    _exit("wtype", "Compositor does not support the virtual keyboard protocol\n"),
]

MAY_BE_PARTIAL = [
    subprocess.TimeoutExpired(["xdotool", "key"], 10),
    subprocess.CalledProcessError(-9, ["xdotool", "key"]),
    _exit("xdotool", "X Error of failed request: BadWindow"),
    _exit("wtype", ""),
    yd.YdotoolCliError("exit 1: write: Broken pipe"),
    portal.PortalSessionInterrupted("stopped part-way"),
    UnicodeDecodeError("utf-8", b"\xff", 0, 1, "bad"),
    OSError("write failed"),
    RuntimeError("unknown"),
]

REQUESTS = [
    ("inject", "hello world"),
    ("inject_backspaces", 40),
    ("inject_key_sequence", ["BackSpace"] * 40),
]


def _run(method, argument, error):
    replayed: list[object] = []

    def fail(_argument):
        raise error

    injector = LinuxInjector.__new__(LinuxInjector)
    injector._primary = SimpleNamespace(**{method: fail})
    injector._fallback = SimpleNamespace(**{method: replayed.append})
    getattr(injector, method)(argument)
    return replayed


@pytest.mark.parametrize(("method", "argument"), REQUESTS)
@pytest.mark.parametrize("error", NOTHING_SENT, ids=repr)
def test_a_failure_before_the_first_key_is_replayed(method, argument, error):
    assert _run(method, argument, error) == [argument]


@pytest.mark.parametrize(("method", "argument"), REQUESTS)
@pytest.mark.parametrize("error", MAY_BE_PARTIAL, ids=repr)
def test_a_possibly_partial_send_is_never_replayed(method, argument, error):
    with pytest.raises(type(error)):
        _run(method, argument, error)


def test_partly_typed_text_is_reported_as_such():
    error = RuntimeError("died")
    with pytest.raises(RuntimeError):
        _run("inject", "hello", error)
    assert error.maybe_partial is True


def test_a_failure_after_the_first_run_of_mixed_text_is_partial(monkeypatch):
    class _Unicode:
        def ensure_producible(self, text):
            pass

        def inject(self, text):
            raise UnicodeInjectorError("device went away")

        def close(self):
            pass

    monkeypatch.setattr("yazses.inject.unicode.UnicodeInjector", _Unicode)
    injector = yd.YdotoolInjector()
    monkeypatch.setattr(injector, "_type_ascii_run", lambda run: None)

    with pytest.raises(UnicodeInjectorError) as caught:
        injector._inject_mixed("abc é")

    assert not nothing_was_sent(caught.value)


@pytest.mark.parametrize(
    ("stdout", "unsent"),
    [
        # ydotool 1.x `Client/ydotool.c` prints this with printf, not to stderr.
        ("failed to connect socket `/run/x': Connection refused\n", True),
        ("", False),
    ],
)
def test_a_ydotool_that_could_not_reach_its_daemon_sent_nothing(monkeypatch, stdout, unsent):
    done = SimpleNamespace(returncode=2, stdout=stdout, stderr="")
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: done)

    with pytest.raises(yd.YdotoolCliError) as caught:
        yd.run_ydotool(["ydotool", "key", "14:1", "14:0"], timeout=5)

    assert nothing_was_sent(caught.value) is unsent


def test_a_dead_portal_connection_before_the_first_key_is_replayable():
    def refuse(_timeout):
        raise OSError("bus closed")

    injector = portal.PortalInjector(session=SimpleNamespace(ensure_started=refuse))

    with pytest.raises(OSError) as caught:
        injector.inject("hi")

    assert nothing_was_sent(caught.value)


def _timed_out(copy):
    error = subprocess.TimeoutExpired(["xdotool", "type"], 10)

    def fail(_text):
        raise error

    injector = LinuxInjector.__new__(LinuxInjector)
    injector._primary = SimpleNamespace(inject=fail)
    injector._fallback = SimpleNamespace(copy=copy, inject=pytest.fail)
    return injector


def test_text_that_may_be_partly_typed_is_copied_and_not_pasted():
    copied: list[str] = []

    with pytest.raises(CopiedAfterPartialTyping) as caught:
        _timed_out(copied.append).inject("secret words")

    assert copied == ["secret words"]
    assert caught.value.maybe_partial is True
    assert "secret" not in str(caught.value)
    assert diagnose(caught.value, where=INJECT).slug == "inject-partly-typed-copied"


def test_a_failed_copy_keeps_the_typing_error():
    def refuse(_text):
        raise FileNotFoundError("wl-copy")

    with pytest.raises(subprocess.TimeoutExpired):
        _timed_out(refuse).inject("hello")


def test_a_stopped_ydotoold_is_recognised_from_stdout(monkeypatch):
    done = subprocess.CompletedProcess(
        ["ydotool"], 2,
        stdout="failed to connect socket `/run/x': Connection refused\n"
        "Please check if ydotoold is running.\n",
        stderr="",
    )
    monkeypatch.setattr(yd.subprocess, "run", lambda *a, **k: done)

    with pytest.raises(yd.YdotoolCliError) as caught:
        yd.run_ydotool(["ydotool", "key", "14:1"], timeout=1)

    assert nothing_was_sent(caught.value)
