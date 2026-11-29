"""HTTP helpers with browser impersonation.

Many sites sit behind Cloudflare's bot detection, which rejects requests that
do not look like a real browser at the TLS/HTTP level.  ``curl_cffi`` lets us
present a genuine Chrome fingerprint, which clears the challenge without
needing a headless browser.

If ``curl_cffi`` is not installed the helpers fall back to plain
``urllib``, which still works for sites that do not fingerprint visitors.
"""

from __future__ import annotations

import json as json_lib
import threading
import time
from typing import Any, Dict, Optional, Tuple

DEFAULT_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

try:  # pragma: no cover - availability depends on the environment
    from curl_cffi import requests as _curl_requests

    HAS_CURL_CFFI = True
except Exception:  # pragma: no cover
    _curl_requests = None
    HAS_CURL_CFFI = False

import urllib.error
import urllib.parse
import urllib.request


def impersonation_available() -> bool:
    """True when browser impersonation can be used."""
    return HAS_CURL_CFFI


class Session:
    """A session that keeps its cookies and paces its requests.

    A number of sites answer differently when a visitor returns with the
    session cookie they handed out, and they block visitors that send bursts
    of requests.  A session keeps the cookies and spaces the requests.
    """

    def __init__(
        self,
        *,
        delay: float = 0.0,
        impersonate: Optional[str] = "chrome",
    ) -> None:
        self.delay = max(0.0, float(delay))
        self.impersonate = impersonate
        self._session = None
        self._cookies: Dict[str, str] = {}
        self._last_request = 0.0
        self._lock = threading.Lock()

    def _backend(self):
        if not HAS_CURL_CFFI:
            return None
        if self._session is None:
            self._session = _curl_requests.Session()
        return self._session

    def _pace(self) -> None:
        if self.delay <= 0:
            return
        with self._lock:
            wait = self.delay - (time.monotonic() - self._last_request)
            if wait > 0:
                time.sleep(wait)
            self._last_request = time.monotonic()

    @property
    def cookies(self) -> Dict[str, str]:
        """The cookies the session collected."""
        if self._session is not None:
            try:
                collected = {}
                for cookie in self._session.cookies.jar:
                    collected[cookie.name] = cookie.value
                if collected:
                    return collected
            except Exception:  # noqa: BLE001
                pass
        return dict(self._cookies)

    def _remember(self, headers: Dict[str, str]) -> None:
        raw = headers.get("set-cookie") or headers.get("Set-Cookie") or ""
        if not raw:
            return
        for part in raw.split(","):
            piece = part.split(";")[0].strip()
            if "=" not in piece:
                continue
            name, value = piece.split("=", 1)
            name = name.strip()
            if name:
                self._cookies[name] = value.strip()

    def clear_cookies(self) -> None:
        """Forget the cookies, so the next request looks like a first visit."""
        self._cookies.clear()
        if self._session is not None:
            try:
                self._session.cookies.clear()
            except Exception:  # noqa: BLE001
                pass

    def request(
        self,
        method: str,
        url: str,
        *,
        referer: Optional[str] = None,
        timeout: int = 60,
        headers: Optional[Dict[str, str]] = None,
        data: Optional[Dict[str, str]] = None,
        json: Optional[Any] = None,
        cookies: Optional[Dict[str, str]] = None,
        allow_redirects: bool = True,
        proxy: Optional[str] = None,
    ) -> Tuple[int, str, Dict[str, str]]:
        """Send a request and return ``(status, body, headers)``."""
        request_headers = {
            "User-Agent": DEFAULT_UA,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "en-US,en;q=0.9",
        }
        if referer:
            request_headers["Referer"] = referer
        if headers:
            request_headers.update(headers)

        merged = dict(self.cookies)
        if cookies:
            merged.update(cookies)
        if merged:
            request_headers["Cookie"] = "; ".join(
                f"{name}={value}" for name, value in merged.items()
            )

        self._pace()
        backend = self._backend()
        if backend is not None:
            kwargs = {
                "headers": request_headers,
                "timeout": timeout,
                "allow_redirects": allow_redirects,
            }
            if self.impersonate:
                kwargs["impersonate"] = self.impersonate
            if proxy:
                kwargs["proxies"] = {"http": proxy, "https": proxy}
            if json is not None:
                kwargs["json"] = json
            elif data is not None:
                kwargs["data"] = data
            response = backend.request(method.upper(), url, **kwargs)
            response_headers = dict(response.headers)
            self._remember(response_headers)
            return response.status_code, response.text, response_headers

        payload = None
        if json is not None:
            payload = json_lib.dumps(json).encode()
            request_headers.setdefault("Content-Type", "application/json")
        elif data is not None:
            payload = urllib.parse.urlencode(data).encode()
            request_headers.setdefault(
                "Content-Type", "application/x-www-form-urlencoded"
            )
        request = urllib.request.Request(
            url, data=payload, headers=request_headers, method=method.upper()
        )
        handlers = [
            urllib.request.HTTPRedirectHandler()
            if allow_redirects
            else _NoRedirectHandler()
        ]
        if proxy and proxy.lower().startswith(("http://", "https://")):
            handlers.append(urllib.request.ProxyHandler({"http": proxy, "https": proxy}))
        opener = urllib.request.build_opener(*handlers)
        try:
            with opener.open(request, timeout=timeout) as response:
                body = response.read().decode("utf-8", "replace")
                response_headers = dict(response.headers)
                self._remember(response_headers)
                return response.status, body, response_headers
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", "replace")
            response_headers = dict(exc.headers)
            self._remember(response_headers)
            return exc.code, body, response_headers

    def get(self, url: str, **kwargs) -> Tuple[int, str, Dict[str, str]]:
        """Send a GET request."""
        return self.request("GET", url, **kwargs)

    def post(self, url: str, **kwargs) -> Tuple[int, str, Dict[str, str]]:
        """Send a POST request."""
        return self.request("POST", url, **kwargs)


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Keeps a redirect instead of following it."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def fetch(
    url: str,
    *,
    referer: Optional[str] = None,
    timeout: int = 60,
    impersonate: str = "chrome",
    headers: Optional[Dict[str, str]] = None,
    data: Optional[Dict[str, str]] = None,
    json: Optional[Any] = None,
    proxy: Optional[str] = None,
) -> Tuple[int, str, Dict[str, str]]:
    """GET *url* and return ``(status, body, headers)``.

    When *data* is given the request is sent as a form POST instead, and when
    *json* is given it is sent as a JSON POST.  With *proxy* the request goes
    through that exit.
    """
    request_headers = {
        "User-Agent": DEFAULT_UA,
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.9",
    }
    if referer:
        request_headers["Referer"] = referer
    if headers:
        request_headers.update(headers)

    if HAS_CURL_CFFI:
        kwargs = {"headers": request_headers, "timeout": timeout}
        if impersonate:
            kwargs["impersonate"] = impersonate
        if proxy:
            kwargs["proxies"] = {"http": proxy, "https": proxy}
        if json is not None:
            response = _curl_requests.post(url, json=json, **kwargs)
        elif data is not None:
            response = _curl_requests.post(url, data=data, **kwargs)
        else:
            response = _curl_requests.get(url, **kwargs)
        return response.status_code, response.text, dict(response.headers)

    payload = None
    if json is not None:
        payload = json_lib.dumps(json).encode()
        request_headers.setdefault("Content-Type", "application/json")
    elif data is not None:
        payload = urllib.parse.urlencode(data).encode()
        request_headers.setdefault(
            "Content-Type", "application/x-www-form-urlencoded"
        )
    request = urllib.request.Request(url, data=payload, headers=request_headers)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            body = response.read().decode("utf-8", "replace")
            return response.status, body, dict(response.headers)
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", "replace")
        return exc.code, body, dict(exc.headers)
