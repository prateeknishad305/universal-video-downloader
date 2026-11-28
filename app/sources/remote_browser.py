"""Client for a remote Chromium (Playwright REST API) service.

A deployment without a local Chromium - the Render image for example - can
borrow a browser from a service that exposes the remote Playwright API:
``POST /api/v1/sessions``, ``POST /api/v1/sessions/:id/goto``,
``POST /api/v1/sessions/:id/evaluate`` and ``DELETE /api/v1/sessions/:id``.

The session and page objects below mirror the small part of the Playwright
API that the downloader uses, so the same code drives a local Chromium and a
remote one.
"""

from __future__ import annotations

import json
import re
import time
import urllib.error
import urllib.request
from typing import Any, Dict, Optional

from .. import config

_ARROW_RE = re.compile(r"^\s*(async\s*)?(\([^)]*\)|[A-Za-z_$][\w$]*)\s*=>")


def _as_expression(script: str) -> str:
    """Turn a function into an expression the remote service can evaluate.

    The service evaluates the script as an expression, so a bare arrow
    function would be returned as a function object instead of its result.
    """
    text = (script or "").strip()
    if not text:
        return text
    if _ARROW_RE.match(text) or text.startswith("function"):
        return f"({text})()"
    return text


class RemoteBrowserUnavailable(Exception):
    """Raised when the remote browser cannot be reached."""


class RemotePage:
    """A page of a remote browser session."""

    def __init__(self, session: "RemoteBrowserSession") -> None:
        self._session = session
        self._url = ""

    @property
    def url(self) -> str:
        return self._url

    def goto(self, url: str, wait_until: str = "domcontentloaded",
             timeout: Optional[int] = None) -> Dict[str, Any]:
        """Open *url* and return the snapshot the service returned."""
        payload = self._session._post(
            f"/api/v1/sessions/{self._session.id}/goto", {"url": url}
        )
        if not payload.get("ok", True):
            raise RemoteBrowserUnavailable(payload.get("error") or "the remote browser failed")
        self._url = payload.get("url") or url
        return payload

    def wait_for_timeout(self, milliseconds: int) -> None:
        time.sleep(max(0.0, float(milliseconds) / 1000.0))

    def evaluate(self, script: str) -> Any:
        """Run *script* in the page and return its result."""
        payload = self._session._post(
            f"/api/v1/sessions/{self._session.id}/evaluate",
            {"script": _as_expression(script)},
        )
        if not payload.get("ok", True):
            raise RemoteBrowserUnavailable(payload.get("error") or "the remote browser failed")
        return payload.get("result")


class RemoteBrowserSession:
    """One browser session on the remote service."""

    def __init__(
        self,
        base_url: Optional[str] = None,
        token: Optional[str] = None,
        timeout_ms: int = 60000,
        device: str = "desktop",
    ) -> None:
        self.base_url = (base_url or config.REMOTE_BROWSER_URL or "").rstrip("/")
        self.token = token if token is not None else config.REMOTE_BROWSER_TOKEN
        self.timeout_ms = int(timeout_ms or config.REMOTE_BROWSER_TIMEOUT_MS)
        self.device = device
        self.id = ""
        self._page = RemotePage(self)

    # -- plumbing ---------------------------------------------------------- #
    def _headers(self) -> Dict[str, str]:
        headers = {"Content-Type": "application/json"}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        return headers

    def _request(self, path: str, method: str = "GET",
                 body: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        if not self.base_url:
            raise RemoteBrowserUnavailable("no remote browser URL is configured")
        data = json.dumps(body).encode() if body is not None else None
        request = urllib.request.Request(
            f"{self.base_url}{path}", method=method, data=data, headers=self._headers()
        )
        timeout = max(5.0, self.timeout_ms / 1000.0)
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                raw = response.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as exc:
            raw = exc.read().decode("utf-8", "replace")
            try:
                return json.loads(raw)
            except json.JSONDecodeError:
                raise RemoteBrowserUnavailable(f"the remote browser returned HTTP {exc.code}")
        except Exception as exc:  # noqa: BLE001
            raise RemoteBrowserUnavailable(f"the remote browser is not reachable: {exc}")
        try:
            return json.loads(raw)
        except json.JSONDecodeError:
            raise RemoteBrowserUnavailable("the remote browser did not answer with JSON")

    def _post(self, path: str, body: Dict[str, Any]) -> Dict[str, Any]:
        return self._request(path, method="POST", body=body)

    # -- session ----------------------------------------------------------- #
    def start(self) -> "RemoteBrowserSession":
        """Open a session on the remote service."""
        payload = self._post("/api/v1/sessions", {"device": self.device})
        session_id = payload.get("id")
        if not session_id:
            raise RemoteBrowserUnavailable(payload.get("error") or "no session was created")
        self.id = session_id
        return self

    def isolated_context(self, domain: Optional[str] = None) -> None:
        """Nothing to do: every remote session starts with a fresh context.

        A fresh context has no cookies, so the archive hands out the
        interstitial again - the same effect the local session gets by
        dropping the cookies of one domain.
        """
        return None

    def set_cookies(self, cookies: Dict[str, str], domain: str) -> None:
        """Best effort: hand the cookies to the page once it is on the domain.

        The remote service has no cookie endpoint, so the cookies are written
        through the page script.  Cookies that are marked as HTTP only cannot
        be written that way; the local browser handles those.
        """
        if not cookies or not domain:
            return
        pairs = ", ".join(
            f"{json.dumps(name)}: {json.dumps(value)}"
            for name, value in cookies.items()
            if value
        )
        if not pairs:
            return
        script = (
            "(() => {"
            f" const pairs = {{{pairs}}};"
            " for (const [name, value] of Object.entries(pairs)) {"
            " document.cookie = name + '=' + value + '; path=/; domain=' + location.hostname;"
            " }"
            " return true;"
            "})()"
        )
        try:
            self._page.evaluate(script)
        except Exception:  # noqa: BLE001
            pass

    def cookies_for(self, domain: str) -> Dict[str, str]:
        """Return the cookies the page can see for *domain*."""
        try:
            found = self._page.evaluate(
                "() => document.cookie.split(';').map(part => part.trim())"
                ".filter(Boolean).map(part => { const at = part.indexOf('=');"
                " return [part.slice(0, at), part.slice(at + 1)]; })"
            )
        except Exception:  # noqa: BLE001
            return {}
        return {str(name): str(value) for name, value in found or []}

    @property
    def page(self) -> RemotePage:
        return self._page

    def close(self) -> None:
        if not self.id:
            return
        try:
            self._request(f"/api/v1/sessions/{self.id}", method="DELETE")
        except Exception:  # noqa: BLE001
            pass
        self.id = ""


def remote_available(base_url: Optional[str] = None,
                     token: Optional[str] = None,
                     timeout: int = 8) -> bool:
    """True when the remote browser service answers."""
    base = (base_url or config.REMOTE_BROWSER_URL or "").rstrip("/")
    if not base:
        return False
    headers = {"Accept": "application/json"}
    auth = token if token is not None else config.REMOTE_BROWSER_TOKEN
    if auth:
        headers["Authorization"] = f"Bearer {auth}"
    request = urllib.request.Request(f"{base}/api/v1/health", headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            payload = json.loads(response.read().decode("utf-8", "replace"))
            return bool(payload.get("ok"))
    except Exception:  # noqa: BLE001
        return False
