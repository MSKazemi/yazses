# PyInstaller spec file for YazSes (Windows).
#
# Produces a --onedir bundle at dist/YazSes/ that Inno Setup wraps into a
# self-contained installer. Both binaries dispatch by argv (--tray | --daemon
# | --cli); Inno Setup adds shortcuts that pass the right flag.
#
# TWO executables share one Analysis (so the ~400 MB of dependencies is
# collected once):
#   YazSesApp.exe   windowed  — tray and daemon; no console window to flash
#   yazses-cli.exe  console   — the CLI, reachable as `yazses` via a .cmd shim
#
# The split is not cosmetic. A GUI-subsystem binary has no stdout attached, so
# `YazSesApp.exe --cli doctor` prints nothing whatsoever; every diagnostic
# command (doctor, verify, status, logs, report) was unreachable on an .exe
# install.
#
# The windowed binary must NOT be named YazSes.exe, however obvious that name
# looks. Windows resolves a bare `yazses` through PATHEXT, which lists .EXE
# *before* .CMD, and NTFS is case-insensitive — so `YazSes.exe` answers to
# `yazses` and permanently shadows the yazses.cmd shim sitting in the same
# directory. That shipped: `yazses doctor` in PowerShell reached the windowed
# binary, printed nothing at all (no console), and crashed in a message box the
# moment any code touched sys.stdout, which is None there.
#
# Usage (from repo root, on Windows):
#     uv run pyinstaller packaging/windows/yazses.spec --clean --noconfirm

# ruff: noqa
# mypy: ignore-errors

from __future__ import annotations

from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files, collect_submodules, copy_metadata

REPO = Path(SPECPATH).resolve().parents[1]
ENTRY = str(REPO / "src" / "yazses" / "__main__.py")
ICON = REPO / "assets" / "yazses.ico"
# A hard failure, not `icon=... if ICON.exists() else None`. That fallback is why
# every Windows release shipped with PyInstaller's default icon on the desktop
# shortcut, the Start menu, the taskbar and Add/Remove Programs: assets/ never
# existed, and nothing in the build, the tests or CI ever said a word.
if not ICON.exists():
    raise SystemExit(
        f"Brand icon missing: {ICON}\n"
        "Run `uv run python scripts/gen-icons.py` and commit assets/yazses.ico."
    )

block_cipher = None


a = Analysis(
    [ENTRY],
    pathex=[str(REPO / "src")],
    binaries=[],
    # The package's .dist-info. PyInstaller does not bundle metadata unless asked,
    # and importlib.metadata.version("yazses") is what `--version`, `about`,
    # `doctor`, `update` and the diagnostic report all read — every one of them
    # raised PackageNotFoundError inside the bundle. The installer smoke test
    # caught this on its first run.
    #
    # onnx-asr (the `parakeet` extra, bundled per ADR-028 Q1) needs both as well: its
    # __init__ calls importlib.metadata.version("onnx-asr") at import time, and its
    # preprocessors read onnx_asr/preprocessors/data/*.onnx through importlib.resources.
    # Neither is found by import analysis, and no contrib hook covers it. opencc (the
    # `chinese` extra) is covered by pyinstaller-hooks-contrib's hook-opencc.
    datas=copy_metadata("yazses") + copy_metadata("onnx-asr")
    + collect_data_files("onnx_asr"),
    hiddenimports=[
        # onnx-asr, bundled (ADR-028 Q1); yazses imports it lazily in stt/parakeet.py.
        *collect_submodules("onnx_asr"),
        "opencc",
        # pywin32 sub-modules used by the named-pipe IPC.
        "win32pipe",
        "win32file",
        "win32api",
        "win32security",
        "pywintypes",
        "winreg",
        # pystray + Pillow loads its assets dynamically.
        "pystray",
        "PIL",
        "PIL.Image",
        "PIL.ImageDraw",
        # faster-whisper / ctranslate2 native bridge.
        "faster_whisper",
        "ctranslate2",
    ],
    hookspath=[],
    hooksconfig={},
    # ADR-028: mounts verified add-on packs before main runs (never when elevated).
    runtime_hooks=[str(Path(SPECPATH) / "rthook_yazses_packs.py")],
    excludes=[
        "evdev",
        "yazses.platform.linux",
        "yazses.platform.macos",
    ],
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    cipher=block_cipher,
    noarchive=False,
)

pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    # NOT "YazSes" — that case-folds onto `yazses` and shadows the .cmd shim.
    name="YazSesApp",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,         # --windowed
    icon=str(ICON),
    version_file=None,
    disable_windowed_traceback=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)

cli_exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="yazses-cli",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=True,          # console subsystem: the CLI can actually print
    icon=str(ICON),
    version_file=None,
    disable_windowed_traceback=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)

coll = COLLECT(
    exe,
    cli_exe,
    a.binaries,
    a.zipfiles,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="YazSes",
)
