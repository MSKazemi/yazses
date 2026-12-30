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
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterable, Iterator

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


def _statements(text: str) -> list[tuple[int, int]]:
    """``(start, end)`` of every logical TOML statement in *text*, newline excluded. Pure.

    A statement is not a line: an array or inline table may span many, and so may a
    triple-quoted string. Editing by line replaced only the first line of a multi-line
    value and left the rest behind, and took a ``[`` inside one for the next section.
    """
    spans: list[tuple[int, int]] = []
    start = i = depth = 0
    quote = ""
    size = len(text)
    while i < size:
        ch = text[i]
        if quote:
            if ch == "\\" and quote[0] == '"':
                i += 2
                continue
            if text.startswith(quote, i):
                i += len(quote)
                # `""""` closes with the last three: a quote may sit against the delimiter.
                while len(quote) == 3 and i < size and text[i] == quote[0]:
                    i += 1
                quote = ""
                continue
            if ch == "\n" and len(quote) == 1:
                quote = ""  # unterminated: the file is already broken, end the line here
                continue
        elif ch in "\"'":
            quote = ch * 3 if text.startswith(ch * 3, i) else ch
            i += len(quote)
            continue
        elif ch == "#":
            newline = text.find("\n", i)
            i = size if newline < 0 else newline
            continue
        elif ch in "[{":
            depth += 1
        elif ch in "]}":
            depth = max(0, depth - 1)
        elif ch == "\n" and depth == 0:
            spans.append((start, i))
            start = i + 1
        i += 1
    if start < size:
        if depth or len(quote) == 3:
            # Never closed: fall back to lines, so a broken file can still be edited.
            for raw in text[start:].splitlines(keepends=True):
                spans.append((start, start + len(raw.rstrip("\n"))))
                start += len(raw)
        else:
            spans.append((start, size))
    return spans


def _header_pattern(section: str, *, array: bool = False) -> re.Pattern[str]:
    """Every spelling of ``[section]``: indented, spaced, quoted or with a comment.

    ``array`` matches the ``[[section]]`` form instead.
    """
    parts = (rf"""(?:{p}|"{p}"|'{p}')""" for p in map(re.escape, section.split(".")))
    name = r"[ \t]*\.[ \t]*".join(parts)
    opening, closing = (r"\[\[", r"\]\]") if array else (r"\[", r"\]")
    return re.compile(rf"[ \t]*{opening}[ \t]*{name}[ \t]*{closing}[ \t]*(?:#.*)?")


def _trailing_comment(statement: str) -> str:
    """The comment after a ``key = value`` statement, with its leading space, or ``""``."""
    for match in re.finditer("#", statement):
        head = statement[: match.start()].rstrip(" \t")
        # A "#" inside a string or an open array leaves a head that does not parse.
        if _parses(head):
            return statement[len(head):]
    return ""


def _parses(text: str) -> bool:
    try:
        tomlio.loads(text)
    except tomllib.TOMLDecodeError:
        return False
    return True


def _unparseable_refusal(path: Path) -> str:
    return (
        f"{path} was not changed: this edit would leave it unparseable. "
        "Edit it by hand."
    )


def _crlf_newline(path: Path) -> str | None:
    """``"\\r\\n"`` if the file at *path* uses CRLF, else ``None`` (the platform's own).

    Text is read with universal newlines, so without this a save would rewrite every line.
    """
    return "\r\n" if path.exists() and b"\r\n" in path.read_bytes() else None


def _write_edit(path: Path, before: str, after: str) -> None:
    """Write *after*, unless the edit is what would stop the file parsing.

    An unparseable config.toml makes the loader use defaults for every setting, so
    refusing one edit is far cheaper. A file that was already broken is still written.
    """
    if not _parses(after) and _parses(before):
        raise ConfigEditValidationError(_unparseable_refusal(path))
    path.write_text(after, encoding="utf-8", newline=_crlf_newline(path))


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
    spans = _statements(text)
    header_re = _header_pattern(section)
    index = next(
        (n for n, (a, b) in enumerate(spans) if header_re.fullmatch(text[a:b])), None
    )
    if index is None:
        sep = "" if (not text or text.endswith("\n")) else "\n"
        _write_edit(p, text, f"{text}{sep}\n[{section}]\n{line}\n")
        return f"added [{section}] {line}"

    header_end = spans[index][1]
    name = re.escape(key)
    key_re = re.compile(rf"""[ \t]*(?:{name}|"{name}"|'{name}')[ \t]*=""")
    # The section runs from its header to the next "[...]" statement (or EOF).
    for start, end in spans[index + 1:]:
        if text[start:end].lstrip(" \t").startswith("["):
            break
        if key_re.match(text, start, end):
            comment = _trailing_comment(text[start:end])
            _write_edit(p, text, text[:start] + line + comment + text[end:])
            return f"updated [{section}] {line}"

    # Section exists but the key doesn't — insert right after the header.
    _write_edit(p, text, text[:header_end] + "\n" + line + text[header_end:])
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


#: ``strerror`` of the refusal to replace a file that is not writable.
READ_ONLY = "file is read-only"


class WriteFailedError(OSError):
    """A file was not saved (a full disk, an I/O error); the old content is still there."""


@contextmanager
def _naming(path) -> Iterator[None]:
    """Report an ``OSError`` against the user's file, not the temporary copy beside it."""
    try:
        yield
    except PermissionError as exc:
        raise PermissionError(exc.errno, exc.strerror, str(path)) from exc
    except OSError as exc:
        raise WriteFailedError(exc.errno, exc.strerror or str(exc), str(path)) from exc


def _temp_beside(target: Path) -> Path:
    fd, name = tempfile.mkstemp(prefix=f".{target.name}.", suffix=".tmp", dir=str(target.parent))
    os.close(fd)
    return Path(name)


def install_file(temp: Path, target: Path, before: os.stat_result | None) -> None:
    """Move the finished *temp* over *target*. Every writer here ends in this.

    Flushed to disk first, given the old file's owner and mode (*before*, ``None`` for a
    new file), then renamed, with the Windows retry of :func:`replace_file`.
    """
    with temp.open("r+b") as fh:
        os.fsync(fh.fileno())
    if before is not None:
        _keep_owner_and_mode(temp, before)
    replace_file(temp, target)
    _fsync_parent(target.parent)


def _discard(temp: Path) -> None:
    """Remove a leftover temporary file without hiding what went wrong.

    Called from ``finally``: an error raised here would replace the one being reported,
    and would skip releasing the config lock.
    """
    try:
        temp.unlink(missing_ok=True)
    except OSError:
        pass  # best effort: a leftover temp file must not mask the real error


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
        with _naming(p):
            target.parent.mkdir(parents=True, exist_ok=True)
            before = _writable_stat(target) if target.exists() else None
            temp_path = _temp_beside(target)
            name = str(temp_path)
            if before is not None:
                temp_path.write_bytes(target.read_bytes())
            else:
                temp_path.unlink()
            try:
                description = _set_config_key_unlocked(
                    temp_path, section, key, value, quote=quote
                )
            except ConfigEditValidationError as exc:
                raise ConfigEditValidationError(str(exc).replace(name, str(p))) from None
            install_file(temp_path, target, before)
        return description.replace(name, str(p))
    finally:
        if temp_path is not None:
            _discard(temp_path)
        lock.release()


def _writable_stat(path: Path) -> os.stat_result:
    """``stat`` of a file about to be replaced, refusing one marked read-only.

    A rename goes over a read-only file on POSIX, where writing into it would not.
    """
    if not os.access(path, os.W_OK):
        raise PermissionError(errno.EACCES, READ_ONLY, str(path))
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
    """Replace *path* with *text* all at once, keeping its mode, owner and any symlink to it.

    A read-only file is refused with ``PermissionError``; any other failure to save raises
    :class:`WriteFailedError`. Either way the old content is left as it was.
    """

    target = Path(os.path.realpath(path))
    with _naming(path):
        target.parent.mkdir(parents=True, exist_ok=True)
        before = _writable_stat(target) if target.exists() else None
        temp = _temp_beside(target)
        try:
            if before is None:
                temp.unlink()  # mkstemp made it 0600; a new file gets the usual mode
            newline = _crlf_newline(target)
            if newline:
                text = text.replace(newline, "\n")  # or it would be written as \r\r\n
            temp.write_text(text, encoding="utf-8", newline=newline)
            install_file(temp, target, before)
        finally:
            _discard(temp)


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
        with _naming(path):
            before = _writable_stat(p) if p.exists() else None
            temp_path = _temp_beside(p)
            if before is not None:
                temp_path.write_bytes(p.read_bytes())
            else:
                # The single-key editor distinguishes a missing file from an empty existing
                # one so the first section starts at byte 0 rather than after a blank line.
                temp_path.unlink()

            descriptions: list[str] = []
            try:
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
            except ConfigEditValidationError:
                # Name the user's file, not the temporary copy the edit was tried on.
                raise ConfigEditValidationError(_unparseable_refusal(p)) from None

            # Parse the complete candidate before the target path becomes visible. Through
            # `tomlio` rather than `tomllib` directly: a value nested past the recursion limit
            # must surface as the `TOMLDecodeError` callers handle, not as `RecursionError`.
            tomlio.loads(temp_path.read_text(encoding="utf-8-sig"))
            if validate is not None:
                validate(temp_path)

            install_file(temp_path, p, before)
            return tuple(descriptions)
    finally:
        if temp_path is not None:
            _discard(temp_path)
        lock.release()


def _replace_table_array(text: str, name: str, entries: Iterable[Iterable[tuple[str, str]]]) -> str:
    """``text`` with every ``[[name]]`` table removed and ``entries`` appended. Pure.

    A block is its ``[[name]]`` header and the key lines under it, so a comment above the
    *following* section is left where it was. Entries go at the end: an array of tables is a
    sub-table of its parent, and TOML allows it to be defined after unrelated sections.
    """
    if text and not text.endswith("\n"):
        text += "\n"
    header_re = _header_pattern(name, array=True)
    # By statement, not by line: a multi-line value belongs to its block, and a
    # "[[name]]" inside a multi-line string is not a header. A block is its header and
    # the key statements under it; blank and comment lines *between* keys belong to it,
    # trailing ones sit above whatever comes next and are not ours to delete.
    doomed: list[tuple[int, int]] = []
    inside = False
    for start, end in _statements(text):
        statement = text[start:end]
        bare = statement.strip()
        if header_re.fullmatch(statement):
            doomed.append((start, end + 1))
            inside = True
        elif bare.startswith("["):
            inside = False
        elif inside and bare and not bare.startswith("#"):
            doomed[-1] = (doomed[-1][0], end + 1)
    kept = text
    for start, end in reversed(doomed):
        kept = kept[:start] + kept[end:]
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
    try:
        with _naming(path):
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
        replace_text_atomic(path, candidate)
        return f"set {len(planned)} [[{name}]] table(s)"
    finally:
        lock.release()
