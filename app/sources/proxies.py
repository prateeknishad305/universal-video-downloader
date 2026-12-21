"""A pool of live HTTP proxies for the pages that block datacenter traffic.

Some hosts answer a datacenter IP with a Cloudflare challenge or a plain
403.  The exit list of the live proxy fetcher gives a fresh set of working
exits; this module reads that list, keeps the exits that can reach the
target and hands one of them to the fetcher.

The list lives at ``UVD_PROXY_FETCH_URL`` and holds one exit per line:

    host:port:user:password

A line may also be a normal proxy URL, and a JSON feed (the ``proxies.json``
answer of the fetcher) is understood as well.  Several addresses can be
given, separated by commas, and a feed that needs a token is read with the
``Authorization: Bearer`` header of ``UVD_PROXY_FETCH_TOKEN``.
"""

from __future__ import annotations

import json
import logging
import re
import threading
import time
from typing import Dict, List, Optional
from urllib.parse import quote, unquote

from .. import config

log = logging.getLogger(__name__)

DEFAULT_FETCH_URL = "https://etherealproxyfetch.onrender.com/live.txt"
_POOL_TTL = 300.0
_LOCK = threading.Lock()
_POOL: List[str] = []
_POOL_FETCHED_AT = 0.0
_WORKING: Dict[str, str] = {}
_WORKING_AT: Dict[str, float] = {}


_SOCKS_PORTS = {"1080", "1081", "1082", "9050", "9051"}


def _scheme_for_port(port: str) -> str:
    return "socks5h" if str(port) in _SOCKS_PORTS else "http"


def _remote_dns(scheme: Optional[str]) -> Optional[str]:
    """Resolve names at the exit rather than here.

    A SOCKS5 exit is asked for the address itself, so the name never leaves
    this machine; a SOCKS5 exit that is given the name has to look it up, and
    a lookup made here can answer with an address the exit cannot reach.
    """
    if scheme in ("socks5", "socks"):
        return "socks5h"
    return scheme


def _with_credentials(scheme: str, host: str, port: str, user: str, password: str) -> str:
    """Build a proxy URL that carries the credentials.

    A feed may hand over the credentials percent-encoded -- that is how they
    travel inside a URL -- while a pool line hands them over raw.  The
    credentials are decoded first and encoded once, so both shapes end up as
    the same URL and the credentials are never encoded twice.
    """
    return (
        f"{scheme}://{quote(unquote(user), safe='')}:{quote(unquote(password), safe='')}@{host}:{port}"
    )


def _from_parts(parts: List[str], scheme: Optional[str] = None) -> Optional[str]:
    """Build a proxy URL from ``host``, ``port`` and optional credentials."""
    if len(parts) < 2:
        return None
    host = parts[0].strip()
    port = parts[1].strip()
    if not host or not port.isdigit():
        return None
    resolved = scheme or _scheme_for_port(port)
    if len(parts) == 2:
        return f"{resolved}://{host}:{port}"
    user = parts[2]
    password = ":".join(parts[3:]) if len(parts) > 3 else ""
    if not user:
        return f"{resolved}://{host}:{port}"
    return _with_credentials(resolved, host, port, user, password)


def normalize_proxy(line: str) -> Optional[str]:
    """Turn one line of the exit list into a proxy URL."""
    text = str(line or "").strip()
    if not text or text.startswith("#"):
        return None
    text = re.sub(r"^proxy:", "", text, flags=re.IGNORECASE)

    scheme_match = re.match(r"^(https?|socks5h?|socks4a?)://", text, flags=re.IGNORECASE)
    scheme = scheme_match.group(1).lower() if scheme_match else None
    if scheme:
        text = text[len(scheme) + 3 :]
        scheme = _remote_dns(scheme)

    if "@" in text:
        creds, _, endpoint = text.rpartition("@")
        user, _, password = creds.partition(":")
        host, _, port = endpoint.partition(":")
        if host and port.isdigit():
            resolved = scheme or _scheme_for_port(port)
            if user:
                return _with_credentials(resolved, host, port, user, password)
            return f"{resolved}://{host}:{port}"
        return None

    parts = text.split(":")
    if len(parts) == 2 and parts[1].isdigit():
        resolved = scheme or _scheme_for_port(parts[1])
        return f"{resolved}://{parts[0].strip()}:{parts[1].strip()}"
    if len(parts) >= 3 and parts[1].isdigit():
        return _from_parts(parts, scheme)
    return None

    text = re.sub(r"^proxy:", "", text, flags=re.IGNORECASE)

    match = re.match(
        r"^(https?|socks5h?|socks4a?)://([^/@:\s]+):(\d+):([^:\s]+):(.+)$",
        text,
        flags=re.IGNORECASE,
    )
    if match:
        scheme, host, port, user, password = match.groups()
        return f"{scheme.lower()}://{quote(user, safe='')}:{quote(password, safe='')}@{host}:{port}"

    if re.match(r"^(https?|socks5h?|socks4a?)://", text, flags=re.IGNORECASE):
        return text.rstrip("/")

    match = re.match(r"^([^/@\s]+):([^@/\s]+)@([^/@:\s]+):(\d+)$", text)
    if match:
        user, password, host, port = match.groups()
        return f"http://{quote(user, safe='')}:{quote(password, safe='')}@{host}:{port}"

    match = re.match(r"^([^/@:\s]+):(\d+)@([^/@\s]+):(.+)$", text)
    if match:
        host, port, user, password = match.groups()
        return f"{_scheme_for_port(port)}://{quote(user, safe='')}:{quote(password, safe='')}@{host}:{port}"

    if re.match(r"^[^/@:\s]+:\d+$", text):
        host, port = text.rsplit(":", 1)
        return f"{_scheme_for_port(port)}://{host}:{port}"

    match = re.match(r"^([^/@:\s]+):(\d+):([^:\s]+):(.+)$", text)
    if match:
        host, port, user, password = match.groups()
        return f"{_scheme_for_port(port)}://{quote(user, safe='')}:{quote(password, safe='')}@{host}:{port}"
    return None


def parse_pool(raw: str) -> List[str]:
    """Read the exit list and return the usable proxy URLs."""
    pool: List[str] = []
    seen = set()
    for proxy in _lines_of(raw):
        if proxy and proxy not in seen:
            seen.add(proxy)
            pool.append(proxy)
    return pool


def _lines_of(raw: str) -> List[str]:
    """The proxy URLs of a plain list or of a JSON feed."""
    text = str(raw or "").strip()
    if text.startswith("{"):
        try:
            payload = json.loads(text)
        except json.JSONDecodeError:
            return []
        entries = payload.get("proxies") if isinstance(payload, dict) else None
        if not isinstance(entries, list):
            return []
        urls: List[str] = []
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            for key in ("proxy_url", "endpoint", "hostport"):
                value = entry.get(key)
                if not value:
                    continue
                proxy = normalize_proxy(str(value))
                if proxy:
                    urls.append(proxy)
                    break
        return urls
    return [normalize_proxy(line) for line in text.splitlines()]


def _feed_urls() -> List[str]:
    """The addresses of the exit lists that are read."""
    raw = str(config.PROXY_FETCH_URL or "")
    return [item.strip() for item in raw.split(",") if item.strip()]


def fetch_pool(timeout: int = 25, force: bool = False) -> List[str]:
    """The proxy URLs of the live exit list."""
    global _POOL, _POOL_FETCHED_AT
    if not config.PROXY_FETCH_URL:
        return []
    with _LOCK:
        fresh = _POOL and (time.monotonic() - _POOL_FETCHED_AT) < _POOL_TTL
        if fresh and not force:
            return list(_POOL)

    from . import http as http_client

    headers: Dict[str, str] = {}
    if config.PROXY_FETCH_TOKEN:
        headers["Authorization"] = f"Bearer {config.PROXY_FETCH_TOKEN}"

    pool: List[str] = []
    seen = set()
    for url in _feed_urls():
        try:
            status, body, _ = http_client.fetch(
                url, timeout=timeout, headers=headers or None, impersonate="chrome"
            )
        except Exception as exc:  # noqa: BLE001
            log.warning("the live proxy list could not be read: %s", exc)
            continue
        if status != 200:
            log.warning("the live proxy list answered with %s", status)
            continue
        for proxy in parse_pool(body):
            if proxy not in seen:
                seen.add(proxy)
                pool.append(proxy)

    with _LOCK:
        _POOL = pool
        _POOL_FETCHED_AT = time.monotonic()
    log.info("the live proxy list holds %s exits", len(pool))
    return list(pool)


def working_proxy(target: str, timeout: int = 12) -> Optional[str]:
    """A proxy that can reach *target*, or ``None``.

    The exits are tried one after the other, the first one that answers the
    target with anything but an error is kept for a few minutes.
    """
    if not config.PROXY_FETCH_URL:
        return None

    host = _host_of(target)
    with _LOCK:
        cached = _WORKING.get(host)
        if cached and (time.monotonic() - _WORKING_AT.get(host, 0)) < _POOL_TTL:
            return cached

    from . import http as http_client

    for proxy in fetch_pool()[: config.PROXY_TRIES]:
        try:
            status, _, _ = http_client.fetch(
                target,
                timeout=timeout,
                impersonate="chrome",
                proxy=proxy,
            )
        except Exception:  # noqa: BLE001
            continue
        if status and status < 500:
            with _LOCK:
                _WORKING[host] = proxy
                _WORKING_AT[host] = time.monotonic()
            log.info("the exit %s reaches %s", _safe(proxy), host)
            return proxy
    return None


def candidate_exits(target: str, timeout: int = 12, limit: int = 0) -> List[str]:
    """Exits to try for *target*: the one known to work, then the others.

    A host that blocks a datacenter address often accepts some exits and not
    others, so a flow that has to succeed as a whole (a page, then an API call,
    then a download) is tried on several of them.  The list is empty when the
    exit lists are turned off.
    """
    if not config.PROXY_FETCH_URL:
        return []
    count = limit or config.PROXY_TRIES
    ordered: List[str] = []
    known = working_proxy(target, timeout=timeout)
    if known:
        ordered.append(known)
    for proxy in fetch_pool():
        if proxy not in ordered:
            ordered.append(proxy)
        if len(ordered) >= count:
            break
    return ordered[:count]


def _host_of(url: str) -> str:
    match = re.match(r"^https?://([^/]+)", str(url or ""))
    return match.group(1) if match else str(url or "")


def _safe(proxy: str) -> str:
    return re.sub(r"//[^@/]+@", "//***@", str(proxy or ""))


def mask(proxy: Optional[str]) -> str:
    """The proxy with its credentials hidden, safe to log."""
    return _safe(proxy or "")


def blocked(status: int, body: str = "") -> bool:
    """True when the answer looks like a block instead of the page."""
    if status in (403, 429, 503):
        return True
    lowered = str(body or "")[:2000].lower()
    return (
        "just a moment" in lowered
        or "cf-browser-verification" in lowered
        or "checking your browser" in lowered
        or "enable javascript and cookies to continue" in lowered
    )


def fetch_with_exit(
    url: str,
    *,
    timeout: int = 45,
    headers: Optional[Dict[str, str]] = None,
    referer: Optional[str] = None,
) -> tuple:
    """Fetch *url* and retry it through an exit when it is blocked."""
    from . import http as http_client

    status, body, response_headers = http_client.fetch(
        url, timeout=timeout, headers=headers, referer=referer
    )
    if not blocked(status, body):
        return status, body, response_headers

    proxy = working_proxy(url, timeout=min(timeout, 15))
    if not proxy:
        return status, body, response_headers
    try:
        return http_client.fetch(
            url,
            timeout=timeout,
            headers=headers,
            referer=referer,
            proxy=proxy,
        )
    except Exception as exc:  # noqa: BLE001
        log.warning("the exit %s could not read the page: %s", _safe(proxy), exc)
        return status, body, response_headers
