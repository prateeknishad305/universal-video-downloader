"""Resolvers that turn a host file id into a direct download URL.

Every host used by the toonworld archive exposes its files differently:

* **Filepress** serves a JSON description of a file; the description carries
  the download URL.
* **GDFlix** renders a server side page that embeds the Google Drive link.
* **HubCloud** protects its page with a small JavaScript challenge and then
  hands the download URL to ``api/downloader.php``.
* **MEGA** stores its files behind its own API and needs the file key.
* **AppDrive** answers with a page that redirects to the real file.

Each resolver reports what it found through :class:`HostResult` so the caller
can fail over to the next host instead of guessing.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

from . import http

FILEPRESS_BASE = "https://new4.filepress.lat"
GDFLIX_BASE = "https://new10.gdflix.io"
HUBCLOUD_BASE = "https://hubcloud.link"
MEGA_BASE = "https://mega.nz"

_MISSING_MARKERS = (
    "file not found",
    "page not found",
    "no longer available",
    "invaild file id",
    "invalid file id",
    "not available anymore",
)

_DIRECT_MEDIA_RE = re.compile(
    r"https?://[^\"'\s<>\\]+?\.(?:mkv|mp4|webm|avi|m3u8|mp3)(?:\?[^\"'\s<>\\]*)?",
    re.I,
)
_DRIVE_RE = re.compile(
    r"https?://(?:drive|docs)\.google\.com/[^\"'\s<>\\]+", re.I
)
_CHALLENGE_RE = re.compile(r"window\.location\.replace\('([^']+)'\)")


@dataclass
class HostResult:
    """The outcome of resolving one host."""

    url: Optional[str] = None
    state: str = "unknown"
    detail: str = ""
    file_name: Optional[str] = None
    kind: str = "http"
    extra: Dict[str, Any] = field(default_factory=dict)

    @property
    def ready(self) -> bool:
        """True when a usable file URL was found."""
        return bool(self.url) and self.state == "ready"


def _looks_missing(body: str) -> bool:
    """Tell whether a host answered that the file is gone.

    The whole body is searched because the hosts put the notice deep inside
    their page, behind the meta tags and the scripts.
    """
    lowered = (body or "").lower()
    return any(marker in lowered for marker in _MISSING_MARKERS)


def _first_url(values: List[str]) -> Optional[str]:
    for value in values:
        if value:
            return value
    return None


def _session():
    """Return a cookie aware HTTP session, or ``None`` when unavailable."""
    try:
        from curl_cffi import requests as curl_requests
    except Exception:
        return None
    return curl_requests.Session(impersonate="chrome")


def _session_get(session, url: str, *, referer: Optional[str] = None, timeout: int = 45):
    headers = {"Accept": "text/html,application/xhtml+xml,*/*;q=0.8"}
    if referer:
        headers["Referer"] = referer
    response = session.get(url, headers=headers, timeout=timeout, allow_redirects=True)
    return response.status_code, response.text, dict(response.headers)


def _session_post_json(session, url: str, payload: Dict[str, Any], *, timeout: int = 45):
    response = session.post(
        url,
        json=payload,
        headers={"Accept": "application/json, text/plain, */*"},
        timeout=timeout,
    )
    return response.status_code, response.text, dict(response.headers)


def _extract_url(payload: Any, depth: int = 0) -> Optional[str]:
    """Find a download URL inside an arbitrary JSON structure."""
    if depth > 6:
        return None
    preferred = ("downloadurl", "download_url", "directurl", "direct_url", "fileurl",
                 "file_url", "link", "url", "href", "location")
    if isinstance(payload, dict):
        lowered = {str(key).lower(): value for key, value in payload.items()}
        for key in preferred:
            value = lowered.get(key)
            if isinstance(value, str) and value.startswith("http"):
                return value
        for value in payload.values():
            found = _extract_url(value, depth + 1)
            if found:
                return found
    elif isinstance(payload, list):
        for value in payload:
            found = _extract_url(value, depth + 1)
            if found:
                return found
    return None


# --------------------------------------------------------------------------- #
# host resolvers
# --------------------------------------------------------------------------- #


def _site_prefix(domain: Optional[str], fallback: str, default_path: str) -> str:
    """Build the prefix of a file page.

    The archive stores the whole prefix of the page a file lives on, for
    example ``https://hubcloud.mov/video/``.  The path matters because the
    hosts serve the same id under different paths, so it is kept.
    """
    if not domain:
        return f"{fallback}{default_path}"
    text = domain.strip()
    if not text.startswith("http"):
        text = f"https://{text.lstrip('/')}"
    text = text.split("?", 1)[0].split("#", 1)[0]
    if "//" in text:
        text = text.split("//", 1)[1]
    netloc, _, path = text.partition("/")
    if not netloc:
        return f"{fallback}{default_path}"
    path = f"/{path}" if path else default_path
    if not path.endswith("/"):
        path += "/"
    return f"https://{netloc}{path}"


def _netloc(prefix: str) -> str:
    """Return the scheme and host of a prefix."""
    parts = prefix.split("/", 3)
    if len(parts) < 3:
        return prefix.rstrip("/")
    return f"{parts[0]}//{parts[2]}"


def resolve_filepress(file_id: str, *, referer: Optional[str] = None,
                      timeout: int = 45, domain: Optional[str] = None) -> HostResult:
    """Resolve a Filepress id through its public JSON endpoint."""
    if not file_id:
        return HostResult(state="missing", detail="the link carries no Filepress id")
    prefix = _site_prefix(domain, FILEPRESS_BASE, "/file/")
    url = f"{_netloc(prefix)}/api/file/get/{file_id}"
    if referer:
        url = f"{url}?referrer={referer}"
    try:
        status, body, _ = http.fetch(url, timeout=timeout)
    except Exception as exc:  # noqa: BLE001
        return HostResult(state="unknown", detail=f"could not reach Filepress: {exc}")

    if status >= 400:
        return HostResult(state="unknown", detail=f"Filepress returned HTTP {status}")

    try:
        payload = json.loads(body)
    except json.JSONDecodeError:
        if _looks_missing(body):
            return HostResult(state="missing", detail="Filepress says the file does not exist")
        return HostResult(state="unknown", detail="Filepress returned an unreadable answer")

    if isinstance(payload, dict) and payload.get("status") is False:
        detail = (
            payload.get("statusText")
            or payload.get("error")
            or "Filepress does not know this file"
        )
        return HostResult(state="missing", detail=str(detail))

    direct = _extract_url(payload)
    if direct:
        return HostResult(url=direct, state="ready", detail="resolved through the Filepress API")

    name = None
    if isinstance(payload, dict):
        data = payload.get("data") if isinstance(payload.get("data"), dict) else payload
        name = data.get("fileName") or data.get("name") or data.get("title")
    return HostResult(
        state="page",
        detail="Filepress described the file but did not expose a download URL",
        file_name=name if isinstance(name, str) else None,
    )


def resolve_gdflix(file_id: str, *, timeout: int = 45,
                   domain: Optional[str] = None) -> HostResult:
    """Resolve a GDFlix id into the Google Drive link it wraps."""
    if not file_id:
        return HostResult(state="missing", detail="the link carries no GDFlix id")
    prefix = _site_prefix(domain, GDFLIX_BASE, "/file/")
    url = f"{prefix}{file_id}"
    try:
        status, body, _ = http.fetch(url, timeout=timeout)
    except Exception as exc:  # noqa: BLE001
        return HostResult(state="unknown", detail=f"could not reach GDFlix: {exc}")

    if status >= 400:
        return HostResult(state="missing", detail=f"GDFlix returned HTTP {status}")
    if _looks_missing(body):
        return HostResult(state="missing", detail="GDFlix says the file does not exist")

    drive = _first_url(_DRIVE_RE.findall(body))
    if drive:
        return HostResult(url=drive, state="ready", detail="resolved to a Google Drive link")
    direct = _first_url(_DIRECT_MEDIA_RE.findall(body))
    if direct:
        return HostResult(url=direct, state="ready", detail="resolved to a direct media file")
    return HostResult(
        state="page",
        detail="GDFlix returned a page without a file link",
        url=url,
    )


def resolve_hubcloud(file_id: str, *, timeout: int = 45,
                     domain: Optional[str] = None) -> HostResult:
    """Resolve a HubCloud id, passing its JavaScript challenge on the way."""
    if not file_id:
        return HostResult(state="missing", detail="the link carries no HubCloud id")
    prefix = _site_prefix(domain, HUBCLOUD_BASE, "/drive/")
    base = _netloc(prefix)
    page_url = f"{prefix}{file_id}"
    session = _session()
    body = ""
    status = 0
    headers: Dict[str, str] = {}

    try:
        if session is not None:
            for _ in range(3):
                status, body, headers = _session_get(
                    session, page_url, referer=base, timeout=timeout
                )
                challenge = _CHALLENGE_RE.search(body)
                if not challenge:
                    break
                page_url = challenge.group(1)
            try:
                status, body, headers = _session_get(
                    session, page_url, referer=base, timeout=timeout
                )
            except Exception:
                pass
        else:
            status, body, headers = http.fetch(page_url, timeout=timeout)
    except Exception as exc:  # noqa: BLE001
        return HostResult(state="unknown", detail=f"could not reach HubCloud: {exc}")

    if status == 401 or "forbidden" in (body or "")[:200].lower():
        return HostResult(state="missing", detail="HubCloud says the file does not exist")
    if _looks_missing(body):
        return HostResult(state="missing", detail="HubCloud says the file does not exist")
    if status >= 400:
        return HostResult(state="unknown", detail=f"HubCloud returned HTTP {status}")

    api_result = _hubcloud_download_api(
        session, file_id, timeout=timeout, base=base, page_url=page_url
    )
    if api_result.ready:
        return api_result

    direct = _first_url(_DIRECT_MEDIA_RE.findall(body))
    if direct:
        return HostResult(url=direct, state="ready", detail="resolved to a direct media file")

    return HostResult(
        state=api_result.state,
        detail=api_result.detail or "HubCloud did not hand out a download URL",
        url=page_url,
    )


def _hubcloud_download_api(session, file_id: str, *, timeout: int = 45,
                           base: str = HUBCLOUD_BASE,
                           page_url: Optional[str] = None) -> HostResult:
    """Ask ``api/downloader.php`` for the real file URL."""
    api_url = f"{base}/api/downloader.php"
    payload = {"id": file_id, "referer": page_url or f"{base}/drive/{file_id}"}
    try:
        if session is not None:
            status, body, _ = _session_post_json(session, api_url, payload, timeout=timeout)
        else:
            status, body, _ = http.fetch(
                api_url,
                timeout=timeout,
                headers={"Content-Type": "application/json"},
            )
    except Exception as exc:  # noqa: BLE001
        return HostResult(state="unknown", detail=f"could not reach the HubCloud API: {exc}")

    if status >= 400:
        return HostResult(state="unknown", detail=f"the HubCloud API returned HTTP {status}")

    try:
        data = json.loads(body)
    except json.JSONDecodeError:
        direct = _first_url(_DIRECT_MEDIA_RE.findall(body))
        if direct:
            return HostResult(url=direct, state="ready", detail="resolved through the HubCloud API")
        return HostResult(state="page", detail="the HubCloud API returned an advertisement")

    if isinstance(data, dict):
        link = data.get("link") or data.get("url") or data.get("downloadLink")
        if isinstance(link, str) and link.startswith("http"):
            return HostResult(url=link, state="ready", detail="resolved through the HubCloud API")
        if data.get("success") is False or data.get("status") is False:
            message = data.get("message") or data.get("error") or "HubCloud does not know this file"
            return HostResult(state="missing", detail=str(message))
    return HostResult(state="page", detail="the HubCloud API did not return a file link")


def resolve_appdrive(file_id: str, *, timeout: int = 45) -> HostResult:
    """Resolve an AppDrive id by following its JavaScript redirect."""
    if not file_id:
        return HostResult(state="missing", detail="the link carries no AppDrive id")
    url = f"https://appdrive.life/api/download/{file_id}"
    referer = f"https://appdrive.life/file/{file_id}"
    for _ in range(5):
        try:
            status, body, _ = http.fetch(url, referer=referer, timeout=timeout)
        except Exception as exc:  # noqa: BLE001
            return HostResult(state="unknown", detail=f"could not reach AppDrive: {exc}")
        if status >= 400:
            return HostResult(state="unknown", detail=f"AppDrive returned HTTP {status}")
        match = re.search(r"window\.location\.replace\('([^']+)'\)", body)
        if match:
            url = match.group(1)
            continue
        direct = _first_url(_DIRECT_MEDIA_RE.findall(body)) or _extract_url(
            re.search(r"finalUrl\s*=\s*[\"']([^\"']+)", body).group(1)
            if re.search(r"finalUrl\s*=\s*[\"']([^\"']+)", body)
            else None
        )
        if direct:
            return HostResult(url=direct, state="ready", detail="resolved through AppDrive")
        return HostResult(state="page", detail="AppDrive returned an advertisement page")
    return HostResult(state="unknown", detail="the AppDrive redirect chain did not terminate")


def resolve_mega(file_id: str, *, timeout: int = 45) -> HostResult:
    """Resolve a MEGA handle and key into the API download URL."""
    handle, key = split_mega_id(file_id)
    if not handle or not key:
        return HostResult(
            state="missing",
            detail="the MEGA link does not contain a file key",
        )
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


def split_mega_id(file_id: str) -> Tuple[str, str]:
    """Split a MEGA identifier into its handle and its file key."""
    if not file_id:
        return "", ""
    value = file_id.split("?")[0].strip()
    if "#" in value:
        handle, key = value.split("#", 1)
        handle = handle.rstrip("/").rsplit("/", 1)[-1]
        return handle.strip(), key.strip()
    if "/" in value:
        parts = [part for part in value.split("/") if part]
        if len(parts) >= 2:
            return parts[-2], parts[-1]
    return value, ""


RESOLVERS = {
    "filepress": resolve_filepress,
    "gdflix": resolve_gdflix,
    "hubcloud": resolve_hubcloud,
    "appdrive": resolve_appdrive,
    "mega": resolve_mega,
}


_HOST_ALIASES = {
    "filepress": "filepress",
    "filebee": "filepress",
    "gdflix": "gdflix",
    "hubcloud": "hubcloud",
    "appdrive": "appdrive",
    "mega": "mega",
    "megadrive": "mega",
}

_HOST_NEEDLES = (
    ("filepress", ("filepress", "filebee")),
    ("gdflix", ("gdflix",)),
    ("hubcloud", ("hubcloud",)),
    ("appdrive", ("appdrive",)),
    ("mega", ("mega", "megadrive")),
)


def _host_name(value: str) -> str:
    """Reduce a host label or URL to the name of the site."""
    text = (value or "").strip().lower()
    if not text:
        return ""
    if "//" in text:
        text = text.split("//", 1)[1]
    text = text.split("/", 1)[0]
    text = text.split("@")[-1]
    text = text.split(":", 1)[0]
    return re.sub(r"[^a-z0-9]+", "", text)


def normalize_host(host: str) -> str:
    """Map a host label or URL onto the key used by :data:`RESOLVERS`.

    The archive used to store a plain label (``HubCloud``) and now stores the
    full prefix of the file page (``https://hubcloud.mov/drive/``).  Both have
    to land on the same resolver.
    """
    value = (host or "").strip().lower()
    if not value:
        return ""
    name = _host_name(value)
    if not name:
        return ""
    if name in _HOST_ALIASES:
        return _HOST_ALIASES[name]
    for key, needles in _HOST_NEEDLES:
        for needle in needles:
            if needle in name:
                return key
    return re.sub(r"[^a-z0-9]+", "", value)


_FALLBACK_DOMAINS = {
    "filepress": ("new4.filepress.lat", "new3.filepress.lat", "filepress.lat"),
    "gdflix": ("gdflix.dev", "new10.gdflix.io", "gdflix.io"),
    "hubcloud": ("hubcloud.mov", "hubcloud.link", "hubcloud.click"),
}


def _fallback_domains(key: str, domain: Optional[str]) -> List[str]:
    """Return the sibling domains of a host, used when an id moved."""
    current = ""
    if domain:
        current = domain.strip().lower().lstrip("/")
        if "://" in current:
            current = current.split("://", 1)[1]
        current = current.split("/", 1)[0]
    siblings = []
    for candidate in _FALLBACK_DOMAINS.get(key, ()):  # type: ignore[arg-type]
        if candidate != current:
            siblings.append(candidate)
    return siblings


def _run_resolver(resolver, key: str, file_id: str, *, referer: Optional[str],
                  timeout: int, domain: Optional[str]) -> HostResult:
    """Call a resolver with the arguments it understands."""
    if key == "filepress":
        return resolver(file_id, referer=referer, timeout=timeout, domain=domain)
    if key in {"hubcloud", "gdflix"} and domain:
        return resolver(file_id, timeout=timeout, domain=domain)
    try:
        return resolver(file_id, timeout=timeout)
    except TypeError:
        return resolver(file_id)


def resolve(host: str, file_id: str, *, referer: Optional[str] = None,
            timeout: int = 45, domain: Optional[str] = None) -> HostResult:
    """Resolve *file_id* on *host* into a downloadable URL.

    *domain* is the file page prefix the archive stored, for example
    ``https://hubcloud.mov/video/``.  When it is given the resolver uses the
    domain the site currently serves instead of the hard coded one.  When the
    id is unknown on that domain the sibling domains of the same host are
    tried, because the hosts move their files between domains.
    """
    key = normalize_host(host)
    resolver = RESOLVERS.get(key)
    if resolver is None:
        return HostResult(state="unknown", detail=f"no resolver for host '{host}'")
    result = _run_resolver(
        resolver, key, file_id, referer=referer, timeout=timeout, domain=domain
    )
    if result.state == "missing":
        for sibling in _fallback_domains(key, domain):
            retry = _run_resolver(
                resolver, key, file_id, referer=referer, timeout=timeout,
                domain=sibling,
            )
            if retry.ready:
                return retry
    return result
