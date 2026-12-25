import logging
import subprocess

from yazses.inject.keycodes import KEYCODES
from yazses.inject.pacing import type_delay_ms, typing_timeout
from yazses.inject.payload import hide_payload

log = logging.getLogger(__name__)

# xdotool sleeps this long between keystrokes. `type` is given it explicitly;
# `key` uses the same value as its own built-in default.
_DELAY_MS = 12

# Seconds of headroom per keystroke when sizing a timeout. Far above the 0.012 s
# xdotool actually spends, so a loaded machine cannot drift into a false timeout.
_SECONDS_PER_KEYSTROKE = 0.03

# X keycodes (evdev code + 8) of both Shift, Ctrl, Alt/AltGr and Super keys. By number,
# not keysym: the right Alt key is `Alt_R` on one layout and `ISO_Level3_Shift` on another.
_MODIFIER_KEYCODES = tuple(
    KEYCODES[f"KEY_{side}{name}"] + 8
    for name in ("SHIFT", "CTRL", "ALT", "META")
    for side in ("LEFT", "RIGHT")
)

# Keycodes an XGrabKey hotkey is listening on, kept by `X11GrabHotkey.run`. A synthetic
# key-up reaches that grab as the user letting go and would end the recording, with no
# press-back to start it again, so these keys are not pre-released.
grabbed_keycodes: set[int] = set()


def release_modifiers() -> None:
    """Release every held modifier before ``--clearmodifiers`` can save and restore it.

    ``--clearmodifiers`` releases the modifiers that are down, sends the keys, then
    **presses them again** through XTEST without looking whether they are still held
    (xdotool `cmd_type.c`, `cmd_key.c`; upstream issue #43). A live partial is typed while
    the hold-to-talk modifier is down, so letting go mid-command left that modifier
    stuck. Released first, there is nothing for it to restore, and a key-up can never
    leave a key stuck. A key the user still holds reads as up until pressed again.

    Best-effort: the command that follows reports its own failure, and raising here
    would only replace that error.

    Keys in :data:`grabbed_keycodes` are skipped and left to ``--clearmodifiers``.
    """
    codes = [str(code) for code in _MODIFIER_KEYCODES if code not in grabbed_keycodes]
    try:
        subprocess.run(
            ["xdotool", "keyup", "--delay", "0", *codes],
            check=False,
            timeout=5,
        )
    except Exception:  # noqa: BLE001 - see the docstring
        log.debug("releasing held modifiers did not run", exc_info=True)


def _timeout_for(keystrokes: int) -> float:
    """Timeout for a command that sends *keystrokes* keys, one at a time.

    A **fixed** timeout is the bug this replaces. At 12 ms per keystroke a plain
    ``timeout=10`` expires around 833 characters — and it expires *after* xdotool
    has already typed part of the text, so the caller sees a failure for work
    that partly happened. ``LinuxInjector`` reads that as "this backend is
    broken" and falls back to the clipboard, which types the text a second time;
    the streaming commit then selects a span computed from the first copy and
    deletes the wrong text. ``YdotoolInjector`` has scaled its timeout for this
    reason since the Wayland flood fix — the X11 path simply never got it.
    """
    return 10.0 + max(keystrokes, 0) * _SECONDS_PER_KEYSTROKE


def _xdotool_combo(combo: str) -> str:
    """``meta+k`` → ``super+k``: xdotool's ``meta`` is Meta_L, not the Windows/Super key.

    Token-wise, so a key *named* like a modifier is never rewritten. ``LinuxInjector``
    used to do this for every combo before it delegated here (#544); the mapping now
    lives with the backend that needs it.
    """
    return "+".join("super" if part == "meta" else part for part in combo.split("+"))


class XdotoolInjector:
    def inject(self, text: str) -> None:
        # `[injection] type_delay_ms` (inject/pacing.py) replaces `--delay` for text
        # only; `key` keeps xdotool's built-in 12 ms. Unset keeps today's 12 exactly.
        configured = type_delay_ms()
        delay = _DELAY_MS if configured is None else configured
        release_modifiers()
        with hide_payload():
            subprocess.run(
                ["xdotool", "type", "--clearmodifiers", "--delay", str(delay), "--", text],
                check=True,
                stderr=subprocess.PIPE, text=True, errors="replace",
                timeout=typing_timeout(
                    len(text), configured, default_s_per_char=_SECONDS_PER_KEYSTROKE
                ),
            )

    def inject_backspaces(self, count: int) -> None:
        if count <= 0:
            return
        release_modifiers()
        subprocess.run(
            ["xdotool", "key", "--clearmodifiers", "--repeat", str(count), "BackSpace"],
            check=True,
            stderr=subprocess.PIPE, text=True, errors="replace",
            timeout=_timeout_for(count),
        )

    def inject_key_sequence(self, keys: list[str]) -> None:
        if not keys:
            return
        keys = [_xdotool_combo(k) for k in keys]
        # A run of one repeated key — which is exactly what the streaming commit
        # sends, `["shift+Left"] * len(partial)` — goes as a single `--repeat`
        # spec rather than N argv entries. Same keystrokes, but it keeps a
        # thousand-character correction off the argv length limit and matches how
        # `inject_backspaces` has always done it.
        if len(keys) > 1 and len(set(keys)) == 1:
            cmd = ["xdotool", "key", "--clearmodifiers", "--repeat", str(len(keys)), keys[0]]
        else:
            cmd = ["xdotool", "key", "--clearmodifiers"] + keys
        release_modifiers()
        subprocess.run(
            cmd, check=True, timeout=_timeout_for(len(keys)),
            stderr=subprocess.PIPE, text=True, errors="replace",
        )
