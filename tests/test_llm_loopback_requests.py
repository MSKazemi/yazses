"""Model traffic stays on this machine: no proxy for loopback, no redirects."""
from __future__ import annotations

import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from yazses.config import DisfluencyConfig
from yazses.postprocess.llm_cleanup import LlmCleaner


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


@pytest.mark.parametrize("status", [301, 302, 303, 307, 308])
def test_a_redirect_from_the_endpoint_is_not_followed(status):
    followed: list[str] = []

    class Other(BaseHTTPRequestHandler):
        def do_GET(self):
            followed.append(self.path)
            body = b'{"response": "My private sentence, injected."}'
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        do_POST = do_GET

        def log_message(self, *args):
            pass

    class Redirect(BaseHTTPRequestHandler):
        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            self.send_response(status)
            self.send_header("Location", f"http://127.0.0.1:{other.server_port}/x")
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, *args):
            pass

    other = HTTPServer(("127.0.0.1", 0), Other)
    first = HTTPServer(("127.0.0.1", 0), Redirect)
    for server in (other, first):
        threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        config = DisfluencyConfig(
            llm_enabled=True, llm_endpoint=f"http://127.0.0.1:{first.server_port}"
        )
        assert LlmCleaner(config).cleanup("my private sentence") == "my private sentence"
    finally:
        for server in (other, first):
            server.shutdown()
            server.server_close()
    assert followed == []
