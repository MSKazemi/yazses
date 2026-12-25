"""Flathub builds x86_64 and aarch64 unless `flathub.json` says otherwise.

The generated `python3-yazses.json` pins compiled wheels for particular architectures,
so the two files have to name the same set.
https://docs.flathub.org/docs/for-app-authors/maintenance
"""

from __future__ import annotations

import json
import re
from pathlib import Path

FLATPAK = Path(__file__).resolve().parents[1] / "packaging/flatpak"


def _pinned_wheel_arches() -> set[str]:
    """Architectures named by the platform tags of the compiled wheels."""
    sources = json.loads((FLATPAK / "python3-yazses.json").read_text(encoding="utf-8"))["sources"]
    arches: set[str] = set()
    for source in sources:
        name = source["url"].rsplit("/", 1)[-1]
        if not name.endswith(".whl"):
            continue
        platform_tag = name.removesuffix(".whl").rsplit("-", 1)[-1]
        if platform_tag == "any":
            continue
        found = re.findall(r"x86_64|aarch64", platform_tag)
        assert found, f"unrecognised architecture in {name}"
        arches.update(found)
    return arches


def test_flathub_builds_only_the_architectures_that_have_pinned_wheels():
    config = json.loads((FLATPAK / "flathub.json").read_text(encoding="utf-8"))
    pinned = _pinned_wheel_arches()
    assert pinned, "no compiled wheels found: the check would be vacuous"
    assert set(config["only-arches"]) == pinned
