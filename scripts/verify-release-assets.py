#!/usr/bin/env python3
"""Check that a release's SHA256SUMS.txt actually describes the assets it ships.

v2.32.0 published a checksum that matched **neither** Windows installer. The release had
been run twice for the same tag; on the second run every asset already existed from the
first, so `checksums.yml`'s "wait for assets to appear" loop -- which counts *names* --
was satisfied immediately, hashed the previous run's binaries, and the still-running
Windows build overwrote them two to three minutes later. The .deb and .dmg matched only
because their builds happened to finish ten seconds before the hashing step.

Windows builds are unsigned, so SHA256SUMS.txt is the only integrity signal a Windows user
has, and `docs/code-signing.md` tells them to check it. A wrong hash there reads as
"your download was corrupted or tampered with".

Every artifact must have a line in SHA256SUMS.txt; one without fails either mode.
Then two checks, cheapest first:

* **--quick** (default) compares each asset's `updatedAt` against SHA256SUMS.txt's. Any
  asset written *after* the checksum file cannot be described by it. One API call and
  one download, of SHA256SUMS.txt itself. Validated against five releases: it predicted the two v2.32.0 mismatches and
  v2.31.0's match, and hashing confirmed all three.
* **--deep** downloads every asset and hashes it. Slow and bandwidth-heavy, but it is the
  only check that cannot be fooled -- verify the *artifact*, never the file the same
  machinery generated alongside it.

Maintainer tooling, deliberately not in `src/yazses/`: ADR-019's egress inventory fails the
build on a new outbound call inside the package.

    scripts/verify-release-assets.py v2.32.0
    scripts/verify-release-assets.py v2.32.0 --deep
"""
from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
import tempfile
from pathlib import Path

SUMS = "SHA256SUMS.txt"
#: `.yazpack` and `-packs.json` are the ADR-028 add-on packs and their index; the app
#: cross-checks a pack against SHA256SUMS.txt, so a stale line there blocks the install.
#: `.mcpb` is the ADR-032 MCP bundle `release.yml` builds from the tag.
ARTIFACT_SUFFIXES = (".exe", ".dmg", ".deb", ".yazpack", "-packs.json", ".mcpb")


def _gh(*args: str) -> str:
    out = subprocess.run(["gh", *args], capture_output=True, text=True, check=False)
    if out.returncode != 0:
        raise SystemExit(f"gh failed: {' '.join(args)}\n{out.stderr.strip()}")
    return out.stdout


def assets(tag: str) -> list[dict]:
    return json.loads(_gh("release", "view", tag, "--json", "assets"))["assets"]


def quick(tag: str) -> list[str]:
    """Assets written after SHA256SUMS.txt -- it cannot possibly describe them."""
    rows = assets(tag)
    sums = next((a for a in rows if a["name"] == SUMS), None)
    if sums is None:
        raise SystemExit(f"{tag}: no {SUMS} asset -- nothing to verify against")
    return sorted(a["name"] for a in rows
                  if a["name"].endswith(ARTIFACT_SUFFIXES) and a["updatedAt"] > sums["updatedAt"])


def _published(tag: str, directory: Path) -> dict[str, str]:
    """Download SHA256SUMS.txt and return its ``{asset name: hash}`` lines."""
    path = directory / SUMS
    _gh("release", "download", tag, "-p", SUMS, "-O", str(path), "--clobber")
    published = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        parts = line.split()
        if len(parts) == 2:
            published[parts[1]] = parts[0].lower()
    return published


def unlisted(tag: str) -> list[str]:
    """Attached artifacts with no line in SHA256SUMS.txt -- nobody can verify them."""
    with tempfile.TemporaryDirectory() as td:
        published = _published(tag, Path(td))
    return sorted(a["name"] for a in assets(tag)
                  if a["name"].endswith(ARTIFACT_SUFFIXES) and a["name"] not in published)


def deep(tag: str) -> tuple[list[str], list[str]]:
    """Download every artifact and hash it. Returns (matched, mismatched)."""
    with tempfile.TemporaryDirectory() as td:
        d = Path(td)
        published = _published(tag, d)

        ok, bad = [], []
        for name, want in sorted(published.items()):
            if not name.endswith(ARTIFACT_SUFFIXES):
                continue
            target = d / "asset.bin"
            _gh("release", "download", tag, "-p", name, "-O", str(target), "--clobber")
            h = hashlib.sha256()
            with target.open("rb") as fh:
                for chunk in iter(lambda: fh.read(1 << 20), b""):
                    h.update(chunk)
            (ok if h.hexdigest() == want else bad).append(name)
            target.unlink(missing_ok=True)
        return ok, bad


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("tag")
    ap.add_argument("--deep", action="store_true", help="download and hash every artifact")
    a = ap.parse_args()

    stale = quick(a.tag)
    if stale:
        print(f"FAIL {a.tag}: written AFTER {SUMS}, so it cannot describe them:")
        for n in stale:
            print(f"       {n}")
    else:
        print(f"ok   {a.tag}: no artifact is newer than {SUMS}")

    missing = unlisted(a.tag)
    if missing:
        print(f"FAIL {a.tag}: no line in {SUMS}, so they cannot be verified:")
        for n in missing:
            print(f"       {n}")
    else:
        print(f"ok   {a.tag}: every artifact has a line in {SUMS}")

    if not a.deep:
        return 1 if (stale or missing) else 0

    ok, bad = deep(a.tag)
    for n in ok:
        print(f"  MATCH    {n}")
    for n in bad:
        print(f"  MISMATCH {n}")
    if bad:
        print(f"\nFAIL {a.tag}: {len(bad)} artifact(s) do not match {SUMS}")
    return 1 if (bad or stale or missing) else 0


if __name__ == "__main__":
    sys.exit(main())
