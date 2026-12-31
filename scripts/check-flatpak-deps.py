#!/usr/bin/env python3
"""Fail on a Flatpak dependency list whose wheels install but cannot be imported.

pip accepts the pins in ``packaging/flatpak/python3-yazses.json`` one wheel at a
time, so the build passes with a pair that breaks at import. The one that did:
onnxruntime before 1.19 is compiled against NumPy 1 and fails to import under
NumPy 2, which takes faster-whisper's VAD with it.

Standard library only: the Flatpak ``generate`` job runs it on a bare runner.

Usage: ``python3 scripts/check-flatpak-deps.py [FILE]``
"""

from __future__ import annotations

import json
import pathlib
import sys

DEFAULT = pathlib.Path(__file__).resolve().parents[1] / "packaging/flatpak/python3-yazses.json"


def wheel_versions(document: dict) -> dict[str, str]:
    """``{distribution: version}`` for every wheel in a req2flatpak module."""
    versions = {}
    for source in document["sources"]:
        filename = source["url"].rsplit("/", 1)[-1]
        if filename.endswith(".whl"):
            name, version = filename.split("-")[:2]
            versions[name.lower().replace("_", "-")] = version
    return versions


def _release(version: str) -> tuple[int, int]:
    major, minor = version.split(".")[:2]
    return int(major), int(minor)


def problems(versions: dict[str, str]) -> list[str]:
    """What is wrong with this set of pins. Empty when nothing is."""
    missing = [name for name in ("numpy", "onnxruntime") if name not in versions]
    if missing:
        return [f"no wheel for: {', '.join(missing)}"]
    numpy, ort = versions["numpy"], versions["onnxruntime"]
    if _release(numpy) >= (2, 0) and _release(ort) < (1, 19):
        return [
            f"onnxruntime {ort} cannot be imported with numpy {numpy} "
            "(NumPy 2 needs onnxruntime 1.19 or newer)"
        ]
    return []


def main(argv: list[str]) -> int:
    path = pathlib.Path(argv[0]) if argv else DEFAULT
    found = problems(wheel_versions(json.loads(path.read_text(encoding="utf-8"))))
    for problem in found:
        print(f"{path.name}: {problem}", file=sys.stderr)
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
