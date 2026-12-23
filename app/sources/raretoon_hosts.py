"""Resolvers for the download hosts used by rareanimes.foo (Rare Toons India).

Every link in the catalogue points at one of a small number of file hosts:

* **HubCloud** - an interstitial page that hands out a signed Cloudflare R2 URL
* **Pixeldrain** - a public JSON API with a direct download URL
* **Argon** - a JSON API that lists every quality of one episode
* **GoFile** - a guest account plus a folder listing
* **MEGA** - an encrypted file that needs the MEGA client
* **ZipCloud** - a Cloudflare protected page that cannot be resolved

A host that fails is never fatal: the resolver reports why it failed so the
caller can fall over to the next host.
"""

from __future__ import annotations

import hashlib
import html as html_lib
import json
import re
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional
from urllib.parse import parse_qs, urlparse

from . import http, proxies

HUBCLOUD_DOMAINS = (
    "hubcloud.mov",
    "hubcloud.ist",
    "hubcloud.pw",
    "hubcloud.club",
    "hubcloud.link",
    "hubcloud.click",
    "yournewdomain.com",
)
PIXELDRAIN_DOMAINS = ("pixeldrain.com", "pixeldrain.dev")
MEGA_DOMAINS = ("mega.nz", "mega.co.nz")
ARGON_DOMAINS = ("argon.razorshell.space",)
ZIPCLOUD_DOMAINS = ("animetoonhindi.com",)
GOFILE_DOMAINS = ("gofile.io", "gofile.com", "gofile.me")

DIRECT_EXTENSIONS = (
    "mkv",
    "mp4",
    "avi",
    "webm",
    "mov",
    "m4v",
    "flv",
    "wmv",
    "zip",
    "rar",
    "7z",
    "tar",
    "gz",
    "mp3",
    "m4a",
    "wav",
    "epub",
    "pdf",
)

# The handler domain rotates (gamerxyt.com was the last one), so any host that
# serves "/hubcloud.php?..." is accepted; the known one is only preferred.
_HUB_HANDLER_RE = re.compile(r"https://[a-z0-9.-]+/hubcloud\.php\?[^\"'\s<]+", re.I)
_R2_URL_RE = re.compile(r"https://[a-z0-9.-]+\.r2\.cloudflarestorage\.com/[^\"'\s<]+", re.I)
_PROXY_URL_RE = re.compile(r"https://gpdl\.[^\"'\s<]+", re.I)
_ARGON_DATA_RE = re.compile(r"window\.juicyData\s*=\s*(\{.*?\})\s*;?\s*</script>", re.S)
_GOFILE_TOKEN_RE = re.compile(r"\"token\"\s*:\s*\"([^\"]+)\"")

_GOFILE_ACCOUNT: Dict[str, Any] = {"token": "", "expires": 0.0}


@dataclass
class HostResult:
    """The outcome of resolving one host."""

    url: Optional[str] = None
    state: str = "unknown"
    detail: str = ""
    file_name: Optional[str] = None
    size: Optional[int] = None
    kind: str = "http"
    extra: Dict[str, Any] = field(default_factory=dict)

    @property
    def ready(self) -> bool:
        """True when a usable file URL was found."""
        return bool(self.url) and self.state == "ready"


def _host_of(url: str) -> str:
    return (urlparse(url).hostname or "").lower()


def _file_id_for(host_id: str, url: str) -> Optional[str]:
    """Pull the identifier a host needs out of its URL."""
    parsed = urlparse(url)
    path = parsed.path or ""
    fragment = parsed.fragment or ""

    if host_id == "hubcloud":
        match = re.search(r"/drive/([A-Za-z0-9_-]+)", path)
        return match.group(1) if match else None
    if host_id == "pixeldrain":
        match = re.search(r"/(?:u|api/file)/([A-Za-z0-9_-]+)", path)
        return match.group(1) if match else None
    if host_id == "argon":
        match = re.search(r"/downlead/([A-Za-z0-9_-]+)", path)
        return match.group(1) if match else None
    if host_id == "mega":
        match = re.search(r"/file/([A-Za-z0-9_-]+)", path)
        if not match:
            return None
        return f"{match.group(1)}#{fragment}" if fragment else match.group(1)
    if host_id == "gofile":
        match = re.search(r"/d/([A-Za-z0-9]+)", path)
        return match.group(1) if match else None
    if host_id == "zipcloud":
        query = parse_qs(parsed.query or "")
        if query.get("id"):
            return query["id"][0]
        match = re.search(r"/zipcloud/([A-Za-z0-9_-]+)", path)
        return match.group(1) if match else None
    return None


def _brand_of(host: str) -> Optional[str]:
    """The host a domain belongs to, even when it moved to a new domain.

    The sites rotate their domains (hubcloud.mov, .ist, .foo ...), so a new
    episode can carry a domain that is in no list.  The brand is the label
    before the public suffix, and the link shape ("/drive/", "/u/",
    "/downlead/") is checked by the resolver itself.
    """
    labels = [part for part in host.split(".") if part]
    if len(labels) < 2:
        return None
    for index, label in enumerate(labels[:-1]):
        if label in {"hubcloud", "pixeldrain", "gofile", "argon", "mega"}:
            return label
    return None


def classify(url: str) -> Dict[str, Any]:
    """Describe the host a URL belongs to."""
    host = _host_of(url)
    path = urlparse(url).path or ""
    brand = _brand_of(host)
    if host in HUBCLOUD_DOMAINS or (brand == "hubcloud" and "/drive/" in path):
        host_id = "hubcloud"
    elif host in PIXELDRAIN_DOMAINS or (brand == "pixeldrain" and re.search(r"/(u|api/file)/", path)):
        host_id = "pixeldrain"
    elif host in MEGA_DOMAINS:
        host_id = "mega"
    elif host in ARGON_DOMAINS or (brand == "argon" and "/downlead/" in path):
        host_id = "argon"
    elif host in ZIPCLOUD_DOMAINS:
        host_id = "zipcloud"
    elif host in GOFILE_DOMAINS or (brand == "gofile" and "/d/" in path):
        host_id = "gofile"
    else:
        extension = (urlparse(url).path.rsplit(".", 1)[-1] or "").lower()
        host_id = "direct" if extension in DIRECT_EXTENSIONS else "external"

    labels = {
        "hubcloud": "HubCloud",
        "pixeldrain": "Pixeldrain",
        "mega": "MEGA",
        "argon": "Argon",
        "zipcloud": "ZipCloud",
        "gofile": "GoFile",
        "direct": "Direct file",
        "external": "External",
    }
    return {
        "id": host_id,
        "label": labels.get(host_id, "External"),
        "host": host,
        "file_id": _file_id_for(host_id, url),
        "resolvable": host_id not in {"external"},
    }


def _decode_entities(value: str) -> str:
    return html_lib.unescape(value or "")


def _filename_from_disposition(value: str) -> Optional[str]:
    """Read the file name out of a ``Content-Disposition`` value."""
    if not value:
        return None
    decoded = _decode_entities(value)
    match = re.search(r'filename\*?=(?:UTF-8\'\')?"?([^";]+)"?', decoded, re.I)
    if not match:
        return None
    name = match.group(1).strip()
    return name or None


def _probe_size(url: str, *, timeout: int = 30) -> Optional[int]:
    """Ask a server for the size of a file without downloading it."""
    try:
        status, body, headers = http.fetch(
            url,
            timeout=timeout,
            headers={"Range": "bytes=0-0"},
        )
    except Exception:  # noqa: BLE001
        return None
    content_range = headers.get("content-range") or headers.get("Content-Range") or ""
    match = re.search(r"/(\d+)\s*$", content_range)
    if match:
        return int(match.group(1))
    length = headers.get("content-length") or headers.get("Content-Length")
    if length and length.isdigit() and status < 400:
        if status == 206:
            return None
        return int(length)
    return None


def resolve_hubcloud(url: str, *, timeout: int = 45) -> HostResult:
    """Turn a HubCloud drive link into the signed R2 file URL."""
    host = _host_of(url)
    file_id = _file_id_for("hubcloud", url)
    if not file_id:
        return HostResult(state="missing", detail="the link carries no HubCloud id")

    hosts = [host] + [name for name in HUBCLOUD_DOMAINS if name != host]
    detail = "HubCloud could not be reached"
    for candidate in hosts:
        page_url = f"https://{candidate}/drive/{file_id}"
        try:
            status, body, _ = http.fetch(page_url, timeout=timeout)
        except Exception as exc:  # noqa: BLE001
            detail = f"could not reach HubCloud: {exc}"
            continue
        if status >= 400:
            detail = f"HubCloud returned HTTP {status}"
            continue
        handler = _HUB_HANDLER_RE.search(body)
        if not handler:
            detail = "the HubCloud page did not contain a download handler"
            continue
        try:
            status, handler_body, _ = http.fetch(
                _decode_entities(handler.group(0)), timeout=timeout
            )
        except Exception as exc:  # noqa: BLE001
            detail = f"could not reach the HubCloud download handler: {exc}"
            continue
        if status >= 400:
            detail = f"the HubCloud download handler returned HTTP {status}"
            continue

        direct = _R2_URL_RE.search(handler_body)
        if direct:
            signed = _decode_entities(direct.group(0))
            query = parse_qs(urlparse(signed).query or "")
            name = _filename_from_disposition(
                (query.get("response-content-disposition") or [""])[0]
            )
            return HostResult(
                url=signed,
                state="ready",
                detail="resolved through the HubCloud handler",
                file_name=name,
                size=_probe_size(signed, timeout=timeout),
            )

        proxy = _PROXY_URL_RE.search(handler_body)
        if proxy:
            return HostResult(
                url=_decode_entities(proxy.group(0)),
                state="ready",
                detail="resolved through the HubCloud mirror",
            )
        detail = "HubCloud did not expose a file URL"

    return HostResult(state="unknown", detail=detail)


def resolve_pixeldrain(url: str, *, timeout: int = 45) -> HostResult:
    """Turn a Pixeldrain link into a direct download URL."""
    file_id = _file_id_for("pixeldrain", url)
    if not file_id:
        return HostResult(state="missing", detail="the link carries no Pixeldrain id")

    api = f"https://pixeldrain.com/api/file/{file_id}/info"
    try:
        status, body, _ = http.fetch(api, timeout=timeout)
    except Exception as exc:  # noqa: BLE001
        return HostResult(state="unknown", detail=f"could not reach Pixeldrain: {exc}")
    if status >= 400:
        return HostResult(state="unknown", detail=f"Pixeldrain returned HTTP {status}")

    try:
        payload = json.loads(body)
    except json.JSONDecodeError:
        return HostResult(state="unknown", detail="Pixeldrain returned an unreadable answer")
    if not isinstance(payload, dict):
        return HostResult(state="unknown", detail="Pixeldrain returned an unexpected answer")
    if payload.get("success") is False:
        code = payload.get("code") or "unknown"
        return HostResult(
            state="missing", detail=f"Pixeldrain says the file is not available ({code})"
        )

    return HostResult(
        url=f"https://pixeldrain.com/api/file/{file_id}?download",
        state="ready",
        detail="resolved through the Pixeldrain API",
        file_name=payload.get("name"),
        size=int(payload.get("size") or 0) or None,
    )


_ARGON_ORIGIN = "https://argon.razorshell.space"


def _argon_attempt(page_url: str, *, timeout: int, proxy: Optional[str]) -> tuple:
    origin = "https://" + (urlparse(page_url).hostname or "argon.razorshell.space")
    """One pass over the Argon page and its links API.

    Returns ``(result, blocked)``.  *blocked* is true when the answer looks
    like a block (403, 429, 503, a Cloudflare page), which is the case where
    another exit can help.  The page and the API call share one session and
    one exit: the token of the page is tied to its session cookie, and the
    links it hands out may be tied to the address that asked for them.
    """
    session = http.Session()
    try:
        status, body, _ = session.get(page_url, timeout=timeout, proxy=proxy)
    except Exception as exc:  # noqa: BLE001
        return HostResult(state="unknown", detail=f"could not reach Argon: {exc}"), False
    if proxies.blocked(status, body):
        return HostResult(state="unknown", detail=f"Argon returned HTTP {status}"), True
    if status >= 400:
        return HostResult(state="unknown", detail=f"Argon returned HTTP {status}"), False

    match = _ARGON_DATA_RE.search(body)
    if not match:
        return HostResult(state="unknown", detail="the Argon page did not contain its configuration"), False
    try:
        config = json.loads(match.group(1))
    except json.JSONDecodeError:
        return HostResult(state="unknown", detail="the Argon page contained an unreadable configuration"), False

    data = config.get("data") or {}
    route = (data.get("routes") or {}).get("links") or ""
    token = data.get("token") or ""
    if not route or not token:
        return HostResult(state="unknown", detail="the Argon page did not expose a links route"), False

    try:
        status, body, _ = session.post(
            f"{origin}{route}",
            json={"captcha": None, "_token": token},
            headers={
                "Accept": "application/json, text/plain, */*",
                "Origin": origin,
                "X-Requested-With": "XMLHttpRequest",
                "X-CSRF-TOKEN": token,
            },
            referer=page_url,
            timeout=timeout,
            proxy=proxy,
        )
    except Exception as exc:  # noqa: BLE001
        return HostResult(state="unknown", detail=f"could not reach the Argon API: {exc}"), False
    if proxies.blocked(status, body):
        return HostResult(state="unknown", detail=f"the Argon API returned HTTP {status}"), True
    if status >= 400:
        return HostResult(state="unknown", detail=f"the Argon API returned HTTP {status}"), False

    try:
        payload = json.loads(body)
    except json.JSONDecodeError:
        return HostResult(state="unknown", detail="the Argon API returned an unreadable answer"), False
    if not isinstance(payload, dict) or not payload.get("success"):
        return HostResult(state="unknown", detail="the Argon API did not return any links"), False

    qualities: List[Dict[str, Any]] = []
    for entry in payload.get("qualities") or []:
        link = entry.get("link")
        if not link:
            continue
        qualities.append(
            {
                "label": str(entry.get("label") or "").strip(),
                "link": link,
                "size": _parse_size(entry.get("size")),
            }
        )
    if not qualities:
        return HostResult(state="unknown", detail="the Argon API returned an empty quality list"), False

    first = qualities[0]
    return (
        HostResult(
            url=first["link"],
            state="ready",
            detail="resolved through the Argon API" + (" (through an exit)" if proxy else ""),
            file_name=first.get("label") or None,
            size=first.get("size"),
            extra={"qualities": qualities, "proxy": proxy, "page_url": page_url},
        ),
        False,
    )


def resolve_argon(url: str, *, timeout: int = 45) -> HostResult:
    """Turn an Argon link into the list of qualities of one episode.

    Argon answers a datacenter address (a Render instance, for one) with
    ``403``.  The first pass goes out directly; when it is blocked the whole
    flow is repeated through a live exit, and the exit that worked is returned
    in ``extra["proxy"]`` so the download can use the same one.
    """
    file_id = _file_id_for("argon", url)
    if not file_id:
        return HostResult(state="missing", detail="the link carries no Argon id")

    # A link on a new Argon domain is read from that domain.
    link_host = _host_of(url)
    origin = f"https://{link_host}" if link_host and _brand_of(link_host) == "argon" else _ARGON_ORIGIN
    page_url = f"{origin}/downlead/{file_id}"
    result, was_blocked = _argon_attempt(page_url, timeout=timeout, proxy=None)
    if result.state == "ready" or not was_blocked:
        return result

    tried: List[str] = []
    for exit_proxy in proxies.candidate_exits(page_url, timeout=min(timeout, 15)):
        tried.append(exit_proxy)
        retry, still_blocked = _argon_attempt(page_url, timeout=timeout, proxy=exit_proxy)
        if retry.state == "ready":
            return retry
        result = retry
        if not still_blocked:
            break
    if tried:
        result = HostResult(
            state="unknown",
            detail=f"{result.detail} (also through {len(tried)} exit(s))",
        )
    return result


def _parse_size(value: Any) -> Optional[int]:
    """Read a size such as ``61.01 MB`` into bytes."""
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return int(value)
    match = re.search(r"([0-9]+(?:\.[0-9]+)?)\s*(B|KB|MB|GB|TB)", str(value), re.I)
    if not match:
        return None
    number = float(match.group(1))
    units = {"b": 1, "kb": 1024, "mb": 1024**2, "gb": 1024**3, "tb": 1024**4}
    return int(number * units[match.group(2).lower()])


def _gofile_account_token(*, timeout: int = 45) -> str:
    """Return a GoFile guest account token, reusing a fresh one."""
    token = str(_GOFILE_ACCOUNT.get("token") or "")
    if token and float(_GOFILE_ACCOUNT.get("expires") or 0) > time.time():
        return token

    for attempt in range(3):
        try:
            status, body, _ = http.fetch(
                "https://api.gofile.io/accounts",
                timeout=timeout,
                headers={"Accept": "application/json", "Referer": "https://gofile.io/"},
                data={},
            )
        except Exception:  # noqa: BLE001
            status, body = 0, ""
        if status == 429:
            time.sleep(1.5 * (attempt + 1))
            continue
        try:
            payload = json.loads(body)
        except json.JSONDecodeError:
            break
        token = str(((payload or {}).get("data") or {}).get("token") or "")
        if token:
            _GOFILE_ACCOUNT["token"] = token
            _GOFILE_ACCOUNT["expires"] = time.time() + 3600
            return token
    return ""


def resolve_gofile(url: str, *, timeout: int = 45) -> HostResult:
    """Turn a GoFile folder link into a direct link for one file."""
    code = _file_id_for("gofile", url)
    if not code:
        return HostResult(state="missing", detail="the link carries no GoFile folder code")

    token = _gofile_account_token(timeout=timeout)
    if not token:
        return HostResult(
            state="blocked",
            detail="GoFile did not hand out a guest account; it limits how many "
            "guest accounts one address may create",
        )

    window = int(time.time() * 1000) // 14400000
    site = hashlib.sha256(
        f"{http.DEFAULT_UA}::en-US::{token}::{window}::12af056dacea0b".encode()
    ).hexdigest()

    api = (
        f"https://api.gofile.io/contents/{code}"
        "?page=1&pageSize=100&sortField=name&sortDirection=1"
    )
    try:
        status, body, _ = http.fetch(
            api,
            timeout=timeout,
            headers={
                "Accept": "application/json",
                "Authorization": f"Bearer {token}",
                "x-website-token": site,
                "Cookie": f"accountToken={token}",
                "Referer": "https://gofile.io/",
                "x-bl": "en-US",
            },
        )
    except Exception as exc:  # noqa: BLE001
        return HostResult(state="unknown", detail=f"could not reach GoFile: {exc}")
    if status >= 400:
        return HostResult(state="unknown", detail=f"GoFile returned HTTP {status}")

    try:
        payload = json.loads(body)
    except json.JSONDecodeError:
        return HostResult(state="unknown", detail="GoFile returned an unreadable answer")
    if not isinstance(payload, dict) or payload.get("status") != "ok":
        state = str((payload or {}).get("status") or "unknown")
        detail = (
            "GoFile is rate limiting this address"
            if state == "rateLimit"
            else f"GoFile did not return a folder listing ({state})"
        )
        return HostResult(state="blocked", detail=detail)

    files: List[Dict[str, Any]] = []
    for child in ((payload.get("data") or {}).get("children") or []):
        if child.get("type") != "file":
            continue
        files.append(
            {
                "name": str(child.get("name") or ""),
                "size": int(child.get("size") or 0),
                "md5": str(child.get("md5") or ""),
                "link": str(child.get("link") or ""),
            }
        )
    if not files:
        return HostResult(state="missing", detail="the GoFile folder is empty")

    first = files[0]
    return HostResult(
        url=first["link"],
        state="ready",
        detail="resolved through the GoFile API",
        file_name=first["name"],
        size=first["size"] or None,
        extra={"files": files},
    )


def resolve_mega(url: str, *, timeout: int = 45) -> HostResult:
    """Turn a MEGA link into the API download URL."""
    raw = _file_id_for("mega", url) or ""
    if "#" not in raw:
        return HostResult(state="missing", detail="the MEGA link does not contain a file key")
    handle, key = raw.split("#", 1)

    from . import mega

    try:
        resolved = mega.resolve_file(handle, key, timeout=timeout)
    except Exception as exc:  # noqa: BLE001
        return HostResult(state="unknown", detail=f"could not reach MEGA: {exc}")
    if not resolved:
        return HostResult(state="missing", detail="MEGA does not know this file")
    size, download_url = resolved
    return HostResult(
        url=download_url,
        state="ready",
        detail="resolved through the MEGA API",
        kind="mega",
        extra={"handle": handle, "key": key, "size": size},
    )


def resolve_direct(url: str, *, timeout: int = 45) -> HostResult:
    """Use a link that already points at a file."""
    try:
        status, _, headers = http.fetch(
            url,
            timeout=timeout,
            headers={"Range": "bytes=0-0"},
        )
    except Exception as exc:  # noqa: BLE001
        return HostResult(state="unknown", detail=f"the file could not be reached: {exc}")
    if status >= 400:
        return HostResult(state="unknown", detail=f"the file returned HTTP {status}")

    length = headers.get("content-length") or headers.get("Content-Length")
    size = int(length) if length and length.isdigit() else None
    name = urlparse(url).path.rsplit("/", 1)[-1] or None
    return HostResult(
        url=url,
        state="ready",
        detail="the link points at a file",
        file_name=name,
        size=size,
    )


RESOLVERS = {
    "hubcloud": resolve_hubcloud,
    "pixeldrain": resolve_pixeldrain,
    "argon": resolve_argon,
    "gofile": resolve_gofile,
    "mega": resolve_mega,
    "direct": resolve_direct,
}


def resolve(url: str, *, timeout: int = 45) -> HostResult:
    """Resolve one catalogue link into a downloadable URL."""
    info = classify(url)
    resolver = RESOLVERS.get(info["id"])
    if resolver is None:
        return HostResult(
            state="blocked",
            detail=f"{info['label']} cannot be resolved without opening the page",
        )
    try:
        return resolver(url, timeout=timeout)
    except Exception as exc:  # noqa: BLE001
        return HostResult(state="unknown", detail=f"resolver error: {exc}")
