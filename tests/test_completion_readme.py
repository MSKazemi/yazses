"""The install commands in contrib/completion/README.md must be able to write their target."""

from __future__ import annotations

from pathlib import Path

README = Path(__file__).resolve().parents[1] / "contrib" / "completion" / "README.md"


def test_no_sudo_command_redirects_its_output():
    """``sudo cmd > /etc/x`` opens the file as the invoking user, not as root."""
    text = README.read_text(encoding="utf-8").replace("\\\n", " ")
    bad = [line for line in text.splitlines() if line.startswith("sudo ") and ">" in line]
    assert bad == []
