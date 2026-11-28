"""Tests for the HTTP session that keeps cookies and paces requests."""

from __future__ import annotations

import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.sources import http  # noqa: E402

PAGE = "<html><body>hello</body></html>"


class Handler(BaseHTTPRequestHandler):
    """A tiny server that hands out a cookie and a redirect."""

    def do_GET(self):  # noqa: N802
        if self.path == "/redirect":
            self.send_response(302)
            self.send_header("Location", "https://hubcloud.mov/video/abc123")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        payload = PAGE.encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.send_header("Set-Cookie", "visitor=abc; Path=/")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, *args):
        return


@pytest.fixture(scope="module")
def server():
    """Serve the test pages on a local port."""
    instance = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=instance.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{instance.server_address[1]}"
    instance.shutdown()
    instance.server_close()


def test_the_session_keeps_the_cookies(server):
    session = http.Session()
    status, body, _ = session.get(f"{server}/page")
    assert status == 200
    assert "hello" in body
    assert session.cookies.get("visitor") == "abc"


def test_the_session_can_send_cookies_of_its_own(server):
    session = http.Session()
    session.get(f"{server}/page")
    status, _, headers = session.get(f"{server}/page", cookies={"extra": "1"})
    assert status == 200
    assert headers is not None


def test_the_session_can_keep_a_redirect(server):
    session = http.Session()
    status, body, headers = session.get(f"{server}/redirect", allow_redirects=False)
    assert status == 302
    assert body == ""
    assert headers.get("location") == "https://hubcloud.mov/video/abc123"


def test_the_session_forgets_its_cookies(server):
    session = http.Session()
    session.get(f"{server}/page")
    session.clear_cookies()
    assert session.cookies == {}


def test_the_session_paces_its_requests(server):
    session = http.Session(delay=0.4)
    started = time.monotonic()
    session.get(f"{server}/page")
    session.get(f"{server}/page")
    assert time.monotonic() - started >= 0.4
