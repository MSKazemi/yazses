"""Minimal section-aware TOML editor — set one key, preserving comments.

Used by config-writing CLI commands (`yazses hotkey set`, …). It scopes the edit
to the target ``[section]`` so a generic key name like ``key`` is only changed in
the right place. Not a full TOML writer — just enough to flip a single setting
without disturbing the rest of the file or its comments.
"""
from __future__ import annotations

import errno
import hashlib
import os
import re
import tempfile
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterable

from yazses import tomlio
from yazses.system.private_files import replace_file
from yazses.system.single_instance import SingleInstanceLock

#: The escapes a TOML basic string requires. Anything else below U+0020 has no literal
#: form at all and must go out as \uXXXX.
_TOML_ESCAPES = {
    "\\": "\\\\",
    '"': '\\"',
    "\b": "\\b",
    "\t": "\\t",
    "\n": "\\n",
    "\f": "\\f",
    "\r": "\\r",
}


def quote_toml_string(text: str) -> str:
    """Render *text* as a TOML basic string, escaped so the file still parses.

    The single place a value becomes TOML. There used to be two: this rendering escaped
    backslashes and quotes, while the explicit ``quote=True`` branch of `set_config_key`
    interpolated the value raw -- and that is the branch `yazses audio use` and the
    settings window take. So a microphone named ``My "Best" Mic`` wrote

        device = "My "Best" Mic"

    which does not parse. An unparseable config.toml is not a small failure here:
    `configcheck` falls back to "could not be read; using defaults throughout", so
    **every** setting the user had is silently reset by an unrelated one-word command.

    Neither renderer handled a newline, which is illegal inside a basic string and does
    the same thing. The settings window works around that by collapsing newlines in
    `[stt] initial_prompt` before calling here; that stays as defence in depth, but it
    is no longer the only thing standing between a pasted two-line prompt and a reset
    `[stt]` section.
    """
    out = []
    for ch in str(text):
        if ch in _TOML_ESCAPES:
            out.append(_TOML_ESCAPES[ch])
        elif ch < "\u0020" or ch == "\u007f":
            out.append(f"\\u{ord(ch):04X}")
        else:
            out.append(ch)
    return '"' + "".join(out) + '"'


def _render_toml_value(value) -> str:
    """Render *value* as a TOML scalar, inferred from its Python type."""
    if isinstance(value, bool):  # must precede the int check: bool is a subclass of int
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, (list, tuple)):
        # A TOML array, not `str(list)`. Without this a list value was rendered as the
        # quoted Python repr -- `filler_words = "['um', 'uh']"` -- which parses as a
        # STRING, so `configcheck` reports "should be a list" and falls back to the
        # default, discarding the change the user had just approved.
        return "[" + ", ".join(_render_toml_value(v) for v in value) + "]"
    return quote_toml_string(value)


def _set_config_key_unlocked(path, section: str, key: str, value, *, quote: bool | None = None) -> str:
    """Set ``[section] key = value`` in *path*, preserving comments and other keys.

    By default the TOML rendering is inferred from ``value``'s type (bool, int/float,
    or string). Pass ``quote`` to override: ``True`` always double-quotes the value,
    ``False`` renders it bare via ``str()``. Returns a short description of the change.
    """
    p = Path(path)
    if quote is None:
        rendered = _render_toml_value(value)
    else:
        rendered = quote_toml_string(value) if quote else str(value)
    line = f"{key} = {rendered}"

    if not p.exists():
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(f"[{section}]\n{line}\n", encoding="utf-8")
        return f"created {p} with [{section}] {line}"

    # utf-8-sig: a BOM written by an earlier editor is dropped rather than carried
    # into the rewritten file, where it would keep the whole config unparseable.
    text = p.read_text(encoding="utf-8-sig")
    header = re.search(rf"(?m)^\[{re.escape(section)}\]\s*$", text)
    if not header:
        sep = "" if (not text or text.endswith("\n")) else "\n"
        p.write_text(f"{text}{sep}\n[{section}]\n{line}\n", encoding="utf-8")
        return f"added [{section}] {line}"

    # Bound the section: from the header to the next "[...]" line (or EOF).
    start = header.end()
    nxt = re.search(r"(?m)^\[", text[start:])
    end = start + nxt.start() if nxt else len(text)
    block = text[start:end]

    key_re = re.compile(rf"(?m)^[ \t]*{re.escape(key)}[ \t]*=.*$")
    if key_re.search(block):
        new_block = key_re.sub(line, block, count=1)
        p.write_text(text[:start] + new_block + text[end:], encoding="utf-8")
        return f"updated [{section}] {line}"

    # Section exists but the key doesn't — insert right after the header.
    p.write_text(text[:header.end()] + "\n" + line + text[header.end():], encoding="utf-8")
    return f"added {line} under [{section}]"



@dataclass(frozen=True)
class ConfigChange:
    """One key mutation for the atomic multi-key writer."""

    section: str
    key: str
    value: object
    quote: bool | None = None


class ConfigEditBusyError(RuntimeError):
    """Another process is currently writing the same config file."""


class ConfigEditConflictError(RuntimeError):
    """The config changed after a caller planned a multi-key transaction."""


class ConfigEditValidationError(RuntimeError):
    """A complete candidate parsed but does not mean what the transaction intended."""


def config_revision(path) -> str:
    """Stable revision token for optimistic config transactions."""

    p = Path(path)
    if not p.exists():
        return "missing"
    return "sha256:" + hashlib.sha256(p.read_bytes()).hexdigest()


def _config_lock_path(path: Path) -> Path:
    return path.with_name(path.name + ".lock")


def _lock_config(path: Path) -> SingleInstanceLock:
    """Acquire the repository's cross-platform OS lock for a config file."""

    lock = SingleInstanceLock(_config_lock_path(path))
    if not lock.acquire():
        raise ConfigEditBusyError(
            f"Config is being changed by another YazSes process: {path}"
        )
    return lock


def set_config_key(path, section: str, key: str, value, *, quote: bool | None = None) -> str:
    """Set one config key while excluding concurrent YazSes config writers.

    The edit is made on a copy that then replaces the file, so a full disk or a crash
    leaves the old config and never a truncated one, which would load as all defaults.
    """

    p = Path(path)
    # A symlinked config.toml (a dotfiles checkout) stays a link: its target is replaced.
    # The lock is the target's, the one the other writers here take.
    target = Path(os.path.realpath(p))
    lock = _lock_config(target)
    temp_path: Path | None = None
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        fd, name = tempfile.mkstemp(prefix=f".{target.name}.", suffix=".tmp", dir=str(target.parent))
        os.close(fd)
        temp_path = Path(name)
        existed = target.exists()
        before = None
        if existed:
            before = _writable_stat(target)
            temp_path.write_bytes(target.read_bytes())
        else:
            temp_path.unlink()
        try:
            description = _set_config_key_unlocked(temp_path, section, key, value, quote=quote)
        except ConfigEditValidationError as exc:
            raise ConfigEditValidationError(str(exc).replace(str(temp_path), str(p))) from None
        if before is not None:
            _keep_owner_and_mode(temp_path, before)
        with temp_path.open("r+b") as fh:
            os.fsync(fh.fileno())
        replace_file(temp_path, target)
        temp_path = None
        _fsync_parent(target.parent)
        return description.replace(name, str(p))
    finally:
        if temp_path is not None:
            try:
                temp_path.unlink()
            except OSError:
                pass
        lock.release()


def _writable_stat(path: Path) -> os.stat_result:
    """``stat`` of a file about to be replaced, refusing one marked read-only.

    A rename goes over a read-only file on POSIX, where writing into it would not.
    """
    if not os.access(path, os.W_OK):
        raise PermissionError(errno.EACCES, "file is read-only", str(path))
    return path.stat()


def _keep_owner_and_mode(temp: Path, before: os.stat_result) -> None:
    """Give the replacement the old file's owner (best effort) and mode."""
    chown = getattr(os, "chown", None)
    if chown is not None:
        try:
            chown(temp, before.st_uid, before.st_gid)
        except OSError:
            pass  # only root can give a file away; then it is already ours
    os.chmod(temp, before.st_mode & 0o777)


def replace_text_atomic(path, text: str) -> None:
    """Replace *path* with *text* all at once, keeping its mode and any symlink to it."""

    target = Path(os.path.realpath(path))
    target.parent.mkdir(parents=True, exist_ok=True)
    before = _writable_stat(target) if target.exists() else None
    fd, name = tempfile.mkstemp(prefix=f".{target.name}.", suffix=".tmp", dir=str(target.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        if before is not None:
            _keep_owner_and_mode(Path(name), before)
        replace_file(name, target)
    finally:
        Path(name).unlink(missing_ok=True)
    _fsync_parent(target.parent)


def _fsync_parent(path: Path) -> None:
    """Best-effort directory fsync after atomic replace where supported."""

    flags = getattr(os, "O_DIRECTORY", 0)
    if not flags:
        return
    try:
        fd = os.open(str(path), os.O_RDONLY | flags)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


def set_config_keys_atomic(
    path,
    changes: Iterable[ConfigChange],
    *,
    expected_revision: str | None = None,
    validate: Callable[[Path], None] | None = None,
) -> tuple[str, ...]:
    """Apply several comment-preserving TOML edits as one visible transaction.

    All edits happen on a same-directory temporary file while the target config lock is
    held. The candidate is parsed before commit, flushed to disk, then installed with
    an atomic replace. Any failure before the replace leaves the original byte-for-byte
    untouched.

    expected_revision is an optimistic-concurrency guard. When provided, the target
    is compared while the OS lock is held; a mismatch raises ConfigEditConflictError
    before a temporary candidate is created.

    validate, when given, is called with the path of the complete candidate after it
    parses and before it replaces the target, while the lock is still held and the
    target still holds its original bytes. Any exception it raises (conventionally
    ConfigEditValidationError) aborts the transaction with the original untouched.
    It is how a caller proves the file *as the loader will read it* means what was
    planned -- parsing as TOML says nothing about which value the loader keeps.

    This function does not download models, install dependencies, or restart the daemon.
    Those preflight/application steps belong to the higher orchestration layer; this
    function owns only the durable config commit.
    """

    planned = tuple(changes)
    if not planned:
        return ()

    # Resolved, so a symlinked config.toml is not replaced by a regular file.
    p = Path(os.path.realpath(path))
    lock = _lock_config(p)
    temp_path: Path | None = None
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        if expected_revision is not None:
            actual_revision = config_revision(p)
            if actual_revision != expected_revision:
                raise ConfigEditConflictError(
                    "Config changed after this operation was planned; "
                    "re-read it and resolve the complete transaction again."
                )
        existed = p.exists()
        mode = None
        original = b""
        if existed:
            original = p.read_bytes()
            try:
                mode = p.stat().st_mode & 0o777
            except OSError:
                mode = None

        fd, name = tempfile.mkstemp(
            prefix=f".{p.name}.",
            suffix=".tmp",
            dir=str(p.parent),
        )
        os.close(fd)
        temp_path = Path(name)

        if existed:
            temp_path.write_bytes(original)
        else:
            # The single-key editor distinguishes a missing file from an empty existing
            # one so the first section starts at byte 0 rather than after a blank line.
            temp_path.unlink()

        descriptions: list[str] = []
        for change in planned:
            descriptions.append(
                _set_config_key_unlocked(
                    temp_path,
                    change.section,
                    change.key,
                    change.value,
                    quote=change.quote,
                )
            )

        # Parse the complete candidate before the target path becomes visible. Through
        # `tomlio` rather than `tomllib` directly: a value nested past the recursion limit
        # must surface as the `TOMLDecodeError` callers handle, not as `RecursionError`.
        tomlio.loads(temp_path.read_text(encoding="utf-8-sig"))
        if validate is not None:
            validate(temp_path)

        if mode is not None:
            os.chmod(temp_path, mode)

        with temp_path.open("r+b") as fh:
            fh.flush()
            os.fsync(fh.fileno())

        os.replace(temp_path, p)
        temp_path = None
        _fsync_parent(p.parent)
        return tuple(descriptions)
    finally:
        if temp_path is not None:
            try:
                temp_path.unlink()
            except FileNotFoundError:
                pass
            except OSError:
                pass
        lock.release()


def _replace_table_array(text: str, name: str, entries: Iterable[Iterable[tuple[str, str]]]) -> str:
    """``text`` with every ``[[name]]`` table removed and ``entries`` appended. Pure.

    A block is its ``[[name]]`` header and the key lines under it, so a comment above the
    *following* section is left where it was. Entries go at the end: an array of tables is a
    sub-table of its parent, and TOML allows it to be defined after unrelated sections.
    """
    if text and not text.endswith("\n"):
        text += "\n"
    header = re.escape(name)
    # A block is its header plus every key line that follows, with any blank or comment lines
    # *between* key lines (they belong to the entry). Trailing blank and comment lines are
    # not consumed: they sit above whatever comes next and are not ours to delete.
    key_line = r"[ \t]*[A-Za-z0-9_\-\"'.]+[ \t]*=[^\n]*\n"
    filler = r"(?:[ \t]*(?:#[^\n]*)?\n)*?"
    block = re.compile(
        rf"(?m)^[ \t]*\[\[{header}\]\][ \t]*(?:#[^\n]*)?\n(?:{filler}{key_line})*"
    )
    kept = block.sub("", text)
    kept = kept.rstrip("\n")
    rendered = []
    for entry in entries:
        lines = [f"[[{name}]]"]
        for key, value in entry:
            lines.append(f"{key} = {quote_toml_string(value)}")
        rendered.append("\n".join(lines))
    if not rendered:
        return kept + "\n" if kept else ""
    prefix = kept + "\n\n" if kept else ""
    return prefix + "\n\n".join(rendered) + "\n"


def set_config_table_array(path, name: str, entries: Iterable[Iterable[tuple[str, str]]]) -> str:
    """Replace every ``[[name]]`` table in *path* with *entries* (string values only).

    The one array-of-tables edit the settings panel needs (``[[facegesture.switches]]``). Same
    contract as :func:`set_config_keys_atomic`: the config lock is held, the candidate is
    written beside the target and **parsed before it becomes visible**, and any failure leaves
    the original untouched. A file that declares the same array inline
    (``switches = [{...}]``) parses as a conflict once a ``[[...]]`` table is added; that is
    refused with ``ValueError`` rather than rewritten, because guessing which spelling the user
    meant is how a hand-written config gets mangled.
    """
    planned = [tuple(entry) for entry in entries]
    p = Path(os.path.realpath(path))
    lock = _lock_config(p)
    temp_path: Path | None = None
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        original = p.read_text(encoding="utf-8-sig") if p.exists() else ""
        candidate = _replace_table_array(original, name, planned)
        try:
            # `tomlio`, so deep nesting is this `TOMLDecodeError`, not a `RecursionError`.
            tomlio.loads(candidate)
        except tomllib.TOMLDecodeError as exc:
            raise ValueError(
                f"[[{name}]] could not be written without breaking the config ({exc}); "
                "edit it by hand"
            ) from exc
        fd, tmp = tempfile.mkstemp(prefix=f".{p.name}.", suffix=".tmp", dir=str(p.parent))
        temp_path = Path(tmp)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(candidate)
            fh.flush()
            os.fsync(fh.fileno())
        if p.exists():
            try:
                os.chmod(temp_path, p.stat().st_mode & 0o777)
            except OSError:
                pass
        os.replace(temp_path, p)
        temp_path = None
        _fsync_parent(p.parent)
        return f"set {len(planned)} [[{name}]] table(s)"
    finally:
        if temp_path is not None:
            try:
                temp_path.unlink()
            except OSError:
                pass
        lock.release()
