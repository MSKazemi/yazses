import logging
import os
import shutil
import subprocess
import time
from collections.abc import Iterator
from contextlib import contextmanager

from yazses.inject.wtype import wtype_key_argv
from yazses.inject.xdotool import _timeout_for as xdotool_timeout_for
from yazses.inject.xdotool import _xdotool_combo, release_modifiers
from yazses.inject.ydotool import YdotoolCliError, run_ydotool_keys, ydotool_key_timeout
from yazses.system.clipboard import run_wl_copy
from yazses.system.wayland_env import wayland_run_kwargs

log = logging.getLogger(__name__)

# Milliseconds to wait after wl-copy sets the clipboard before sending Ctrl+V, so
# the new Wayland selection has propagated to the compositor. Without it the
# immediate paste occasionally fires before the selection is live and nothing is
# pasted — the text sits on the clipboard but is never typed (intermittent).
_CLIPBOARD_SETTLE_S = 0.15


def _ydotool_ready() -> bool:
    """ydotool only works with a running ydotoold (its socket must exist).

    Socket discovery is `inject.auto`'s, imported inside the function because
    `auto` reaches this module through the registry. Its own copy of the search
    looked only in ``$XDG_RUNTIME_DIR`` and so answered "no ydotool" on Debian and
    Ubuntu, where ydotoold is 0.1.8 and binds ``/tmp/.ydotool_socket`` -- the very
    machines where the clipboard path is the fallback that has to work.
    """
    if not shutil.which("ydotool"):
        return False
    from yazses.inject.auto import find_ydotool_socket

    return find_ydotool_socket() is not None


class PasteUnavailable(RuntimeError):
    """The text is on the clipboard and Ctrl+V could not be sent.

    Either nothing here can press it -- the ordinary end of the fallback in a snap on
    GNOME or KDE Wayland, which bundles neither ydotool nor a wtype those compositors
    accept -- or the tool that should have pressed it failed.
    ``system/diagnosis.py`` matches this class name to tell the user where their words
    are.
    """


def _paste_wayland() -> None:
    """Send Ctrl+V on Wayland with whichever tool this session has."""
    if _ydotool_ready():
        # A 40 ms key delay spaces the events out so the compositor reliably sees
        # Ctrl held when V is pressed (back-to-back events are occasionally missed).
        run_ydotool_keys(["ctrl+v"], timeout=5, key_delay_ms=40)
        return
    if shutil.which("wtype"):
        subprocess.run(["wtype", "-M", "ctrl", "-k", "v", "-m", "ctrl"], check=True, timeout=5)
        return
    raise PasteUnavailable("Copied to the clipboard, but no tool here can send Ctrl+V on Wayland")


@contextmanager
def _copied_but_not_pasted() -> Iterator[None]:
    """Report any failure of the Ctrl+V step as :class:`PasteUnavailable`.

    The copy has already succeeded by then. A bare ``ydotool``/``xdotool`` error was
    diagnosed as "could not type it", so the user dictated again while the words were
    one Ctrl+V away.
    """
    try:
        yield
    except PasteUnavailable:
        raise
    except (OSError, subprocess.SubprocessError, YdotoolCliError, ValueError) as exc:
        log.warning("Ctrl+V failed after the copy: %s", exc)
        # The tool's own words stay out of this message: `diagnose` matches on it,
        # and a stderr mentioning uinput would hide that the text is on the clipboard.
        raise PasteUnavailable(
            f"Copied to the clipboard, but sending Ctrl+V failed ({type(exc).__name__})"
        ) from exc


class CopiedAfterPartialTyping(RuntimeError):
    """Typing failed part-way or unknowably; the whole request is on the clipboard.

    ``system/diagnosis.py`` matches this class name.
    """

    maybe_partial = True


class ClipboardInjector:
    """Copy, then Ctrl+V. The dictation stays on the clipboard afterwards.

    It is marked sensitive only through ``wl-copy --sensitive``; see
    ``system/clipboard.py`` for what cannot be marked.
    """

    def copy(self, text: str) -> None:
        """Put *text* on the clipboard and press nothing."""
        if os.environ.get("WAYLAND_DISPLAY"):
            run_wl_copy(text, runner=subprocess.run, timeout=5, **wayland_run_kwargs())
        else:
            subprocess.run(
                ["xclip", "-selection", "clipboard"],
                input=text.encode(),
                check=True,
                timeout=5,
            )

    def inject(self, text: str) -> None:
        is_wayland = bool(os.environ.get("WAYLAND_DISPLAY"))
        self.copy(text)
        if is_wayland:
            time.sleep(_CLIPBOARD_SETTLE_S)
            with _copied_but_not_pasted():
                _paste_wayland()
        else:
            with _copied_but_not_pasted():
                release_modifiers()
                subprocess.run(
                    ["xdotool", "key", "--clearmodifiers", "ctrl+v"],
                    check=True,
                    timeout=5,
                )

    def inject_backspaces(self, count: int) -> None:
        if count <= 0:
            return
        is_wayland = bool(os.environ.get("WAYLAND_DISPLAY"))
        if is_wayland:
            if _ydotool_ready():
                keys = ["KEY_BACKSPACE"] * count
                run_ydotool_keys(keys, timeout=ydotool_key_timeout(keys))
            elif shutil.which("wtype"):
                args = []
                for _ in range(count):
                    args += ["-k", "BackSpace"]
                subprocess.run(["wtype"] + args, check=True, timeout=10)
            else:
                raise RuntimeError("No tool available to send BackSpace on Wayland (install ydotool or wtype)")
        else:
            # --clearmodifiers as in XdotoolInjector: a still-held hold-to-talk
            # Ctrl would otherwise turn each BackSpace into a word delete.
            release_modifiers()
            subprocess.run(
                ["xdotool", "key", "--clearmodifiers", "--repeat", str(count), "BackSpace"],
                check=True,
                timeout=xdotool_timeout_for(count),
            )

    def inject_key_sequence(self, keys: list[str]) -> None:
        if not keys:
            return
        is_wayland = bool(os.environ.get("WAYLAND_DISPLAY"))
        if is_wayland:
            if _ydotool_ready():
                run_ydotool_keys(keys, timeout=ydotool_key_timeout(keys))
            elif shutil.which("wtype"):
                # Same combo translation as WtypeInjector: `meta`/`super`/`cmd`
                # are not wtype modifier names, and wtype exits 1 on them.
                subprocess.run(wtype_key_argv(keys), check=True, timeout=10)
            else:
                raise RuntimeError("No tool available to send key sequence on Wayland (install ydotool or wtype)")
        else:
            release_modifiers()
            subprocess.run(
                ["xdotool", "key", "--clearmodifiers"] + [_xdotool_combo(k) for k in keys],
                check=True,
                timeout=xdotool_timeout_for(len(keys)),
            )
