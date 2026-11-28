"""Tests for the remote Chromium (Playwright REST API) client."""

from __future__ import annotations

import json
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.sources import remote_browser, toonworld  # noqa: E402


class FakeRemote:
    """A tiny stand in for the remote Playwright service."""

    def __init__(self):
        self.sessions = {}
        self.calls = []
        self.counter = 0

    def handler(self, request):
        path = urllib.parse.urlparse(request.full_url).path
        method = request.get_method()
        raw = request.data or b""
        body = json.loads(raw.decode()) if raw else {}
        self.calls.append((method, path, body))

        if path == "/api/v1/health":
            return 200, {"ok": True, "service": "remote-playwright"}
        if path == "/api/v1/sessions" and method == "POST":
            self.counter += 1
            session_id = f"session-{self.counter}"
            self.sessions[session_id] = {"url": ""}
            return 201, {"id": session_id, "url": "about:blank"}
        if path.startswith("/api/v1/sessions/"):
            parts = path.strip("/").split("/")
            session_id = parts[3]
            action = parts[4] if len(parts) > 4 else ""
            if action == "goto":
                self.sessions[session_id]["url"] = body.get("url")
                return 200, {
                    "ok": True,
                    "url": body.get("url"),
                    "status": 200,
                    "text": "page text",
                }
            if action == "evaluate":
                script = body.get("script") or ""
                if "__PROPS__" in script:
                    return 200, {"ok": True, "result": {"destination": "https://shrinkme.click/x"}}
                if "querySelectorAll" in script:
                    return 200, {
                        "ok": True,
                        "result": ["https://hubcloud.mov/drive/abc123456789"],
                    }
                if "innerText" in script:
                    return 200, {"ok": True, "result": "the page text"}
                if "iframe" in script:
                    return 200, {"ok": True, "result": []}
                return 200, {"ok": True, "result": None}
            if method == "DELETE":
                self.sessions.pop(session_id, None)
                return 200, {"ok": True}
        return 404, {"error": "not found"}


class FakeResponse:
    """The little of an HTTP response the client uses."""

    def __init__(self, status: int, body: bytes) -> None:
        self.status = status
        self._body = body
        self.headers = {"Content-Type": "application/json"}

    def read(self, amt=None):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


@pytest.fixture()
def remote(monkeypatch):
    server = FakeRemote()

    def _open(request, timeout=None):
        try:
            status, payload = server.handler(request)
        except urllib.error.HTTPError as exc:
            return exc
        return FakeResponse(status, json.dumps(payload).encode())

    monkeypatch.setattr(remote_browser.urllib.request, "urlopen", _open)
    monkeypatch.setattr(remote_browser.config, "REMOTE_BROWSER_URL", "https://remote.example.com")
    monkeypatch.setattr(remote_browser.config, "REMOTE_BROWSER_TOKEN", None)
    return server


def test_remote_available_checks_the_health_endpoint(remote):
    assert remote_browser.remote_available() is True
    assert ("GET", "/api/v1/health", {}) in remote.calls


def test_remote_available_is_false_without_a_url(monkeypatch):
    monkeypatch.setattr(remote_browser.config, "REMOTE_BROWSER_URL", "")
    assert remote_browser.remote_available() is False


def test_a_function_is_sent_as_an_expression():
    """The remote service evaluates expressions, not functions."""
    assert remote_browser._as_expression("() => window.__PROPS__ || null") == (
        "(() => window.__PROPS__ || null)()"
    )
    assert remote_browser._as_expression("async () => 1") == "(async () => 1)()"
    assert remote_browser._as_expression("document.title") == "document.title"
    assert remote_browser._as_expression("") == ""


def test_session_opens_navigates_and_closes(remote):
    session = remote_browser.RemoteBrowserSession()
    session.start()
    assert session.id
    snapshot = session.page.goto("https://archive.toonworld4all.me/redirect/abc")
    assert snapshot["status"] == 200
    assert session.page.url == "https://archive.toonworld4all.me/redirect/abc"
    props = session.page.evaluate("() => window.__PROPS__ || null")
    assert props["destination"] == "https://shrinkme.click/x"
    session.close()
    assert remote.sessions == {}


def test_the_token_is_sent_as_a_bearer_header(monkeypatch, remote):
    monkeypatch.setattr(remote_browser.config, "REMOTE_BROWSER_TOKEN", "secret-token")
    seen = {}

    def _open(request, timeout=None):
        seen["auth"] = request.headers.get("Authorization")
        status, payload = FakeRemote.handler(remote, request)
        return FakeResponse(status, json.dumps(payload).encode())

    monkeypatch.setattr(remote_browser.urllib.request, "urlopen", _open)
    session = remote_browser.RemoteBrowserSession()
    session.start()
    assert seen["auth"] == "Bearer secret-token"


def test_the_resolution_uses_the_remote_browser(remote, monkeypatch, tmp_path):
    """Without a local Chromium the remote service collects the links."""
    monkeypatch.setattr(toonworld, "_local_browser_session", lambda timeout_ms: None)
    monkeypatch.setattr(toonworld, "_link_cache_path", lambda: tmp_path / "links.json")
    monkeypatch.setattr(toonworld, "_BROWSER_LINK_CACHE", {})
    monkeypatch.setattr(
        toonworld,
        "probe_episode",
        lambda url: {
            "qualities": [
                {
                    "id": "480p",
                    "size": 900,
                    "sources": [{"host": "HubCloud", "token": "t" * 64}],
                }
            ]
        },
    )
    monkeypatch.setattr(
        toonworld,
        "resolve_interstitial",
        lambda token, timeout=60, **_kwargs: {
            "host": None,
            "file_id": None,
            "props": {},
            "error": None,
        },
    )
    monkeypatch.setattr(
        toonworld,
        "probe_destination",
        lambda url: {"state": "ready", "detail": ""},
    )

    class _Session:
        def __init__(self) -> None:
            self.cookies = {}

        def clear_cookies(self) -> None:
            self.cookies = {}

        def get(self, url, **_kwargs):
            return 200, "", {}

    monkeypatch.setattr(toonworld, "_archive_session", lambda: _Session())

    def _resolve(host, file_id, **_kwargs):
        from app.sources import toonworld_hosts

        return toonworld_hosts.HostResult(
            url=f"https://hubcloud.mov/drive/{file_id}", state="ready", detail="resolved"
        )

    monkeypatch.setattr(toonworld.toonworld_hosts, "resolve", _resolve)
    sources = toonworld.resolve_sources("https://archive.toonworld4all.me/episode/x", "480p")
    assert sources[0]["url"] == "https://hubcloud.mov/drive/abc123456789"
    assert sources[0]["state"] == "ready"
    assert any(call[1].endswith("/goto") for call in remote.calls)
