"""Text tripwires for two Android build protections; this suite cannot run Gradle."""

from __future__ import annotations

import re
from pathlib import Path

ANDROID = Path(__file__).resolve().parent.parent / "android"


def test_play_services_is_a_banned_dependency() -> None:
    text = (ANDROID / "gradle/privacy.gradle.kts").read_text(encoding="utf-8")
    banned = text.split("val bannedArtefacts = listOf(", 1)[1].split("\n)", 1)[0]
    assert '"com.google.android.gms"' in banned


def test_the_wrapper_pins_the_distribution_checksum() -> None:
    text = (ANDROID / "gradle/wrapper/gradle-wrapper.properties").read_text(encoding="utf-8")
    assert re.search(r"^distributionSha256Sum=[0-9a-f]{64}$", text, re.MULTILINE)
