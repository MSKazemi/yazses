"""Shell-command risk classification + confirm gate (pure) — ADR-v2-065.

Assess a dictated command's destructiveness and hold dangerous ones pending a spoken confirm.
Pure and deterministic; terminal-focus detection and any fuzzy classifier live elsewhere.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

# Where a power command counts. The bare words are ordinary English ("we need to reboot
# the router"), and a held sentence is discarded by the next thing said, so they are held
# only where a shell would run them.
_WORD = r"(?:shutdown|reboot|halt|poweroff|init\s+0)"
_PATH = r"(?:/(?:usr/(?:local/)?)?s?bin/|(?:[a-z]:|%\w+%)(?:\\[\w.-]+)*\\)?"
_POWER = r"[\"']?\\?" + _PATH + _WORD
# Commands and keywords that run whatever follows them.
_RUNNER = (
    r"(?:env|nohup|time|nice|exec|command|setsid|timeout|then|do|else|elif|if|while|until"
    r"|xargs|stdbuf|ionice|eval|builtin|coproc|busybox|strace|pkexec|run0|systemd-run"
    r"|watch|wsl|!)"
)
# The value of an option. Never a runner or the power word, so those are still read.
_VALUE = r"(?!(?:" + _RUNNER + r"\s|" + _POWER + r"(?![\w-])))[^-\s;&|]\S*\s+"
# Every repeated group below is atomic: each token is read one way, so a long run of
# options cannot backtrack exponentially.
_OPTION = r"(?>-[a-z]*[aciksuo]\s+" + _VALUE + r"|-\S+\s+|\d+(?:\.\d+)?[smhd]?\s+)"
_WRAPPER = (
    r"(?>" + _RUNNER + r"\s+" + _OPTION + "*"
    r"|\w+=(?:\"[^\"\n]*\"|'[^'\n]*'|[^\s;&|])*\s+"  # VAR=value
    r"|\d?>{1,2}\s*[^\s;&|]+\s+"  # a leading redirect
    # Runners that name a host, file, directory or container first.
    r"|(?:ssh|flock|chroot|adb(?:\s+-s\s+\S+)?\s+shell|(?:docker|podman)\s+exec)\s+"
    r"(?>-[bcefijlmopsuw]\s+" + _VALUE + r"|-\S+\s+)*"
    r"(?:(?<=shell\s)|[^-\s;&|]\S*\s+))"
)
# After sudo, doas or systemctl (and their options) whatever follows is still a command.
_ELEVATED_POWER = (
    r"\b(?:sudo|doas|systemctl)\s+"
    r"(?>(?:-[a-z]*[ughprtcdam]"
    r"|--(?:user|group|chdir|chroot|host|prompt|role|type|when|machine))\s+"
    + _VALUE + r"|-\S+\s+)*"
    + _WRAPPER + "*" + _POWER + r"(?![\w-])"
)
# Without one: at the start of a command, and followed by nothing a sentence would have.
_BARE_POWER = (
    r"(?:^|[;&|\n(`{]|\s(?:-[a-z]*c|-command|/[ck]|--)\s)[^\S\n]*(?:(?:please|pls)\s+|"
    + _WRAPPER + ")*" + _POWER
    + r"(?=\s*(?:$|[.!?;&|)`}<>#\n]|[\"'](?!\w)|(?<=\s)[\"']|\$[\w{(]|--(?![\w-])"
    r"|\\(?:\s|$)|now\b|please\b|\+?\d|[-/]+\w))"
)

# Ordered (pattern, reason) — first match wins. Irreversible/destructive → "dangerous".
# NOTE: every pattern here is matched against a LOWER-CASED command (see
# `assess_command`), so a pattern containing an uppercase letter can never fire.
# `chmod -R 777` shipped that way and was silently unreachable -- classified `safe`,
# which for this module means "typed straight through without a confirmation".
# `test_cmdsafety_patterns_can_fire.py` now fails on any such pattern.
_DANGEROUS = [
    (r"\brm\s+(?:-\w+\s+)*-\w*[rf]\w*", "recursive/forced delete"),
    (r"\brm\s+-\w*[rf]", "recursive/forced delete"),
    # The long forms of the same flags. `rm --recursive --force /data` is the identical
    # command and was classified safe, because both `rm` patterns above only read the
    # short cluster.
    (r"\brm\b[^\n|;]*--(?:recursive|force)\b", "recursive/forced delete"),
    (r"\bdd\b[^\n]*\bof=", "raw disk write"),
    (r"\bmkfs\b", "format filesystem"),
    (_ELEVATED_POWER, "power state change"),
    (_BARE_POWER, "power state change"),
    (r"\bgit\s+push\b[^\n]*(?:--force\b|\s-f\b)", "force push"),
    (r"\bgit\s+reset\s+--hard\b", "hard reset (discards changes)"),
    (r"\b(?:curl|wget)\b[^\n|]*\|\s*(?:sudo\s+)?(?:sh|bash|zsh)\b", "pipe download to shell"),
    (r">\s*/dev/(?:sd|nvme|hd)\w*", "overwrite block device"),
    (r":\(\)\s*\{\s*:\s*\|\s*:", "fork bomb"),
    (r"\bchmod\s+-r\s+0*777\b", "recursive world-writable"),
    (r"\brm\s+-\w*\s+/(?:\s|$)", "delete root"),
]
# Elevated or overwrite-capable but not inherently destructive → "caution".
_CAUTION = [
    (r"\bsudo\b", "runs as root"),
    (r"\bgit\s+clean\s+-\w*[dfx]", "removes untracked files"),
    (r"\btruncate\b", "truncates a file"),
    (r"\bmv\b[^\n]+\s+/\w", "moves into a system path"),
]


@dataclass(frozen=True)
class RiskAssessment:
    """A command's risk ``level`` (safe|caution|dangerous) and a human ``reason``."""
    level: str
    reason: str


def assess_command(text: str) -> RiskAssessment:
    """Classify a dictated shell command's risk. Pure."""
    cmd = (text or "").lower()
    for pat, reason in _DANGEROUS:
        if re.search(pat, cmd):
            return RiskAssessment("dangerous", reason)
    for pat, reason in _CAUTION:
        if re.search(pat, cmd):
            return RiskAssessment("caution", reason)
    return RiskAssessment("safe", "")


class ConfirmGate:
    """Hold a dangerous command until :meth:`confirm`; safe/caution pass straight through. Pure."""

    def __init__(self) -> None:
        self._pending: str | None = None

    @property
    def pending(self):
        """The command awaiting confirmation, or ``None``."""
        return self._pending

    def submit(self, text: str):
        """Return the command to inject now, or ``None`` if it is held pending confirmation."""
        if assess_command(text).level == "dangerous":
            self._pending = text
            return None
        return text

    def hold(self, text: str) -> None:
        """Hold *text* pending confirmation, whatever :func:`assess_command` thinks.

        ``submit`` decides *whether* to hold using this module's own shell-risk rules.
        Other guards reach a hold decision by different reasoning — a dictated card
        number that fails its check digit is not a dangerous *command*, it is a
        confidently wrong *value* (ADR-021) — and they still want the same held slot and
        the same spoken release word, so the user learns one confirm phrase rather than
        one per guard.

        Kept separate from ``submit`` rather than adding a ``force=`` flag, because the
        two answer different questions and merging them would let a caller silently skip
        the risk assessment on a path that ought to have it.
        """
        self._pending = text

    def confirm(self):
        """Release and return the held command (or ``None`` if nothing is pending)."""
        held, self._pending = self._pending, None
        return held

    def cancel(self) -> None:
        """Discard any held command."""
        self._pending = None
