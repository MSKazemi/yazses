"""An artifact with no line in SHA256SUMS.txt must fail the release check."""
from __future__ import annotations

import hashlib
import importlib.util
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent


def _load(monkeypatch: pytest.MonkeyPatch, listed: list[str]):
    spec = importlib.util.spec_from_file_location(
        "verify_release_assets_unlisted", ROOT / "scripts" / "verify-release-assets.py"
    )
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    attached = ["a.deb", "b.exe", "a.deb.intoto.jsonl", "SHA256SUMS.txt"]
    digest = hashlib.sha256(b"x").hexdigest()

    def gh(*args: str) -> str:
        if args[1] == "view":
            return json.dumps(
                {"assets": [{"name": n, "updatedAt": "2026-01-01T00:00:00Z"} for n in attached]}
            )
        target = Path(args[args.index("-O") + 1])
        if args[args.index("-p") + 1] == "SHA256SUMS.txt":
            target.write_text("".join(f"{digest}  {n}\n" for n in listed), encoding="utf-8")
        else:
            target.write_bytes(b"x")
        return ""

    monkeypatch.setattr(mod, "_gh", gh)
    return mod


@pytest.mark.parametrize("mode", [[], ["--deep"]])
def test_an_unlisted_artifact_fails(monkeypatch, capsys, mode) -> None:
    mod = _load(monkeypatch, ["a.deb"])
    monkeypatch.setattr("sys.argv", ["verify-release-assets.py", "v1", *mode])
    assert mod.main() == 1
    assert "b.exe" in capsys.readouterr().out


@pytest.mark.parametrize("mode", [[], ["--deep"]])
def test_a_fully_listed_release_passes(monkeypatch, mode) -> None:
    mod = _load(monkeypatch, ["a.deb", "b.exe"])
    monkeypatch.setattr("sys.argv", ["verify-release-assets.py", "v1", *mode])
    assert mod.main() == 0
