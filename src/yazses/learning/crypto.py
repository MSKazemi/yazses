"""Machine-bound encryption for the learning corpus.

A single 256-bit key is generated on first use and stored at
``<data_dir>/corpus.key`` with ``0600`` permissions (the SSH-key model): the
daemon can read it without prompting, but it is not world/group readable and is
not synced to any cloud. This protects the captured audio and transcripts
against casual access and accidental sync — not against a determined local
attacker who already has the user's read access.

Encryption is AES-256-GCM (authenticated): a fresh 12-byte nonce is generated
per message and prepended to the ciphertext, so tampering is detected on decrypt.

A key is only created while nothing on disk is encrypted with an earlier one. Making one
over existing data would leave that data unreadable and take the place the old key has to
be restored to.
"""
from __future__ import annotations

import logging
import os
import sqlite3
import tempfile
from pathlib import Path

log = logging.getLogger(__name__)

_KEY_FILENAME = "corpus.key"
_KEY_BYTES = 32  # AES-256
_NONCE_BYTES = 12  # GCM standard nonce size


def encrypted_data(data_dir: Path, participants_dir: str = "") -> list[str]:
    """What on disk was encrypted with the key: the corpus and enrolled voiceprints.

    ``participants_dir`` is ``[meeting] participants_dir``; the default directory under
    ``data_dir`` is always looked at. A database that cannot be read counts as data.
    """
    found = []
    if _has_events(data_dir / "corpus.db"):
        found.append("corpus.db")
    if any((data_dir / "clips").glob("*.wav.enc")):
        found.append("clips/")
    if (data_dir / "voiceprint.enc").exists():
        found.append("voiceprint.enc")
    directories = [data_dir / "participants"]
    if participants_dir:
        directories.append(Path(participants_dir).expanduser())
    found += [f"{d}{os.sep}*.vp" for d in directories if any(d.glob("*.vp"))]
    return found


def _has_events(db: Path) -> bool:
    try:
        if not db.stat().st_size:
            return False
    except FileNotFoundError:
        return False
    try:
        conn = sqlite3.connect(f"{db.resolve().as_uri()}?mode=ro", uri=True)
        try:
            table = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'events'"
            ).fetchone()
            return bool(table and conn.execute("SELECT 1 FROM events LIMIT 1").fetchone())
        finally:
            conn.close()
    except sqlite3.Error:
        return True


def load_or_create_key(data_dir: Path, participants_dir: str = "") -> bytes:
    """Return the corpus key, creating it (and ``data_dir``) on first use.

    The directory is created ``0700`` and the key file ``0600``. The key appears under its
    name only once it is complete, and an existing key is never overwritten, so a crash or
    a second process creating it cannot leave a short key or replace one already in use.
    An empty key file (what an interrupted first run used to leave) is replaced, since it
    stopped every later start.

    Raises :class:`MissingKeyError` instead of creating a key when
    :func:`encrypted_data` finds something an earlier key encrypted.
    """
    data_dir.mkdir(parents=True, exist_ok=True)
    # Tighten perms even if the directory already existed with looser bits.
    os.chmod(data_dir, 0o700)
    key_file = data_dir / _KEY_FILENAME

    if key_file.exists():
        existing = key_file.read_bytes()
        if existing:
            return existing

    if found := encrypted_data(data_dir, participants_dir):
        # Another process may have made the key and written with it since the look above.
        if has_key(data_dir):
            return key_file.read_bytes()
        raise MissingKeyError(data_dir, found)
    if key_file.exists() and not key_file.stat().st_size:
        log.warning("%s is empty; creating a new key.", key_file)
        key_file.unlink(missing_ok=True)

    key = os.urandom(_KEY_BYTES)
    # mkstemp creates the file 0600 and in binary mode (no CRLF translation on Windows,
    # which would expand a 0x0A byte in the random key and corrupt it to 33+ bytes).
    fd, tmp = tempfile.mkstemp(dir=data_dir, prefix=f".{_KEY_FILENAME}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(key)
            fh.flush()
            os.fsync(fh.fileno())
        try:
            os.link(tmp, key_file)  # atomic, and fails if the key already exists
        except FileExistsError:
            return key_file.read_bytes()
        except OSError:
            # A filesystem without hard links (FAT, some network mounts).
            if key_file.exists():
                return key_file.read_bytes()
            os.replace(tmp, key_file)
    finally:
        Path(tmp).unlink(missing_ok=True)
    os.chmod(key_file, 0o600)
    return key


def has_key(data_dir: Path) -> bool:
    """True when a non-empty key file is on disk."""
    try:
        return (data_dir / _KEY_FILENAME).stat().st_size > 0
    except OSError:
        return False


class BadKeyError(ValueError):
    """The key is not a usable AES-256 key."""


class MissingKeyError(BadKeyError):
    """There is no key, and data encrypted with the old one is still on disk."""

    def __init__(self, data_dir: Path, found: list[str]) -> None:
        advice = [f"Restore {_KEY_FILENAME} from a backup, or delete that data:"]
        if any(name in ("corpus.db", "clips/") for name in found):
            advice.append("`yazses corpus destroy --i-mean-it` for the corpus;")
        if any(name.endswith((".enc", ".vp")) and "clips" not in name for name in found):
            advice.append("remove the voiceprint files by hand and enroll again;")
        super().__init__(
            f"{_KEY_FILENAME} is missing from {data_dir}, and data encrypted with it is "
            f"still there ({', '.join(found)}). No new key was made and nothing was "
            f"deleted. {' '.join(advice).rstrip(';')}."
        )


class Cipher:
    """AES-256-GCM encrypt/decrypt with a per-message random nonce."""

    def __init__(self, key: bytes) -> None:
        if len(key) != _KEY_BYTES:
            raise BadKeyError(f"key must be {_KEY_BYTES} bytes, got {len(key)}")
        # Imported here: the daemon imports this module on every start (the corpus
        # writer is built even when learning is off, and returns None), and the
        # cryptography bindings cost ~7 ms that a user who never opted in should not pay.
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM

        self._aead = AESGCM(key)

    def encrypt(self, plaintext: bytes) -> bytes:
        nonce = os.urandom(_NONCE_BYTES)
        return nonce + self._aead.encrypt(nonce, plaintext, None)

    def decrypt(self, blob: bytes) -> bytes:
        nonce, ct = blob[:_NONCE_BYTES], blob[_NONCE_BYTES:]
        return self._aead.decrypt(nonce, ct, None)

    def encrypt_str(self, text: str) -> bytes:
        return self.encrypt(text.encode("utf-8"))

    def decrypt_str(self, blob: bytes) -> str:
        return self.decrypt(blob).decode("utf-8")
