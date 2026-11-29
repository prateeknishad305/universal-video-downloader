"""Native support for toonworld4all.me.

The site is a WordPress front end that links every season page to a companion
*archive* app.  The archive app is a single-page application, but it server
renders its data into the page as a JSON blob (``window.__PROPS__``), which
makes the whole catalogue machine readable without executing any JavaScript:

* A season page lists one entry per episode, e.g.
  ``https://archive.toonworld4all.me/episode/naruto-shippuden-1x373``
* An episode page exposes ``metadata`` (title, episode number, air date,
  runtime, poster) and ``encodes`` -- one per quality, each holding the
  ``files`` that are offered for that quality on every supported host.

The ``link`` of each file is an encrypted redirect token.  The archive app
decodes it server side; asking it for a token with a *fresh* session returns
the destination page, which spells out the real file URL.

Supported hosts: HubCloud, Filepress, GDFlix and MEGA.
"""

from __future__ import annotations

import atexit
import json
import re
import threading
import time
from typing import Any, Dict, List, Optional, Tuple

from . import http, proxies, toonworld_hosts

SITE = "toonworld4all.me"
ARCHIVE = "archive.toonworld4all.me"

_EPISODE_RE = re.compile(
    rf"https?://{re.escape(ARCHIVE)}/episode/(?P<slug>[a-z0-9\-]+)", re.I
)
_MOVIE_RE = re.compile(
    rf"https?://{re.escape(ARCHIVE)}/movie/(?P<slug>[a-z0-9\-]+)", re.I
)
# A detail page on the WordPress front end points at the archive.
_DETAIL_RE = re.compile(
    rf"https?://{re.escape(ARCHIVE)}/(?:episode|movie)/[a-z0-9\-]+", re.I
)
# A link from the front end to another detail page (show or movie).
_SHOW_LINK_RE = re.compile(
    rf"https?://(?:www\.)?{re.escape(SITE)}/[a-z0-9\-_]+/?", re.I
)

# WordPress plumbing and the site's own index pages are not titles.
_NOT_A_TITLE = (
    "/comments",
    "/feed",
    "/xmlrpc",
    "/wp-admin",
    "/wp-content",
    "/wp-json",
    "/wp-includes",
    "/author",
    "/page",
    "/tag",
    "/category",
    "/search",
    "/hindi-dubbed",
    "/english-dubbed",
    "/multi-audio",
    "/first-on-ne",
    "/exclusive-shows",
    "/dmca",
    "/privacy",
    "/terms",
    "/contact",
    "/about",
)
_PROPS_RE = re.compile(r"window\.__PROPS__\s*=\s*(\{.*?\});?\s*</script>", re.S)
_CODE_RE = re.compile(r'<code[^>]*>(.*?)</code>', re.S)
_TAG_RE = re.compile(r"<[^>]+>")
# The front end lists its titles in two shapes: a heading with a link (the
# category, tag and home pages) and a list item (the "all movies" pages).
_CARD_HEADING_RE = re.compile(
    r'<h[234][^>]*>\s*<a[^>]+href="(?P<url>[^"]+)"[^>]*>(?P<title>[^<]{2,160})', re.I
)
_CARD_LIST_RE = re.compile(
    r'<li[^>]*>.{0,400}?<a[^>]+href="(?P<url>[^"]+)"[^>]*>(?P<title>[^<]{2,160})', re.S | re.I
)
# A season page lists every episode in an accordion: the heading carries the
# episode title and the link that follows points at the archive episode.
_HEADING_TITLE_RE = re.compile(
    r'mks_accordion_heading[^>]*><strong>(?P<title>[^<]+)</strong>', re.I
)
_EPISODE_HREF_RE = re.compile(
    r'href="(?P<url>(?:https?://[^"]+)?/episode/(?P<slug>[a-z0-9\-]+))"', re.I
)
# Some seasons link through the archive redirect instead of the episode.
_REDIRECT_HREF_RE = re.compile(
    r'href="(?P<url>(?:https?://[^"]+)?/redirect/(?P<token>[a-z0-9\-]+))"', re.I
)


class ToonWorldError(Exception):
    """Raised when a toonworld4all.me page cannot be parsed."""


def matches(url: str) -> bool:
    """True when *url* points at a page this source understands."""
    return bool(re.search(re.escape(SITE), url or "", re.I))


def _unwrap_props(html_text: str) -> Dict[str, Any]:
    match = _PROPS_RE.search(html_text)
    if not match:
        raise ToonWorldError("The page did not contain any episode data.")
    raw = match.group(1).replace('\\"', '"').replace("\\'", "'")

    try:
        props = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ToonWorldError("The episode data on the page could not be decoded.") from exc
    data = (props.get("data") or {}).get("data")
    if not data:
        raise ToonWorldError("The page did not contain any episode data.")
    return data


def _quality_slug(encode: Dict[str, Any]) -> str:
    resolution = (encode.get("resolution") or "video").lower()
    codec = (encode.get("codec") or "").lower().replace(".", "").replace(" ", "")
    slug = f"{resolution}-{codec}" if codec else resolution
    if encode.get("is_hq"):
        slug += "-hq"
    if encode.get("bit_depth"):
        slug += f"-{encode['bit_depth']}bit"
    return re.sub(r"[^a-z0-9\-]+", "-", slug).strip("-")


def _host_slug(host: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", (host or "host").lower()).strip("-")


# --------------------------------------------------------------------------- #
# season pages
# --------------------------------------------------------------------------- #


def probe_season(url: str) -> Dict[str, Any]:
    """Turn a season page into a playlist of episodes."""
    return probe_show(url)


# --------------------------------------------------------------------------- #
# detail pages (shows and movies)
# --------------------------------------------------------------------------- #


def probe_show(url: str, body: Optional[str] = None) -> Dict[str, Any]:
    """Turn a show page into a playlist of episode URLs."""
    if body is None:
        status, body, _ = proxies.fetch_with_exit(url)
        if status >= 400:
            raise ToonWorldError(f"The page returned HTTP {status}.")

    entries: List[Dict[str, Any]] = []
    seen = set()
    headings = [
        (match.start(), re.sub(r"\s+", " ", match.group("title")).strip())
        for match in _HEADING_TITLE_RE.finditer(body)
    ]

    def _title_for(position: int, fallback: str) -> str:
        title = ""
        for heading_position, heading_title in headings:
            if heading_position >= position:
                break
            title = heading_title
        return title or fallback

    for match in _EPISODE_HREF_RE.finditer(body):
        key = match.group("slug")
        if key in seen:
            continue
        seen.add(key)
        entries.append(
            {
                "id": key,
                "title": _title_for(match.start(), key.replace("-", " ").title()),
                "url": f"https://{ARCHIVE}/episode/{key}",
                "duration": None,
                "thumbnail": None,
                "uploader": None,
            }
        )

    for match in _REDIRECT_HREF_RE.finditer(body):
        token = match.group("token")
        if token in seen:
            continue
        seen.add(token)
        redirect_url = match.group("url")
        if not redirect_url.lower().startswith("http"):
            redirect_url = f"https://{ARCHIVE}{redirect_url}"
        entries.append(
            {
                "id": token,
                "title": _title_for(match.start(), token.replace("-", " ").title()),
                "url": redirect_url,
                "duration": None,
                "thumbnail": None,
                "uploader": None,
            }
        )

    if not entries:
        # Fall back to a plain scan for episode links.
        for match in _EPISODE_RE.finditer(body):
            key = match.group("slug")
            if key in seen:
                continue
            seen.add(key)
            entries.append(
                {
                    "id": key,
                    "title": key.replace("-", " ").title(),
                    "url": f"https://{ARCHIVE}/episode/{key}",
                    "duration": None,
                    "thumbnail": None,
                    "uploader": None,
                }
            )

    if not entries:
        raise ToonWorldError("No episodes were found on that page.")

    title = re.search(r"<title>(.*?)</title>", body, re.S)
    show_title = title.group(1).split("|")[0].strip() if title else "Show"
    show_title = re.sub(r"^Download\s+", "", show_title, flags=re.I)

    return {
        "kind": "playlist",
        "id": re.sub(r"[^a-z0-9]+", "-", url.lower())[-60:],
        "title": show_title,
        "uploader": "ToonWorld4All",
        "thumbnail": None,
        "webpage_url": url,
        "playlist_count": len(entries),
        "entries": entries,
        "extractor": "ToonWorld4All",
    }


def archive_item_url(url: str, body: Optional[str] = None) -> Optional[str]:
    """Return the archive URL that a front-end detail page points at.

    A show page points at one archive page per episode and a movie page at
    a single ``/movie/`` page.
    """
    if body is None:
        status, body, _ = proxies.fetch_with_exit(url)
        if status >= 400:
            return None
    movie = _MOVIE_RE.search(body)
    if movie:
        return f"https://{ARCHIVE}/movie/{movie.group('slug')}"
    episode = _EPISODE_RE.search(body)
    if episode:
        return f"https://{ARCHIVE}/episode/{episode.group('slug')}"
    return None


def _is_title_link(link: str) -> bool:
    """True when a front-end link points at a show or a movie."""
    lowered = link.lower()
    if lowered.endswith(SITE):
        return False
    path = re.sub(r"^https?://[^/]+", "", lowered)
    if any(path.startswith(bad) for bad in _NOT_A_TITLE):
        return False
    # The index pages ("all-movies-list_25", "tv-shows-list") are not titles.
    if re.search(r"(-list|_list)(_\d+)?$", path):
        return False
    return bool(path.strip("/"))


def _listing_cards(body: str) -> List[Tuple[str, str]]:
    """Return the (url, title) pairs a listing page shows.

    The navigation menu is on every page and its links look just like the
    title links, so only the content region is scanned.
    """
    import html as html_module

    marker = re.search(r'id="content"', body, re.I)
    if marker:
        body = body[marker.start():]

    cards: List[Tuple[str, str]] = []
    seen = set()
    for pattern in (_CARD_HEADING_RE, _CARD_LIST_RE):
        for match in pattern.finditer(body):
            link = match.group("url").strip()
            title = html_module.unescape(re.sub(r"\s+", " ", match.group("title"))).strip()
            if not link or link in seen:
                continue
            seen.add(link)
            cards.append((link, title))
    return cards


def probe_listing(url: str, body: Optional[str] = None, pages: int = 3) -> Dict[str, Any]:
    """Turn a category, tag, list or home page into a playlist of titles.

    Those pages list the shows and movies of the front end; each entry
    points at the detail page, which is then analysed for the episodes
    or the movie file.
    """
    if body is None:
        status, body, _ = proxies.fetch_with_exit(url)
        if status >= 400:
            raise ToonWorldError(f"The listing returned HTTP {status}.")

    entries: List[Dict[str, Any]] = []
    seen = set()

    def add(link: str, title: str) -> None:
        link = link.rstrip("/")
        key = link.lower()
        if key in seen or not _is_title_link(link):
            return
        seen.add(key)
        slug = link.rsplit("/", 1)[-1]
        entries.append(
            {
                "id": slug,
                "title": title or slug.replace("-", " ").title(),
                "url": f"{link}/",
                "duration": None,
                "thumbnail": None,
                "uploader": "ToonWorld4All",
            }
        )

    for link, title in _listing_cards(body):
        add(link, title)

    if not entries:
        # Fall back to a plain scan of the links on the page.
        marker = re.search(r'id="content"', body, re.I)
        region = body[marker.start():] if marker else body
        for match in _SHOW_LINK_RE.finditer(region):
            add(match.group(0), "")

    # Follow the pagination of a category or tag listing.
    page_urls = re.findall(
        rf'href="(https?://(?:www\.)?{re.escape(SITE)}/[^"]*?/page/\d+/)"', body, re.I
    )
    for next_url in list(dict.fromkeys(page_urls))[: max(0, pages - 1)]:
        try:
            status, next_body, _ = proxies.fetch_with_exit(next_url)
        except Exception:  # noqa: BLE001
            continue
        if status >= 400:
            continue
        for link, title in _listing_cards(next_body):
            add(link, title)

    if not entries:
        raise ToonWorldError("That page does not list any titles.")

    title = re.search(r"<title>(.*?)</title>", body, re.S)
    listing_title = title.group(1).split("|")[0].strip() if title else "ToonWorld4All"
    listing_title = re.sub(r"^Download\s+", "", listing_title, flags=re.I)

    return {
        "kind": "playlist",
        "id": re.sub(r"[^a-z0-9]+", "-", url.lower())[-60:],
        "title": listing_title,
        "uploader": "ToonWorld4All",
        "thumbnail": None,
        "webpage_url": url,
        "playlist_count": len(entries),
        "entries": entries,
        "extractor": "ToonWorld4All",
    }


# --------------------------------------------------------------------------- #
# episode pages
# --------------------------------------------------------------------------- #


def probe_episode(url: str) -> Dict[str, Any]:
    """Turn an episode or movie page into a video with one format per quality+host."""
    status, body, _ = proxies.fetch_with_exit(url)
    if status >= 400:
        raise ToonWorldError(f"The episode page returned HTTP {status}.")

    data = _unwrap_props(body)
    metadata = data.get("metadata") or {}
    encodes = data.get("encodes") or []
    if not encodes:
        raise ToonWorldError("That episode has no downloadable encodes.")

    qualities: List[Dict[str, Any]] = []
    formats: List[Dict[str, Any]] = []
    quality_map: Dict[str, Dict[str, Any]] = {}

    for encode in encodes:
        slug = _quality_slug(encode)
        label = (encode.get("readable") or {}).get("codec") or encode.get("resolution") or slug
        size = (encode.get("readable") or {}).get("size") or encode.get("size")
        height = encode.get("resolution")
        height_value = int(re.sub(r"[^0-9]", "", str(height)) or 0) if height else None

        sources = []
        for file_entry in encode.get("files") or []:
            host = file_entry.get("host") or "unknown"
            link = file_entry.get("link") or ""
            token = link.split("/redirect/")[-1] if "/redirect/" in link else ""
            # A site may also store a plain, direct file URL.  Those are used
            # as-is; only encrypted redirect tokens need decoding.
            direct = link if link.startswith("http") and "/redirect/" not in link else None
            source = {
                "host": host,
                "host_slug": _host_slug(host),
                "token": token,
                "direct": direct,
                "url": None,
                "status": "unknown",
                "error": None,
            }
            sources.append(source)
            formats.append(
                {
                    "format_id": f"{slug}-{_host_slug(host)}",
                    "ext": "mp4",
                    "height": height_value,
                    "fps": None,
                    "vcodec": encode.get("codec") or "unknown",
                    "acodec": "unknown",
                    "filesize": encode.get("size"),
                    "tbr": None,
                    "protocol": "https",
                    "format_note": f"{label} - {host}",
                    "dynamic_range": None,
                    "language": None,
                    "container": "mp4",
                    "host": host,
                    "quality_id": slug,
                    "token": token,
                }
            )

        quality = {
            "id": slug,
            "label": f"{label}" + (f" - {size}" if size else ""),
            "hint": f"{len(sources)} host(s): " + ", ".join(s["host"] for s in sources),
            "selector": f"toonworld:{slug}",
            "kind": "merged",
            "height": height_value,
            "hdr": bool(encode.get("is_hq")),
            "size": encode.get("size"),
            "requires_merge": False,
            "sources": sources,
        }
        qualities.append(quality)
        quality_map[slug] = quality

    title = metadata.get("name") or "Episode"
    show = metadata.get("show") or ""
    if show and metadata.get("season") and metadata.get("episode"):
        full_title = f"{show} - S{metadata['season']}E{metadata['episode']} - {title}"
    elif show:
        full_title = f"{show} - {title}"
    else:
        full_title = title

    return {
        "kind": "video",
        "id": metadata.get("slug") or url.rsplit("/", 1)[-1],
        "title": full_title,
        "uploader": (metadata.get("encoder") or {}).get("name"),
        "thumbnail": metadata.get("poster"),
        "duration": (metadata.get("runtime") or 0) * 60 or None,
        "is_live": False,
        "webpage_url": url,
        "extractor": "ToonWorld4All",
        "ext": "mp4",
        "filesize": encodes[0].get("size") if encodes else None,
        "formats": formats,
        "qualities": qualities,
        "playlist_count": 0,
        "episode_number": metadata.get("episode"),
        "season_number": metadata.get("season"),
        "air_date": metadata.get("air"),
        "overview": metadata.get("overview"),
        "quality_map": quality_map,
    }


def probe(url: str) -> Dict[str, Any]:
    """Probe any toonworld4all.me URL.

    * an archive episode or movie page -> a video with its quality tiers
    * a show page                    -> a playlist of episodes
    * a movie page                   -> the movie, as a video
    * a category, tag, list or home page -> a playlist of titles
    """
    if re.search(rf"{re.escape(ARCHIVE)}/(episode|movie)/", url, re.I):
        analysis = probe_episode(url)
        analysis.pop("quality_map", None)
        return analysis

    status, body, _ = proxies.fetch_with_exit(url)
    if status >= 400:
        raise ToonWorldError(f"The page returned HTTP {status}.")

    episodes = _EPISODE_RE.findall(body)
    movies = _MOVIE_RE.findall(body)
    if episodes:
        # A show page: one archive link per episode.
        return probe_show(url, body)
    if movies:
        # A movie page: the file lives on the archive.
        analysis = probe_episode(f"https://{ARCHIVE}/movie/{movies[0]}")
        # Keep the page the user pasted.
        analysis["webpage_url"] = url
        return analysis
    return probe_listing(url, body)


# --------------------------------------------------------------------------- #
# link resolution
# --------------------------------------------------------------------------- #


# The archive blocks visitors that send bursts of requests, so the requests
# that read its pages are spaced out.
_ARCHIVE_REQUEST_DELAY = 2.5
_ARCHIVE_SESSION: Optional[http.Session] = None
_ARCHIVE_SESSION_LOCK = threading.Lock()
_BROWSER_LOCK = threading.RLock()
_LOCAL_SESSION: Optional[Any] = None


def _archive_session() -> http.Session:
    """Return the shared session that talks to the archive."""
    global _ARCHIVE_SESSION
    with _ARCHIVE_SESSION_LOCK:
        if _ARCHIVE_SESSION is None:
            _ARCHIVE_SESSION = http.Session(delay=_ARCHIVE_REQUEST_DELAY)
        return _ARCHIVE_SESSION


def resolve_interstitial(
    token: str,
    timeout: int = 60,
    *,
    session: Optional[http.Session] = None,
    cookies: Optional[Dict[str, str]] = None,
) -> Dict[str, Any]:
    """Read the download page of a redirect token.

    The archive app returns the destination page to a visitor that has no
    session cookie yet; that page spells out the file URL and carries the ad
    shortener that guards the real files.  The id it prints is a placeholder
    until the shortener has been passed, so the caller can fall back to a
    browser when the host rejects it.

    A visitor that already passed the ads is redirected instead of served the
    page; the location of that redirect is the file that has been unlocked.
    """
    if not token:
        return {"error": "The link did not contain a redirect token."}
    url = f"https://{ARCHIVE}/redirect/{token}"
    client = session or _archive_session()

    body = ""
    status = 0
    headers: Dict[str, str] = {}
    for attempt in range(3):
        try:
            status, body, headers = client.get(
                url,
                timeout=timeout,
                cookies=cookies,
                allow_redirects=False,
            )
        except Exception as exc:  # noqa: BLE001
            return {"error": f"Could not reach the redirect service: {exc}"}

        if proxies.blocked(status, body):
            proxy = proxies.working_proxy(url, timeout=min(timeout, 15))
            if proxy:
                exit_client = http.Session(delay=_ARCHIVE_REQUEST_DELAY)
                try:
                    status, body, headers = exit_client.get(
                        url,
                        timeout=timeout,
                        cookies=cookies,
                        allow_redirects=False,
                        proxy=proxy,
                    )
                    client = exit_client
                except Exception:  # noqa: BLE001
                    pass

        if status in (301, 302, 303, 307, 308):
            location = headers.get("location") or headers.get("Location") or ""
            host, file_id = host_id_from_url(location)
            return {
                "destination": location or None,
                "printed": None,
                "shortener": location or None,
                "host": host,
                "file_id": file_id,
                "unlocked": bool(host and file_id),
                "cookies": client.cookies,
                "error": None,
            }

        if status >= 400:
            return {"error": f"The redirect service returned HTTP {status}."}

        if _PROPS_RE.search(body) or _CODE_RE.search(body):
            break

        # The archive answers bursts of requests with the page it shows for an
        # unknown item, so the request is repeated after a short wait.
        if attempt < 2:
            time.sleep(2.0 + attempt * 2.0)
    else:
        return {
            "error": "The redirect service did not return a download page.",
            "destination": None,
            "printed": None,
            "shortener": None,
            "host": None,
            "file_id": None,
            "unlocked": False,
            "cookies": client.cookies,
        }

    props: Dict[str, Any] = {}
    match = _PROPS_RE.search(body)
    if match:
        raw = match.group(1).replace('\\"', '"').replace("\\'", "'")
        try:
            props = json.loads(raw)
        except json.JSONDecodeError:
            props = {}

    link = props.get("link") or {}
    printed = None
    for code_match in _CODE_RE.finditer(body):
        candidate = _TAG_RE.sub("", code_match.group(1)).strip()
        if candidate.startswith("http"):
            printed = candidate
            break

    shortener = props.get("destination") or None
    return {
        "destination": printed or shortener,
        "printed": printed,
        "shortener": shortener,
        "host": link.get("domain") or None,
        "file_id": link.get("hidden") or None,
        "unlocked": False,
        "cookies": client.cookies,
        "error": None,
    }


def resolve_destination(token: str, timeout: int = 60) -> Tuple[Optional[str], Optional[str]]:
    """Decode a redirect token into the real file URL.

    The archive app returns the destination page to a visitor that has no
    session cookie yet; that page prints the destination URL.  A second
    request with the same session is redirected straight to the ad shortener,
    so every token is resolved with a fresh session.
    """
    interstitial = resolve_interstitial(token, timeout=timeout)
    if interstitial.get("error"):
        return None, interstitial["error"]
    destination = interstitial.get("destination")
    if not destination:
        return None, "The redirect service did not reveal a destination URL."
    return destination, None


_HOST_PATTERNS = (
    ("hubcloud", re.compile(r"hubcloud\.[a-z.]+/(?:drive|video)/([A-Za-z0-9]{6,32})", re.I)),
    ("filepress", re.compile(r"(?:filepress|filebee)\.[a-z.]+/file/([A-Za-z0-9]{16,32})", re.I)),
    ("gdflix", re.compile(r"gdflix\.[a-z.]+/file/([A-Za-z0-9]{6,32})", re.I)),
    ("mega", re.compile(r"mega\.nz/file/([A-Za-z0-9_-]{8,64})#([A-Za-z0-9_-]{20,64})", re.I)),
    ("appdrive", re.compile(r"appdrive\.[a-z.]+/file/([A-Za-z0-9]{6,32})", re.I)),
)


def host_id_from_url(url: str) -> Tuple[Optional[str], Optional[str]]:
    """Map a host URL onto ``(host, file id)``."""
    for host, pattern in _HOST_PATTERNS:
        match = pattern.search(url or "")
        if match:
            if host == "mega":
                return host, f"{match.group(1)}#{match.group(2)}"
            return host, match.group(1)
    return None, None


_FILEPRESS_ID_RE = re.compile(r"^[A-Za-z0-9]{24}$")
_MEGA_HANDLE_LENGTHS = (22, 52)


def validate_host_id(host: str, file_id: str) -> Optional[str]:
    """Return a problem description when a host id cannot possibly work.

    Each host expects a different identifier format.  When the archive app
    stores an id in an older format the host rejects it outright, and it is
    much more useful to say so than to report a generic HTTP error.
    """
    if not file_id:
        return "the link carries no file id"
    key = toonworld_hosts.normalize_host(host)
    if key == "filepress" and not _FILEPRESS_ID_RE.match(file_id):
        return (
            f"invalid FilePress id '{file_id[:28]}' - FilePress only accepts a "
            "24 character object id"
        )
    if key == "appdrive" and len(file_id) < 6:
        return f"invalid AppDrive id '{file_id[:28]}' - AppDrive ids are at least 6 characters"
    if key == "mega":
        handle, file_key = toonworld_hosts.split_mega_id(file_id)
        if not file_key:
            return (
                f"incomplete MEGA link '{file_id[:28]}' - a MEGA link carries the "
                "file key after a '#', and without it the file cannot be read"
            )
        if len(handle) not in _MEGA_HANDLE_LENGTHS:
            return (
                f"invalid MEGA handle '{handle[:28]}' ({len(handle)} chars) - "
                "MEGA file handles are 22 or 52 characters"
            )
    return None


def probe_destination(url: str, timeout: int = 45) -> Dict[str, Any]:
    """Check whether a resolved destination actually serves a file.

    Returns a dict with ``state`` (one of ``ready``, ``missing``, ``blocked``,
    ``page`` or ``unknown``) and a human readable ``detail``.
    """
    if not url:
        return {"state": "unknown", "detail": "no destination URL"}

    try:
        status, body, headers = http.fetch(url, timeout=timeout)
    except Exception as exc:  # noqa: BLE001
        return {"state": "unknown", "detail": f"could not reach the host: {exc}"}

    content_type = (headers.get("content-type") or "").lower()
    lowered = body.lower() if isinstance(body, str) else ""

    # Several hosts answer "404 ! File Not Found" with an HTTP 200.
    if "file not found" in lowered[:400] or "no longer available" in lowered[:2000]:
        return {"state": "missing", "detail": "the host says the file does not exist"}
    if "invalid file id" in lowered[:2000] or "invaild file id" in lowered[:2000]:
        return {"state": "missing", "detail": "the host rejected the file id format"}

    if status == 404:
        return {"state": "missing", "detail": "HTTP 404 - the file does not exist on this host"}
    if status == 403:
        if "just a moment" in lowered or "cloudflare" in lowered:
            return {"state": "blocked", "detail": "blocked by a Cloudflare challenge"}
        return {"state": "blocked", "detail": "HTTP 403 - the host refused the request"}
    if status in (301, 302, 303, 307, 308):
        target = headers.get("location") or ""
        return {"state": "page", "detail": f"redirects to {target[:80]}"}
    if status >= 400:
        return {"state": "unknown", "detail": f"HTTP {status}"}

    if content_type.startswith("video/") or "octet-stream" in content_type:
        return {"state": "ready", "detail": f"serves {content_type.split(';')[0]}"}
    if "text/html" in content_type:
        if "page not found" in lowered:
            return {"state": "missing", "detail": "the host says the file was removed"}
        return {"state": "page", "detail": "returned a web page instead of a file"}
    return {"state": "unknown", "detail": f"HTTP {status} ({content_type or 'unknown type'})"}


def resolve_appdrive(file_id: str, timeout: int = 45) -> Tuple[Optional[str], Optional[str]]:
    """Resolve an AppDrive file id into its final download URL.

    AppDrive answers with a small HTML page that performs a JavaScript
    redirect carrying a signed token; the chain is followed here.
    """
    if not file_id:
        return None, "the link carries no AppDrive file id"
    url = f"https://appdrive.life/api/download/{file_id}"
    referer = f"https://appdrive.life/file/{file_id}"
    for _ in range(5):
        try:
            status, body, headers = http.fetch(url, referer=referer, timeout=timeout)
        except Exception as exc:  # noqa: BLE001
            return None, f"could not reach AppDrive: {exc}"
        if status >= 400:
            return None, f"AppDrive returned HTTP {status}"
        match = re.search(r"window\.location\.replace\('([^']+)'\)", body)
        if match:
            url = match.group(1)
            continue
        direct = re.search(
            r'"(https?://[^"]+\.(?:mp4|mkv|webm|avi|m3u8|zip)[^"]*)"', body, re.I
        ) or re.search(
            r'(?:finalUrl|final_url|downloadUrl|download_url)\s*[:=]\s*["\'](https?://[^"\']+)',
            body,
        )
        if direct:
            return direct.group(1), None
        return None, "AppDrive returned an advertisement page instead of a file link"
    return None, "AppDrive redirect chain did not terminate"


def resolve_sources(url: str, quality_id: str) -> List[Dict[str, Any]]:
    """Return the candidate file URLs for one quality, best host first.

    Every source is resolved through its host resolver.  The archive hands out
    a shortener protected link per host; when the ids it exposes turn out to
    be placeholders, a browser session is used to follow the shortener and to
    pick up the real links.
    """
    if not re.search(rf"{re.escape(ARCHIVE)}/(episode|movie)/", url, re.I):
        # A front-end page (a movie, for example) - find the archive item.
        archive_url = archive_item_url(url)
        if archive_url:
            url = archive_url
    analysis = probe_episode(url)
    quality = None
    for candidate in analysis.get("qualities", []):
        if candidate.get("id") == quality_id:
            quality = candidate
            break
    if quality is None:
        quality = (analysis.get("qualities") or [{}])[0]

    expected_size = quality.get("size")
    if not isinstance(expected_size, int):
        expected_size = None

    resolved: List[Dict[str, Any]] = []
    browser_links: Optional[Dict[str, Dict[str, Any]]] = None
    destinations: Dict[str, str] = {}
    archive_cookies: Dict[str, Dict[str, str]] = {}
    pending: List[Dict[str, Any]] = []
    archive = _archive_session()

    for source in quality.get("sources", []):
        token = source.get("token") or ""
        host = source.get("host") or ""
        destination: Optional[str] = None
        error: Optional[str] = None
        detail = ""
        state = "unknown"
        kind = "http"

        if source.get("direct"):
            destination = source["direct"]
            state = "ready"
            detail = "direct link from the archive"
        elif host.lower() == "appdrive" and token:
            destination, error = resolve_appdrive(token.rsplit("/", 1)[-1])
            detail = error or ""
        else:
            archive.clear_cookies()
            interstitial = resolve_interstitial(token, session=archive)
            error = interstitial.get("error")
            if error:
                detail = error
            else:
                file_id = interstitial.get("file_id")
                host_name = host or interstitial.get("host") or ""
                domain = interstitial.get("host")
                destination_url = interstitial.get("shortener") or interstitial.get(
                    "destination"
                )
                if destination_url:
                    destinations[token] = destination_url
                archive_cookies[token] = interstitial.get("cookies") or {}
                if not file_id and interstitial.get("printed"):
                    parsed_host, parsed_id = host_id_from_url(interstitial["printed"])
                    if parsed_host and parsed_id:
                        file_id = parsed_id
                        host_name = host_name or parsed_host
                        domain = domain or _host_domain(interstitial["printed"])
                if file_id:
                    problem = validate_host_id(host_name, file_id)
                    if problem:
                        state = "missing"
                        detail = problem
                    else:
                        result = toonworld_hosts.resolve(
                            host_name, file_id, referer=url, domain=domain
                        )
                        destination = result.url
                        state = result.state
                        detail = result.detail
                        kind = result.kind
                else:
                    detail = "the download page did not expose a file id"

        if destination and state == "ready" and kind != "mega":
            status = probe_destination(destination)
            if status.get("state") in {"missing", "blocked"}:
                state = status["state"]
                detail = status.get("detail") or detail
            elif status.get("state") == "ready":
                detail = status.get("detail") or detail

        entry = {
            "host": host,
            "token": token,
            "url": destination,
            "error": None if destination else (detail or error or "no destination"),
            "state": state,
            "detail": detail,
            "kind": kind,
            "expected_size": expected_size,
        }
        resolved.append(entry)
        if state != "ready" and token:
            pending.append(entry)

    if pending:
        browser_links = _browser_links_for_sources(
            quality,
            url,
            destinations=destinations,
            archive_cookies=archive_cookies,
        )
        for entry in pending:
            token = entry["token"]
            host = entry["host"]
            links = (browser_links.get(token) or {}).get("links") or []
            replacement = _match_browser_link(links, host, token) if links else None
            if replacement:
                replacement_problem = validate_host_id(
                    replacement.get("host") or "", replacement.get("file_id") or ""
                )
                if replacement_problem:
                    entry["state"] = "missing"
                    entry["detail"] = replacement_problem
                    entry["error"] = replacement_problem
                else:
                    result = toonworld_hosts.resolve(
                        replacement["host"],
                        replacement["file_id"],
                        referer=url,
                        domain=_host_domain(replacement.get("url") or ""),
                    )
                    entry["url"] = result.url or entry["url"]
                    entry["state"] = result.state
                    entry["detail"] = result.detail
                    entry["kind"] = result.kind
                    entry["error"] = None if entry["url"] else entry["error"]
            else:
                reason = (browser_links.get(token) or {}).get("error") or (
                    _browser_fallback_reason()
                )
                detail = entry["detail"]
                entry["detail"] = (
                    f"{detail}; {reason}" if detail and reason else (reason or detail)
                )
                entry["error"] = entry["detail"] or entry["error"]

    return resolved


def _browser_links_for_sources(
    quality: Dict[str, Any],
    url: str,
    timeout: int = 150,
    destinations: Optional[Dict[str, str]] = None,
    archive_cookies: Optional[Dict[str, Dict[str, str]]] = None,
) -> Dict[str, Dict[str, Any]]:
    """Follow every interstitial in a browser.

    The archive sends one shortener link per host, so every token is opened in
    a browser.  A local Chromium is used when the deployment has one, otherwise
    the links are collected through the remote Chromium service.  The result
    maps a token onto the links the shortener finally offered.  The answers are
    cached, because the shortener hands out the same links for a while.
    """
    tokens = [
        source.get("token")
        for source in quality.get("sources", [])
        if source.get("token")
    ]
    if not tokens:
        return {}

    collected: Dict[str, Dict[str, Any]] = {}
    pending = []
    for token in tokens:
        cached = _cached_browser_links(token)
        if cached is None:
            pending.append(token)
        else:
            collected[token] = cached
    if not pending:
        return collected

    budget = max(30, timeout // max(1, len(pending)))
    destinations = destinations or {}
    archive_cookies = archive_cookies or {}

    session = _local_browser_session(budget * 1000)
    if session is not None:
        with _BROWSER_LOCK:
            for token in pending:
                _collect_browser_links(
                    session,
                    token,
                    budget,
                    collected,
                    destinations.get(token),
                    archive_cookies.get(token),
                )
        return collected

    for token in pending:
        remote = _remote_browser_session(budget * 1000)
        if remote is None:
            break
        try:
            _collect_browser_links(
                remote,
                token,
                budget,
                collected,
                destinations.get(token),
                archive_cookies.get(token),
            )
        finally:
            remote.close()
    return collected


def _collect_browser_links(
    session,
    token: str,
    budget: int,
    collected: Dict[str, Dict[str, Any]],
    destination: Optional[str] = None,
    archive_cookies: Optional[Dict[str, str]] = None,
) -> None:
    """Follow one token and remember the links it offered."""
    outcome = _follow_token_in_session(
        session,
        token,
        budget,
        destination=destination,
        archive_cookies=archive_cookies,
    )
    links = outcome.get("links") or []
    if not links:
        links = _unlocked_links(token, archive_cookies)
    entry = {"links": links, "error": outcome.get("error") if not links else None}
    collected[token] = entry
    _cache_browser_links(token, entry)


def _unlocked_links(
    token: str, archive_cookies: Optional[Dict[str, str]] = None
) -> List[Dict[str, Any]]:
    """Ask the archive for the file now that the ads were passed.

    A visitor that comes back with the cookies of the session that read the
    download page is recognised, and the archive redirects to the file itself
    instead of handing out the shortener again.
    """
    archive = _archive_session()
    try:
        archive.clear_cookies()
        info = resolve_interstitial(token, session=archive, cookies=archive_cookies)
    except Exception:  # noqa: BLE001
        return []
    if not info.get("unlocked"):
        return []
    host = info.get("host")
    file_id = info.get("file_id")
    if not host or not file_id:
        return []
    return [{"host": host, "file_id": file_id, "url": info.get("destination")}]


def _local_browser_session(timeout_ms: int):
    """Return the shared local Chromium session.

    The session is kept open between resolutions: the browser profile holds
    the clearance that a challenge handed out, and Chromium locks a profile
    while it is open, so one session is used for the whole process.
    """
    from . import browser as browser_module

    if not browser_module.browser_available():
        return None
    global _LOCAL_SESSION
    with _BROWSER_LOCK:
        if _LOCAL_SESSION is not None:
            return _LOCAL_SESSION
        try:
            session = browser_module.BrowserSession(timeout_ms=timeout_ms)
            session.start()
        except Exception:  # noqa: BLE001
            return None
        _LOCAL_SESSION = session
        return session


def _close_local_browser_session() -> None:
    """Close the shared browser session when the process ends."""
    global _LOCAL_SESSION
    with _BROWSER_LOCK:
        session = _LOCAL_SESSION
        _LOCAL_SESSION = None
    if session is not None:
        try:
            session.close()
        except Exception:  # noqa: BLE001
            pass


atexit.register(_close_local_browser_session)


def _remote_browser_session(timeout_ms: int):
    """Open a session on the remote Chromium service, when there is one."""
    from . import remote_browser

    if not remote_browser.remote_available():
        return None
    try:
        session = remote_browser.RemoteBrowserSession(timeout_ms=timeout_ms)
        session.start()
        return session
    except Exception:  # noqa: BLE001
        return None


def _follow_token_in_session(
    session,
    token: str,
    timeout: int,
    destination: Optional[str] = None,
    archive_cookies: Optional[Dict[str, str]] = None,
) -> Dict[str, Any]:
    """Follow one interstitial inside an open browser session.

    The interstitial itself is read over plain HTTP, which passes the check
    the archive puts in front of it, so the browser only has to walk the ad
    shortener the archive sends the visitor to.  The cookies the archive
    handed out are given to the browser, because the archive recognises a
    visitor that comes back with them.
    """
    interstitial = f"https://{ARCHIVE}/redirect/{token}"
    session.isolated_context(domain=ARCHIVE)
    page = session.page
    try:
        props: Any = None
        if not destination:
            page.goto(interstitial, wait_until="domcontentloaded", timeout=timeout * 1000)
            page.wait_for_timeout(1500)
            try:
                props = page.evaluate("() => window.__PROPS__ || null")
            except Exception:
                props = None
            if not isinstance(props, dict) or not props:
                problem = _page_verification_problem(page, "the archive page")
                if problem:
                    return {"links": [], "error": problem, "final_url": page.url}
        props_links = _links_from_props(props)
        if not destination:
            destination = (props or {}).get("destination") if isinstance(props, dict) else None
        if not destination:
            if props_links:
                return {"links": props_links, "error": None, "final_url": page.url}
            destination = interstitial

        if archive_cookies:
            try:
                session.set_cookies(archive_cookies, ARCHIVE)
            except Exception:
                pass

        page.goto(destination, wait_until="domcontentloaded", timeout=timeout * 1000)
        deadline = time.monotonic() + timeout
        links: List[Dict[str, Any]] = []
        while time.monotonic() < deadline:
            links = _page_host_links(page)
            if links:
                break
            if not _same_host(page.url, destination):
                host, file_id = host_id_from_url(page.url)
                if host and file_id:
                    links = [{"host": host, "file_id": file_id, "url": page.url}]
                    break
            _advance_shortener(page, deadline)
            page.wait_for_timeout(2000)
        for candidate in props_links:
            if not any(
                candidate["file_id"] == link.get("file_id") for link in links
            ):
                links.append(candidate)
        if links:
            return {"links": links, "error": None, "final_url": page.url}
        return {
            "links": [],
            "error": _shortener_problem(page),
            "final_url": page.url,
        }
    except Exception as exc:  # noqa: BLE001
        return {"error": f"The browser could not follow the download page: {exc}"}


def _links_from_props(props: Any) -> List[Dict[str, Any]]:
    """Turn the file the interstitial names into a link candidate.

    The archive hands out the id of the file together with the page it lives
    on.  A visitor that already solved the ads gets the real id, everybody
    else gets a placeholder, so the candidate is only a fallback.
    """
    if not isinstance(props, dict):
        return []
    link = props.get("link")
    if not isinstance(link, dict):
        return []
    file_id = str(link.get("hidden") or "").strip()
    domain = str(link.get("domain") or "").strip()
    if not file_id or not domain:
        return []
    host = toonworld_hosts.normalize_host(domain)
    if not host:
        return []
    return [
        {
            "host": host,
            "file_id": file_id,
            "url": f"{domain.rstrip('/')}/{file_id}",
        }
    ]


def _advance_shortener(page, deadline: float) -> None:
    """Walk the ad shortener through the steps that need no verification.

    After the verification the shortener shows an article with a countdown and
    then a button that hands out the destination.  Those steps are mechanical,
    so the browser presses them until the destination is reached.  A
    verification widget is never touched.
    """
    while time.monotonic() < deadline:
        if _page_host_links(page):
            return
        if _shortener_state(page) == "captcha":
            return
        if not _click_next_step(page):
            return
        waiter = getattr(page, "wait_for_load_state", None)
        if callable(waiter):
            try:
                waiter("domcontentloaded", timeout=5000)
            except Exception:  # noqa: BLE001
                pass
        page.wait_for_timeout(800)


def _shortener_state(page) -> str:
    """Tell whether the shortener still waits for a verification."""
    try:
        state = page.evaluate(
            "() => {"
            " const marker = document.querySelector('input[name=action][value=captcha]');"
            " if (marker) return 'captcha';"
            " const text = document.body ? document.body.innerText.toLowerCase() : '';"
            " if (text.includes('tick the box') || text.includes(\"check you're human\")"
            " || text.includes('verify you are human') || text.includes('check you are human')"
            " || text.includes('confirm you are human') || text.includes('i am not a robot')"
            " || text.includes('human check'))"
            " return 'captcha';"
            " return 'open';"
            " }"
        )
    except Exception:
        return "open"
    return str(state or "open")


_CLICK_SCRIPT = (
    "() => {"
    " const pattern = /get\\s*link|continue|proceed|skip|next|download|open\\s+link|watch\\s+the\\s+ad/i;"
    " const captcha = /captcha|turnstile|recaptcha|hcaptcha/i;"
    " const blocked = node => {"
    "   const marker = ((node.id || '') + ' ' + (node.className || '') + ' '"
    "     + (node.getAttribute('name') || '') + ' ' + (node.getAttribute('value') || ''))"
    "     .toLowerCase();"
    "   if (captcha.test(marker)) return true;"
    "   let parent = node.parentElement;"
    "   let depth = 0;"
    "   while (parent && depth < 3) {"
    "     const name = (parent.tagName || '').toLowerCase();"
    "     if (name === 'body' || name === 'html') break;"
    "     const info = ((parent.id || '') + ' ' + (parent.className || '') + ' '"
    "       + (parent.getAttribute('name') || '')).toLowerCase();"
    "     if (captcha.test(info)) return true;"
    "     parent = parent.parentElement;"
    "     depth += 1;"
    "   }"
    "   return false;"
    " };"
    " const roots = [document];"
    " for (const frame of Array.from(document.querySelectorAll('iframe'))) {"
    "   try { if (frame.contentDocument) roots.push(frame.contentDocument); } catch (err) {}"
    " }"
    " for (const root of roots) {"
    "   const nodes = Array.from(root.querySelectorAll("
    "     'button, a, input[type=submit], input[type=button], [role=button], .btn'));"
    "   for (const node of nodes) {"
    "     if (blocked(node)) continue;"
    "     const href = (node.getAttribute('href') || '').toLowerCase();"
    "     if (/\\.(mp4|mkv|webm|avi|m3u8|mov|zip|rar)(\\?|#|$)/.test(href)) continue;"
    "     const text = (node.innerText || node.value || node.textContent || '').trim();"
    "     if (!text || text.length > 60) continue;"
    "     if (!pattern.test(text)) continue;"
    "     node.click();"
    "     return true;"
    "   }"
    " }"
    " return false;"
    "}"
)


def _click_next_step(page) -> bool:
    """Press the button that moves the shortener one step further."""
    try:
        clicked = page.evaluate(_CLICK_SCRIPT)
    except Exception:
        return False
    return bool(clicked)


def _verification_message(subject: str) -> str:
    """Explain that a verification has to be cleared by a person, once."""
    from .. import config

    return (
        f"{subject} asks for a Cloudflare verification; clear it once in the "
        f"browser profile ({config.BROWSER_PROFILE_DIR}) and the download of "
        "this episode works on its own afterwards"
    )


def _page_verification_problem(page, subject: str) -> Optional[str]:
    """Report a Cloudflare verification that did not finish on its own."""
    try:
        text = page.evaluate("() => document.body ? document.body.innerText : ''") or ""
    except Exception:
        text = ""
    lowered = (text or "").lower()
    if (
        "performing security verification" in lowered
        or "just a moment" in lowered
        or "checking your browser" in lowered
    ):
        return _verification_message(subject)
    return None


def _shortener_problem(page) -> str:
    """Describe why the ad shortener did not hand out a file link."""
    if _shortener_state(page) == "captcha":
        return _verification_message("the ad shortener")
    try:
        text = page.evaluate("() => document.body ? document.body.innerText : ''") or ""
    except Exception:
        text = ""
    try:
        frames = page.evaluate(
            "() => Array.from(document.querySelectorAll('iframe')).map(f => f.src).filter(Boolean)"
        )
    except Exception:
        frames = []
    lowered = (text or "").lower()
    if any("challenges.cloudflare.com" in str(frame) for frame in frames or []) or (
        "verify" in lowered or "verification" in lowered
    ):
        return _verification_message("the ad shortener")
    if "just a moment" in lowered or "checking your browser" in lowered:
        return "the ad shortener is still checking the browser"
    return "the ad shortener did not offer a file link"


def _page_host_links(page) -> List[Dict[str, Any]]:
    """Collect the host links a page offers."""
    try:
        found = page.evaluate(
            "() => Array.from(document.querySelectorAll('a[href]')).map(a => a.href)"
        )
    except Exception:
        return []
    links: List[Dict[str, Any]] = []
    for link in found or []:
        if not isinstance(link, str) or not link.startswith("http"):
            continue
        host, file_id = host_id_from_url(link)
        if host and file_id:
            links.append({"host": host, "file_id": file_id, "url": link})
    return links


def _same_host(first: str, second: str) -> bool:
    def netloc(url: str) -> str:
        match = re.match(r"https?://([^/]+)", url or "", re.I)
        return match.group(1).lower() if match else ""

    return netloc(first) == netloc(second)


def _host_domain(url: str) -> Optional[str]:
    """Return the host of a file page so the resolver can use that domain."""
    match = re.match(r"https?://([^/]+)", url or "", re.I)
    return match.group(1) if match else None


def _browser_fallback_reason() -> str:
    """Explain why the browser fallback could not run."""
    from . import browser as browser_module
    from . import remote_browser

    if not browser_module.browser_available():
        if remote_browser.remote_available():
            return "the remote browser could not open a session"
        return (
            "the browser fallback is not available on this deployment, "
            "so the file id could not be picked up from the rendered page"
        )
    return "the browser fallback did not find a file link on the rendered page"


def _match_browser_link(
    links: List[Dict[str, Any]], host: str, token: str
) -> Optional[Dict[str, Any]]:
    """Pick the browser link that belongs to *host*."""
    wanted = toonworld_hosts.normalize_host(host)
    for link in links:
        if toonworld_hosts.normalize_host(link.get("host") or "") == wanted:
            return link
    return links[0] if len(links) == 1 else None


_BROWSER_LINK_CACHE: Dict[str, Tuple[float, Dict[str, Any]]] = {}
_LINK_CACHE_TTL = 12 * 3600.0
_LINK_CACHE_ERROR_TTL = 600.0
_LINK_CACHE_LOCK = threading.Lock()


def _link_cache_path():
    """Return the file that keeps the links that were already resolved."""
    from .. import config

    return config.DATA_DIR / "toonworld-links.json"


def _load_link_cache() -> None:
    """Read the links that were resolved by an earlier run."""
    if _BROWSER_LINK_CACHE:
        return
    try:
        raw = json.loads(_link_cache_path().read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return
    if not isinstance(raw, dict):
        return
    for token, entry in raw.items():
        if not isinstance(entry, dict):
            continue
        links = entry.get("links")
        if isinstance(links, list):
            links = {"links": links, "error": entry.get("error")}
        if not isinstance(links, dict):
            continue
        try:
            stored_at = float(entry.get("stored_at") or 0)
        except (TypeError, ValueError):
            continue
        _BROWSER_LINK_CACHE[str(token)] = (stored_at, links)


def _save_link_cache() -> None:
    """Write the resolved links to disk."""
    payload = {
        token: {"stored_at": stored_at, **entry}
        for token, (stored_at, entry) in _BROWSER_LINK_CACHE.items()
    }
    try:
        path = _link_cache_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_name(path.name + ".tmp")
        temporary.write_text(json.dumps(payload), encoding="utf-8")
        temporary.replace(path)
    except Exception:  # noqa: BLE001
        pass


def _cached_browser_links(token: str) -> Optional[Dict[str, Any]]:
    """Return the links of a token when they are still fresh."""
    with _LINK_CACHE_LOCK:
        _load_link_cache()
        entry = _BROWSER_LINK_CACHE.get(token)
        if not entry:
            return None
        stored_at, links = entry
        ttl = _LINK_CACHE_TTL if links.get("links") else _LINK_CACHE_ERROR_TTL
        if time.time() - stored_at > ttl:
            _BROWSER_LINK_CACHE.pop(token, None)
            return None
        return links


def _cache_browser_links(token: str, links: Dict[str, Any]) -> None:
    """Remember the links of a token, also for the next run."""
    with _LINK_CACHE_LOCK:
        _load_link_cache()
        _BROWSER_LINK_CACHE[token] = (time.time(), dict(links))
        _save_link_cache()

