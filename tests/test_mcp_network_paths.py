"""The MCP `transcribe` tool refuses Windows network paths without touching them.

Nothing here reaches a share: the refusal is pure string logic, and the tests fail if
the filesystem or the loader is asked about a refused path.
"""

from __future__ import annotations

import os

import pytest

from yazses.config import Config
from yazses.mcp import server
from yazses.mcp.protocol import handle

NETWORK = [
    r"\\host\share\x.wav",
    "//host/share/x.wav",
    "\\/host/share/x.wav",
    "/\\host\\share\\x.wav",
    r"\\?\UNC\host\share\x.wav",
    "//?/UNC/host/share/x.wav",
    r"\\.\UNC\host\share\x.wav",
    r"\??\UNC\host\share\x.wav",
    r"\\?\GLOBALROOT\Device\Mup\host\share\x.wav",
    r"\\host@SSL\share\x.wav",
    r"\\?\C:\x.wav",
]

LOCAL = [
    r"C:\audio\x.wav",
    "C:/audio/x.wav",
    r"\audio\x.wav",
    "/home/me/x.wav",
    "x.wav",
    r"sub\x.wav",
    "",
]


@pytest.mark.parametrize("path", NETWORK)
def test_network_forms_are_recognised(path):
    assert server.is_windows_network_path(path)


@pytest.mark.parametrize("path", LOCAL)
def test_local_forms_are_not(path):
    assert not server.is_windows_network_path(path)


def _spy_on_stat(monkeypatch, touched):
    real = os.stat

    def spy(p, *args, **kwargs):
        if str(p).endswith(".wav"):
            touched.append(p)
            raise FileNotFoundError(p)
        return real(p, *args, **kwargs)

    monkeypatch.setattr(server.os, "stat", spy)


def _call(path):
    reply = handle(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": "transcribe", "arguments": {"path": path}},
        },
        (server.transcribe_tool(Config()),),
    )
    return reply["result"]


@pytest.mark.parametrize("path", NETWORK)
def test_tool_refuses_before_any_filesystem_call(monkeypatch, path):
    touched: list[object] = []
    monkeypatch.setattr(server, "_WINDOWS_PATHS", True)
    _spy_on_stat(monkeypatch, touched)
    monkeypatch.setattr(
        "yazses.recimport.pipeline.transcribe_file",
        lambda p, *a, **k: touched.append(p),
    )

    result = _call(path)

    assert result["isError"] is True
    assert "network paths are not read over MCP" in result["content"][0]["text"]
    assert "host" not in result["content"][0]["text"]
    assert touched == []


def test_relative_name_under_a_network_directory_is_refused(monkeypatch):
    touched: list[object] = []
    monkeypatch.setattr(server, "_WINDOWS_PATHS", True)
    monkeypatch.setattr(server.os.path, "abspath", lambda p: "\\\\host\\share\\" + p)
    _spy_on_stat(monkeypatch, touched)

    assert "network paths" in _call("x.wav")["content"][0]["text"]
    assert touched == []


def test_double_slash_stays_a_local_name_elsewhere(monkeypatch):
    monkeypatch.setattr(server, "_WINDOWS_PATHS", False)
    monkeypatch.setattr(
        "yazses.recimport.pipeline.transcribe_file",
        lambda p, *a, **k: (_ for _ in ()).throw(FileNotFoundError(p)),
    )

    assert "the file was not found" in _call("//no-such-dir/x.wav")["content"][0]["text"]
