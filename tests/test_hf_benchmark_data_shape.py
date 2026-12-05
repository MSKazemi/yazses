"""The published Hugging Face benchmark tables under huggingface/benchmarks/ keep their shape.

The dataset card, the CSV tables, ``data/export-metadata.json`` and ``data/SHA256SUMS`` are
committed by hand-run export and read by people who verify them with ``sha256sum -c``. This
module checks what is already published, offline: every listed CSV exists and parses, headers
are non-empty and unique, every row has the header's width, the hashes match the bytes, the
metadata and the checksum file list exactly the files on disk, the card's configs and row counts
agree with the metadata, and no file carries a local absolute path or an e-mail address.

The checker is a pure function of a directory, so each rule is proven to fire by running it on a
deliberately broken copy in ``tmp_path``. Hashing and parsing normalise CRLF to LF first, so a
Windows checkout with ``core.autocrlf`` hashes the same bytes as the export (``.gitattributes``
pins these files to ``eol=lf``; the normalisation is a second line of defence).

Not covered here: the export's own determinism (the exporter is kept in a private repository)
and the sensitivity scan of the source archive (also private).
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import re
import shutil
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
BENCHMARKS = ROOT / "huggingface" / "benchmarks"
DATA = BENCHMARKS / "data"

METADATA_NAME = "export-metadata.json"
SUMS_NAME = "SHA256SUMS"

#: A local absolute path: a POSIX home, user, root, temp or var directory, or a Windows drive path.
ABSOLUTE_PATH = re.compile(r"(?<![\w.$])/(?:home|Users|root|tmp|var)/|(?<![A-Za-z])[A-Za-z]:\\")
EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}")
SUMS_LINE = re.compile(r"^([0-9a-f]{64})  (\S+)$")
CARD_CONFIG_FILE = re.compile(r"^\s+data_files: data/(\S+\.csv)\s*$", re.MULTILINE)
CARD_ROW_COUNT = re.compile(r"^\| `(\w+)` \| (\d+) \|", re.MULTILINE)


def _text(path: Path) -> str:
    """The file's text with CRLF folded to LF, so a Windows checkout reads as the export."""
    return path.read_bytes().decode("utf-8").replace("\r\n", "\n")


def _digest(path: Path) -> str:
    """SHA-256 of the file with CRLF folded to LF, the bytes the export hashed."""
    return hashlib.sha256(path.read_bytes().replace(b"\r\n", b"\n")).hexdigest()


def check_benchmark_data(data: Path) -> list[str]:
    """Return one ``"rule: detail"`` string per violation; an empty list means the data is well formed.

    ``data`` is a ``data/`` directory. The dataset card is read from its parent's ``README.md``.
    """
    problems: list[str] = []
    meta_path = data / METADATA_NAME
    sums_path = data / SUMS_NAME
    csvs = sorted(p.name for p in data.glob("*.csv"))

    try:
        meta = json.loads(_text(meta_path))
    except (OSError, ValueError) as exc:
        return [f"metadata-unreadable: {METADATA_NAME}: {exc}"]
    tables = meta.get("tables", {})
    listed = {t["file"] for t in tables.values()}

    for name in sorted(listed - set(csvs)):
        problems.append(f"missing-file: metadata lists {name} but it is not in {data.name}/")
    for name in sorted(set(csvs) - listed):
        problems.append(f"unlisted-file: {name} is not listed in {METADATA_NAME}")

    for table, info in sorted(tables.items()):
        path = data / info["file"]
        if not path.is_file():
            continue
        rows = list(csv.reader(io.StringIO(_text(path))))
        if not rows or not rows[0]:
            problems.append(f"empty-header: {path.name} has no header row")
            continue
        header = rows[0]
        if any(not column.strip() for column in header):
            problems.append(f"empty-header: {path.name} has an empty column name")
        if len(set(header)) != len(header):
            problems.append(f"duplicate-header: {path.name} repeats a column name")
        for number, row in enumerate(rows[1:], start=2):
            if len(row) != len(header):
                problems.append(
                    f"ragged-row: {path.name} line {number} has {len(row)} cells, header has {len(header)}"
                )
        if header != info["columns"]:
            problems.append(f"columns-mismatch: {table} header differs from {METADATA_NAME}")
        if len(rows) - 1 != info["rows"]:
            problems.append(f"row-count-mismatch: {table} has {len(rows) - 1} rows, metadata says {info['rows']}")
        if _digest(path) != info["sha256"]:
            problems.append(f"hash-mismatch-metadata: {path.name} differs from its sha256 in {METADATA_NAME}")

    if sorted(meta.get("row_counts", {})) != sorted(tables):
        problems.append("row-counts-keys: row_counts and tables name different configs")
    for table, count in meta.get("row_counts", {}).items():
        if table in tables and tables[table]["rows"] != count:
            problems.append(f"row-counts-mismatch: {table} row_counts={count} but tables={tables[table]['rows']}")

    try:
        sums_lines = _text(sums_path).splitlines()
    except OSError as exc:
        return problems + [f"sha256sums-unreadable: {SUMS_NAME}: {exc}"]
    sums: dict[str, str] = {}
    for line in sums_lines:
        match = SUMS_LINE.match(line)
        if match is None:
            problems.append(f"malformed-sha256sums-line: {line!r}")
            continue
        sums[match.group(2)] = match.group(1)
    expected = set(csvs) | {METADATA_NAME}
    for name in sorted(expected - set(sums)):
        problems.append(f"unlisted-in-sha256sums: {name} has no line in {SUMS_NAME}")
    for name, digest in sorted(sums.items()):
        path = data / name
        if not path.is_file():
            problems.append(f"missing-file-in-sha256sums: {SUMS_NAME} lists {name} but it is absent")
        elif _digest(path) != digest:
            problems.append(f"hash-mismatch-sha256sums: {name} differs from its line in {SUMS_NAME}")

    card = data.parent / "README.md"
    if card.is_file():
        card_text = _text(card)
        referenced = CARD_CONFIG_FILE.findall(card_text)
        for name in sorted(set(referenced) - set(csvs)):
            problems.append(f"card-config-missing: the card names data/{name}, which is absent")
        for name in sorted(set(csvs) - set(referenced)):
            problems.append(f"card-config-unlisted: {name} has no config in the card")
        card_rows = {table: int(n) for table, n in CARD_ROW_COUNT.findall(card_text)}
        for table, info in sorted(tables.items()):
            if table in card_rows and card_rows[table] != info["rows"]:
                problems.append(f"card-row-count: the card says {card_rows[table]} rows for {table}, metadata {info['rows']}")
    else:
        problems.append("card-missing: no README.md beside the data directory")

    for path in [*(data / name for name in csvs), meta_path, card]:
        if not path.is_file():
            continue
        for number, line in enumerate(_text(path).splitlines(), start=1):
            if ABSOLUTE_PATH.search(line):
                problems.append(f"absolute-path: {path.name} line {number} names a local absolute path")
            if EMAIL.search(line):
                problems.append(f"email-address: {path.name} line {number} contains an e-mail address")
    return problems


def _fires(problems: list[str], rule: str) -> bool:
    return any(p.startswith(rule + ":") for p in problems)


@pytest.fixture
def copy(tmp_path: Path) -> Path:
    """A throw-away copy of the published benchmarks tree; returns its data directory."""
    shutil.copytree(BENCHMARKS, tmp_path / "benchmarks")
    return tmp_path / "benchmarks" / "data"


def test_the_published_benchmark_data_passes_every_rule() -> None:
    assert check_benchmark_data(DATA) == []


def test_a_crlf_checkout_of_the_published_data_passes(copy: Path) -> None:
    for path in copy.parent.rglob("*"):
        if path.is_file():
            path.write_bytes(path.read_bytes().replace(b"\n", b"\r\n"))
    assert check_benchmark_data(copy) == []


def test_a_missing_listed_csv_fires(copy: Path) -> None:
    (copy / "beam_sweep.csv").unlink()
    assert _fires(check_benchmark_data(copy), "missing-file")


def test_an_unlisted_csv_fires(copy: Path) -> None:
    (copy / "extra.csv").write_text("a,b\n1,2\n", encoding="utf-8")
    assert _fires(check_benchmark_data(copy), "unlisted-file")


def test_an_empty_header_fires(copy: Path) -> None:
    path = copy / "vad_gate.csv"
    lines = _text(path).split("\n")
    lines[0] = ",".join([""] * len(lines[0].split(",")))
    path.write_text("\n".join(lines), encoding="utf-8", newline="\n")
    assert _fires(check_benchmark_data(copy), "empty-header")


def test_a_duplicate_header_column_fires(copy: Path) -> None:
    path = copy / "vad_gate.csv"
    lines = _text(path).split("\n")
    first = lines[0].split(",")
    lines[0] = ",".join(first + [first[0]])
    path.write_text("\n".join(lines), encoding="utf-8", newline="\n")
    assert _fires(check_benchmark_data(copy), "duplicate-header")


def test_a_ragged_row_fires(copy: Path) -> None:
    path = copy / "beam_sweep.csv"
    path.write_text(_text(path) + "x,y\n", encoding="utf-8", newline="\n")
    assert _fires(check_benchmark_data(copy), "ragged-row")


def test_a_changed_csv_byte_fires_both_hash_rules(copy: Path) -> None:
    path = copy / "command_grammar.csv"
    path.write_text(_text(path) + " ", encoding="utf-8", newline="\n")
    problems = check_benchmark_data(copy)
    assert _fires(problems, "hash-mismatch-metadata")
    assert _fires(problems, "hash-mismatch-sha256sums")


def test_a_wrong_checksum_line_fires(copy: Path) -> None:
    path = copy / SUMS_NAME
    text = _text(path)
    path.write_text(text.replace(text.split("  ")[0], "0" * 64, 1), encoding="utf-8", newline="\n")
    assert _fires(check_benchmark_data(copy), "hash-mismatch-sha256sums")


def test_a_file_missing_from_the_checksums_fires(copy: Path) -> None:
    path = copy / SUMS_NAME
    kept = [line for line in _text(path).splitlines() if not line.endswith("vad_gate.csv")]
    path.write_text("\n".join(kept) + "\n", encoding="utf-8", newline="\n")
    assert _fires(check_benchmark_data(copy), "unlisted-in-sha256sums")


def test_a_checksum_line_for_an_absent_file_fires(copy: Path) -> None:
    (copy / SUMS_NAME).write_text(_text(copy / SUMS_NAME) + "a" * 64 + "  ghost.csv\n", encoding="utf-8", newline="\n")
    assert _fires(check_benchmark_data(copy), "missing-file-in-sha256sums")


def test_a_malformed_checksum_line_fires(copy: Path) -> None:
    (copy / SUMS_NAME).write_text(_text(copy / SUMS_NAME) + "not a checksum line\n", encoding="utf-8", newline="\n")
    assert _fires(check_benchmark_data(copy), "malformed-sha256sums-line")


def test_a_home_directory_path_in_a_csv_fires(copy: Path) -> None:
    path = copy / "vad_gate.csv"
    header = _text(path).splitlines()[0]
    path.write_text(_text(path) + "/home/alice/" + ",x" * (len(header.split(",")) - 1) + "\n", encoding="utf-8", newline="\n")
    assert _fires(check_benchmark_data(copy), "absolute-path")


def test_a_windows_drive_path_in_the_metadata_fires(copy: Path) -> None:
    path = copy / METADATA_NAME
    path.write_text(_text(path).replace('"schema_version": "2"', '"schema_version": "C:\\\\Users\\\\a"', 1), encoding="utf-8", newline="\n")
    assert _fires(check_benchmark_data(copy), "absolute-path")


def test_an_email_address_fires(copy: Path) -> None:
    path = copy / "persian_asr.csv"
    header = _text(path).splitlines()[0]
    path.write_text(_text(path) + "alice@example.org" + ",x" * (len(header.split(",")) - 1) + "\n", encoding="utf-8", newline="\n")
    assert _fires(check_benchmark_data(copy), "email-address")


def test_a_row_count_that_disagrees_with_the_metadata_fires(copy: Path) -> None:
    path = copy / "latency_decode.csv"
    lines = _text(path).splitlines()
    path.write_text("\n".join(lines[:-1]) + "\n", encoding="utf-8", newline="\n")
    assert _fires(check_benchmark_data(copy), "row-count-mismatch")


def test_a_card_config_naming_an_absent_csv_fires(copy: Path) -> None:
    card = copy.parent / "README.md"
    card.write_text(_text(card).replace("data/vad_gate.csv", "data/vad_gates.csv", 1), encoding="utf-8", newline="\n")
    problems = check_benchmark_data(copy)
    assert _fires(problems, "card-config-missing")
    assert _fires(problems, "card-config-unlisted")


def test_a_card_row_count_that_disagrees_with_the_metadata_fires(copy: Path) -> None:
    card = copy.parent / "README.md"
    card.write_text(_text(card).replace("| `vad_gate` | 1 |", "| `vad_gate` | 9 |", 1), encoding="utf-8", newline="\n")
    assert _fires(check_benchmark_data(copy), "card-row-count")
