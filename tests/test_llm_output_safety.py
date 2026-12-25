"""Model output and model traffic: no proxy, no control keys, rewrites not refused."""
from __future__ import annotations

import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from yazses.commands.rewrite import parse_rewrite
from yazses.config import DisfluencyConfig
from yazses.postprocess.llm_cleanup import LlmCleaner
from yazses.rewrite.engine import rewrite_selection


def test_a_loopback_endpoint_is_not_sent_through_a_proxy(monkeypatch):
    seen: list[str] = []

    class Proxy(BaseHTTPRequestHandler):
        def do_POST(self):
            seen.append(self.path)
            self.rfile.read(int(self.headers["Content-Length"]))
            self.send_response(502)
            self.end_headers()

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Proxy)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        for key in ("no_proxy", "NO_PROXY", "HTTP_PROXY"):
            monkeypatch.delenv(key, raising=False)
        monkeypatch.setenv("http_proxy", f"http://127.0.0.1:{server.server_port}")
        config = DisfluencyConfig(llm_enabled=True, llm_endpoint="http://localhost:9")
        assert LlmCleaner(config).cleanup("my private sentence") == "my private sentence"
    finally:
        server.shutdown()
        server.server_close()
    assert seen == []


def _cleaner(reply: str) -> LlmCleaner:
    cleaner = LlmCleaner(DisfluencyConfig(llm_enabled=True))
    cleaner._complete = lambda text, prompt: reply  # type: ignore[method-assign]
    return cleaner


@pytest.mark.parametrize(
    ("phrase", "original", "reply"),
    [
        ("make this shorter", "The meeting that we had on Tuesday was really very long.",
         "Tuesday's meeting ran long."),
        ("fix the grammar", "Their going to the office tomorow.",
         "They're going to the office tomorrow."),
        ("make this longer", "see you soon.",
         "I look forward to seeing you soon."),
    ],
)
def test_an_ordinary_rewrite_is_typed(phrase, original, reply):
    typed: list[str] = []
    outcome = rewrite_selection(
        parse_rewrite(phrase),
        read_selection=lambda: original,
        rewrite=_cleaner(reply).rewrite,
        inject=typed.append,
    )
    assert outcome.ok, outcome.reason
    assert typed == [reply]


def test_a_rewrite_that_changes_a_number_is_refused():
    original = "Please transfer 100 dollars."
    assert _cleaner("Send 1000 dollars.").rewrite("Shorten.", original) == original


@pytest.mark.parametrize("method", ["cleanup", "rewrite"])
def test_control_characters_are_never_returned(method):
    cleaner = _cleaner("Hello\tworld\x1b today\x08.\x03")
    text = "hello world today"
    args = (text,) if method == "cleanup" else ("Fix it.", text)
    assert getattr(cleaner, method)(*args) == "Hello world today."
