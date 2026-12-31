"""Whether a failed injection provably sent nothing. Pure (stdlib only).

Replaying a failed request on another backend is safe only then: after a partial send
a replayed BackSpace run deletes the user's own text, and a replayed burst appears
twice. So this is an allowlist. Any failure it does not recognise may have sent keys.
"""

from __future__ import annotations

import subprocess

# What the tool prints (on stderr) when it gives up before its first key event.
# Checked against upstream: xdotool `xdo.c`/`xdotool.c` ("can't open display" is printed
# by 3.2016 releases, later ones print only the second line) and wtype `main.c`, where
# all four are raised while parsing arguments or before the virtual keyboard exists.
_STARTUP_ERRORS = {
    "xdotool": ("can't open display", "failed creating new xdo instance"),
    "wtype": (
        "wayland connection failed",
        "compositor does not support the virtual keyboard protocol",
        "unknown key",
        "invalid modifier name",
    ),
}


def nothing_was_sent(exc: BaseException) -> bool:
    """True only when *exc* shows that no key event left the failed backend.

    A backend that knows better than the exception type sets ``exc.nothing_sent``.
    """
    # Imported here: these modules are not needed until something has failed.
    from yazses.inject.portal import PortalUnavailable
    from yazses.inject.unicode import UnicodeInjectorError
    from yazses.inject.ydotool import YdotoolCliError, YdotoolOptionError

    known = getattr(exc, "nothing_sent", None)
    if known is not None:
        return bool(known)
    # The tool never started, or its command line could not be built.
    if isinstance(exc, FileNotFoundError | PermissionError):
        return True
    if isinstance(exc, ValueError):
        return not isinstance(exc, UnicodeDecodeError)  # that one reads a tool's output
    if isinstance(exc, PortalUnavailable | UnicodeInjectorError | YdotoolOptionError):
        return True
    if isinstance(exc, YdotoolCliError):  # `run_ydotool` flags a refused connection
        return isinstance(exc.__cause__, FileNotFoundError)
    if isinstance(exc, subprocess.CalledProcessError):
        argv = exc.cmd if isinstance(exc.cmd, list | tuple) else []
        markers = _STARTUP_ERRORS.get(str(argv[0]) if argv else "", ())
        stderr = str(exc.stderr or "").lower()
        return any(marker in stderr for marker in markers)
    return False
