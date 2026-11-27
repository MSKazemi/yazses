"""SSH tunnel manager for YazSes remote voice forwarding (cap-001).

Spawns an SSH process with a *local* port forward and starts the agent on the far host:

    ssh -T -o ExitOnForwardFailure=yes -L 127.0.0.1:9875:127.0.0.1:9875 [-i key] [-p port] host
        yazses-agent --listen 9875 --token-stdin

The daemon's local injector routes to RemoteInjectorProxy (local_proxy.py), which sends
JSON-RPC inject() calls to 127.0.0.1:9875 here; ssh carries them to the remote yazses-agent.

Loopback TCP is not private: every account on either machine can connect to it. So each
session has a random token, handed to the agent on its stdin (never in an argument list,
which other users can read) and attached to every request by the proxy. ``connect``
returns only after the agent has said it is listening, so nothing is sent while the port
at either end could belong to somebody else.
"""
from __future__ import annotations

import logging
import shutil
import subprocess
import threading
import time
from collections import deque
from typing import IO

log = logging.getLogger(__name__)

_AGENT_PORT = 9875

#: What ``yazses-agent`` logs once its port is bound. ``connect`` waits for it, so the
#: agent (``remote/agent.py``) takes the text from here and the two cannot drift.
READY_MESSAGE = "yazses-agent listening on 127.0.0.1:%d"

#: How long ``connect`` waits for that line: SSH authentication plus the agent's start-up.
_READY_TIMEOUT_S = 60.0
_READY_POLL_S = 0.1
_STDERR_TAIL_LINES = 20


def host_problem(host: str) -> str:
    """Why *host* cannot be passed to ``ssh`` as a destination, or ``""``. Pure.

    The destination is one argv entry, so no shell is involved -- but ``ssh`` reads an
    entry beginning with ``-`` as an *option*, and some options run local programs.
    """
    if not host:
        return "host is required"
    if host.startswith("-"):
        return "host must not start with '-'"
    if any(ch.isspace() or not ch.isprintable() for ch in host):
        return "host must not contain spaces or control characters"
    return ""


class RemoteForwarder:
    """Manages the SSH tunnel to a remote yazses-agent."""

    def __init__(self, agent_port: int = _AGENT_PORT) -> None:
        self._agent_port = agent_port
        self._process: subprocess.Popen | None = None
        self._connected = False
        self._monitor_thread: threading.Thread | None = None
        self._stopping = False
        self._token = ""

    @property
    def token(self) -> str:
        """The secret this session's agent requires on every request."""
        return self._token

    def connect(
        self,
        host: str,
        port: int = 22,
        key_file: str = "",
        *,
        ready_timeout_s: float = _READY_TIMEOUT_S,
    ) -> None:
        """Establish the SSH tunnel to host and wait until the remote agent is listening.

        Raises FileNotFoundError if ssh is not installed.
        Raises RuntimeError if the host is unusable or the tunnel fails to start.
        """
        problem = host_problem(host)
        if problem:
            raise RuntimeError(f"Invalid remote host: {problem}")
        if not shutil.which("ssh"):
            raise FileNotFoundError(
                "ssh is not installed or not on PATH. "
                "Install OpenSSH (e.g. 'sudo apt install openssh-client')."
            )
        if self._connected:
            log.warning("RemoteForwarder.connect() called while already connected; reconnecting")
            self.disconnect()

        # Imported here: the daemon imports this module on every start, and remote mode
        # is off by default.
        import secrets

        self._token = secrets.token_urlsafe(32)
        cmd = [
            "ssh",
            # No pseudo-terminal: it would echo the token and merge the two output streams.
            "-T",
            "-o", "ExitOnForwardFailure=yes",
            "-o", "StrictHostKeyChecking=accept-new",
            # Our own connection, never a shared master: otherwise the forwarded port
            # could outlive `disconnect()`.
            "-o", "ControlPath=none",
        ]
        if key_file:
            cmd += ["-i", key_file]
        if port != 22:
            cmd += ["-p", str(port)]
        cmd += [
            "-L", f"127.0.0.1:{self._agent_port}:127.0.0.1:{self._agent_port}",
            host,
            "yazses-agent", "--listen", str(self._agent_port), "--token-stdin",
        ]

        log.info("RemoteForwarder: spawning %s", " ".join(cmd))
        self._stopping = False
        # stdin stays open for the life of the session: the agent exits when it closes.
        process = subprocess.Popen(
            cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
        )
        self._process = process
        try:
            if process.stdin is not None:
                process.stdin.write((self._token + "\n").encode("ascii"))
                process.stdin.flush()
        except OSError:
            log.debug("ssh closed its input before the token was sent", exc_info=True)
        self._wait_until_ready(process, ready_timeout_s)

        self._connected = True
        self._monitor_thread = threading.Thread(target=self._monitor, daemon=True)
        self._monitor_thread.start()
        log.info("RemoteForwarder: connected to %s (pid=%d)", host, process.pid)

    def _wait_until_ready(self, process: subprocess.Popen, timeout_s: float) -> None:
        """Return once the agent reports it is listening; raise RuntimeError otherwise."""
        ready = threading.Event()
        tail: deque[str] = deque(maxlen=_STDERR_TAIL_LINES)
        reader = threading.Thread(
            target=self._drain_stderr,
            args=(process.stderr, READY_MESSAGE % self._agent_port, ready, tail),
            name="remote-ssh-stderr",
            daemon=True,
        )
        reader.start()
        deadline = time.monotonic() + timeout_s
        while not ready.wait(_READY_POLL_S):
            if process.poll() is not None:
                reader.join(timeout=1.0)
                if ready.is_set():
                    break
                said = "\n".join(tail).strip()
                if "unrecognized arguments" in said:
                    said += "\nUpgrade YazSes on the remote host to match this machine."
                self.disconnect()
                raise RuntimeError(f"SSH tunnel failed to start: {said}")
            if self._stopping or time.monotonic() >= deadline:
                self.disconnect()
                raise RuntimeError(
                    "SSH tunnel failed to start: the remote yazses-agent did not report "
                    f"that it was listening within {timeout_s:.0f}s"
                )

    @staticmethod
    def _drain_stderr(
        stream: IO[bytes] | None,
        marker: str,
        ready: threading.Event,
        tail: deque[str],
    ) -> None:
        """Read ssh's stderr to its end, so the agent can never block on a full pipe."""
        if stream is None:
            return
        try:
            for raw in iter(stream.readline, b""):
                line = raw.decode(errors="replace").rstrip()
                tail.append(line)
                if marker in line:
                    ready.set()
                log.debug("ssh: %s", line)
        except (OSError, ValueError):  # the pipe was closed under us
            log.debug("stopped reading ssh's stderr", exc_info=True)

    def disconnect(self) -> None:
        """Tear down the SSH tunnel."""
        self._stopping = True
        self._connected = False
        if self._process and self._process.poll() is None:
            self._process.terminate()
            try:
                self._process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self._process.kill()
        self._process = None
        log.info("RemoteForwarder: disconnected")

    def is_connected(self) -> bool:
        return self._connected and (self._process is not None) and (self._process.poll() is None)

    def _monitor(self) -> None:
        """Watch the SSH process; update _connected flag if it exits."""
        while not self._stopping:
            if self._process and self._process.poll() is not None:
                if not self._stopping:
                    log.warning("RemoteForwarder: SSH process exited unexpectedly")
                self._connected = False
                break
            time.sleep(1.0)
