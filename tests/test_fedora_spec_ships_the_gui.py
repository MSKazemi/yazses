"""The RPM ships a Settings menu entry, so it must install the extra that carries Qt."""

from __future__ import annotations

import re
from pathlib import Path

SPEC = Path(__file__).resolve().parent.parent / "packaging" / "fedora" / "yazses.spec"


def test_the_rpm_installs_the_desktop_extra():
    text = SPEC.read_text(encoding="utf-8")
    assert "yazses-settings.desktop" in text
    installs = [
        line
        for line in text.splitlines()
        if re.search(r"""pip install\s+['"]?\.(\[[^\]]*\])?['"]?(\s|$)""", line)
        and not line.lstrip().startswith("#")
    ]
    assert installs, "the spec no longer installs the project with pip"
    assert all("[desktop]" in line for line in installs), installs
