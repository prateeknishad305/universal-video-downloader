"""Tests for the ad shortener steps the browser route walks through."""

from __future__ import annotations

import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.sources import browser, toonworld  # noqa: E402

CAPTCHA_PAGE = """<!doctype html>
<html><body>
<form action="/short" method="post">
<input type="hidden" name="action" value="captcha">
<p>Tick the box below</p>
</form>
</body></html>
"""

ARTICLE_PAGE = """<!doctype html>
<html><body>
<p>Reading an article</p>
<button onclick="window.location.href='/host'">Get link</button>
</body></html>
"""

HOST_PAGE = """<!doctype html>
<html><body>
<a href="https://hubcloud.mov/video/liveid12345">Download</a>
</body></html>
"""


class Handler(BaseHTTPRequestHandler):
    """A tiny stand in for the ad shortener."""

    pages = {
        "/captcha": CAPTCHA_PAGE,
        "/article": ARTICLE_PAGE,
        "/host": HOST_PAGE,
    }

    def do_GET(self):  # noqa: N802
        body = self.pages.get(self.path)
        if body is None:
            self.send_response(404)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        payload = body.encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, *args):
        return


@pytest.fixture(scope="module")
def shortener():
    """Serve the mock shortener on a local port."""
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()
    server.server_close()


@pytest.fixture(scope="module")
def session():
    """Open a real Chromium session, when the machine has one."""
    if not browser.browser_available():
        pytest.skip("Chromium is not available on this machine")
    handle = browser.BrowserSession(timeout_ms=20000)
    handle.start()
    yield handle
    handle.close()


def test_the_shortener_state_reports_a_verification(session, shortener):
    session.page.goto(f"{shortener}/captcha", wait_until="domcontentloaded")
    assert toonworld._shortener_state(session.page) == "captcha"
    assert "Cloudflare verification" in toonworld._shortener_problem(session.page)


def test_the_browser_walks_past_the_article(session, shortener):
    session.page.goto(f"{shortener}/article", wait_until="domcontentloaded")
    toonworld._advance_shortener(session.page, time.monotonic() + 20)
    session.page.wait_for_timeout(500)
    assert session.page.url.endswith("/host")
    links = toonworld._page_host_links(session.page)
    assert links == [
        {
            "host": "hubcloud",
            "file_id": "liveid12345",
            "url": "https://hubcloud.mov/video/liveid12345",
        }
    ]
