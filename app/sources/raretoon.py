"""Native support for Rare Toons India (rareanimes.foo).

The site publishes every series as a WordPress post.  A post carries a short
info block followed by one block per episode, and every episode lists the
download hosts it is mirrored on:

``Episode 171 - The Battle Begins``
``Hindi Sub - [WatchMultiQuality] [HubCloud] [WatchNow] [DLBeta] [Mega]``

The catalogue is read through the public WordPress REST API, the posts are
parsed into episodes and variants, and the links of the chosen host are
resolved into direct file URLs by :mod:`app.sources.raretoon_hosts`.
"""

from __future__ import annotations

import html as html_lib
import json
import logging
import re
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import parse_qs, urlparse
from urllib.parse import quote as querylib_quote

from .. import config
from . import http, raretoon_hosts

log = logging.getLogger(__name__)

SITE = "rareanimes.foo"
API_BASE = config.RARETOON_API_BASE

_INFO_FIELDS = (
    ("full_name", r"(?:\U0001F4F0\s*)?Full\s*Name\s*:\s*(.+)"),
    ("season", r"(?:\U0001F342\s*)?Season\s*:\s*(.+)"),
    ("episode_count", r"(?:\U0001F39E\s*)?Episodes\s*:\s*(\d+)"),
    ("release_year", r"(?:\U0001F553\s*)?Release\s*Year\s*:\s*(.+)"),
    ("runtime", r"(?:\u23F1\s*)?Run\s*Time\s*:\s*(.+)"),
    ("genre", r"(?:\U0001F3AD\s*)?Genre\s*:\s*(.+)"),
    ("language", r"(?:\U0001F50A\s*)?Language\s*:\s*(.+)"),
    ("quality", r"(?:\U0001F3AC\s*)?Quality\s*:\s*(.+)"),
    ("synopsis", r"(?:\u2728\s*)?(?:Synopsis|Storyline|Movie\s*Story)\s*:\s*(.+)"),
)

_EPISODE_RE = re.compile(r"^(?:ep|episode)s?\.?\s*(\d{1,3})\s*(?:[\u2013\u2014\-:.)]\s*)?(.*)$", re.I)
_INFO_LINE_RE = re.compile(r"^\W*episodes?\s*[:=]", re.I)
_LABEL_RE = re.compile(r"^.*?\s*[\u2013\u2014-]\s*(?:Download|Watch|Links?|Download\s+Links?)\s*$", re.I)
_LANGUAGE_RE = re.compile(
    r"^(?:Hindi|English|Tamil|Telugu|Marathi|Bengali|Kannada|Malayalam|Punjabi|Gujarati|"
    r"Odia|Assamese|Nepali|Japanese|Korean|Chinese)\b(?:\s+(?:Fan\s?Dub|Dub|Dubbed|Sub|"
    r"Subbed|ORG|Dual\s+Audio|FanSub))*$",
    re.I,
)
_LABEL_TAIL_RE = re.compile(r"\s*[\u2013\u2014-]\s*(?:Download|Watch|Links?|Download\s+Links?)\s*$", re.I)
_PREFIX_LABEL_RE = re.compile(r"^(.*?)\s*[\u2013\u2014-]\s*(?:\[|\()?.*$", re.S)
_TITLE_LABEL_RE = re.compile(
    r"(Hindi|English|Tamil|Telugu|Marathi|Bengali|Kannada|Malayalam|Punjabi|Gujarati|Odia|"
    r"Assamese|Nepali|Japanese|Korean|Chinese)\b(\s+(?:Fan\s?Dub|Dub|Dubbed|Sub|Subbed|Uncut|NF|"
    r"AMZN|BluRay|CR))*$",
    re.I,
)
_ANCHOR_MARKERS = {
    "watchmultiquality",
    "hubcloud",
    "watchnow",
    "dlbeta",
    "mega",
    "zip",
    "zip - pixel",
    "zip - cloud",
    "raretoons",
    "rareanimesindia",
    "click here",
    "watch/download",
    "download",
}
_BLOCK_SPLIT_RE = re.compile(
    r"(</p\s*>|</h[1-6]\s*>|</li\s*>|</div\s*>|</tr\s*>|<hr\s*/?>|<br\s*/?>)", re.I
)
_OPENING_TAG_RE = re.compile(r"^<\s*(p|h[1-6]|li|div|tr)\b", re.I)
_CLOSING_TAG_RE = re.compile(r"^</\s*(p|h[1-6]|li|div|tr)\b", re.I)
_VOID_TAG_RE = re.compile(r"^<\s*(hr|br)\b", re.I)
_ANCHOR_RE = re.compile(r"<a\b[^>]*?href\s*=\s*([\"'])(.*?)\1[^>]*>(.*?)</a>", re.I | re.S)
_SCRIPT_RE = re.compile(r"<(script|style)\b[^>]*>.*?</\1>", re.I | re.S)
_STRIP_TAGS_RE = re.compile(r"<[^>]+>")
_ZERO_WIDTH_RE = re.compile(r"[\u200B-\u200D\uFEFF]")
_SLUG_RE = re.compile(r"[^a-z0-9]+")


class RareToonError(Exception):
    """Raised when a rareanimes.foo page cannot be parsed."""


# --------------------------------------------------------------------------- #
# helpers
# --------------------------------------------------------------------------- #


def matches(url: str) -> bool:
    """True when *url* points at a page this source understands."""
    lowered = (url or "").lower()
    return "rareanimes" in lowered or "raretoonsindia" in lowered


def _host_of(url: str) -> str:
    return (urlparse(url).hostname or "").lower()


def _slugify(value: str) -> str:
    return _SLUG_RE.sub("-", (value or "").strip().lower()).strip("-")


def slug_from_url(url: str) -> str:
    """Read the post slug out of a catalogue URL."""
    path = urlparse(url).path or ""
    parts = [part for part in path.split("/") if part]
    if not parts:
        return ""
    if parts[0].lower() == "episode":
        return ""
    return parts[0]


def episode_from_url(url: str) -> Optional[Tuple[str, int]]:
    """Read the slug and episode number out of a virtual episode URL."""
    path = urlparse(url).path or ""
    parts = [part for part in path.split("/") if part]
    if len(parts) >= 3 and parts[1].lower() == "episode":
        try:
            return parts[0], int(parts[2])
        except ValueError:
            return None
    return None


def variant_from_url(url: str) -> Optional[str]:
    """Read the requested variant out of a virtual episode URL."""
    query = parse_qs(urlparse(url).query or "")
    values = query.get("variant") or []
    return values[0] if values else None


def episode_url(slug: str, number: Optional[int], variant: Optional[str] = None) -> str:
    """Build the virtual URL of one episode."""
    base = f"{API_BASE.split('/wp-json')[0]}/{slug}/"
    if number is None:
        return base
    url = f"{base}episode/{number}/"
    if variant:
        url = f"{url}?variant={variant}"
    return url


def _html_text(html: str) -> str:
    """Strip tags and normalise whitespace."""
    cleaned = _SCRIPT_RE.sub(" ", html or "")
    cleaned = re.sub(r"<(br|hr)\b[^>]*>", " ", cleaned, flags=re.I)
    cleaned = _STRIP_TAGS_RE.sub("", cleaned)
    cleaned = html_lib.unescape(cleaned)
    cleaned = _ZERO_WIDTH_RE.sub("", cleaned)
    return re.sub(r"\s+", " ", cleaned).strip()


def _strip_anchors(html: str) -> str:
    return re.sub(r"<a\b[^>]*>.*?</a>", " ", html or "", flags=re.I | re.S)


def _anchors(html: str) -> List[Dict[str, str]]:
    """Read every anchor of a block."""
    found: List[Dict[str, str]] = []
    for match in _ANCHOR_RE.finditer(html or ""):
        url = html_lib.unescape(match.group(2)).strip()
        if not url or url.startswith("#") or url.lower().startswith("javascript:"):
            continue
        found.append({"url": url, "label": _html_text(match.group(3))})
    return found


def _blocks(html: str) -> List[Dict[str, Any]]:
    """Split a post body into block level chunks."""
    chunks = _BLOCK_SPLIT_RE.split(_SCRIPT_RE.sub("", html or ""))
    blocks: List[Dict[str, Any]] = []
    tag = "p"

    for chunk in chunks:
        if not chunk or not chunk.strip():
            continue
        if _CLOSING_TAG_RE.match(chunk):
            tag = _CLOSING_TAG_RE.match(chunk).group(1).lower()
            continue
        if _VOID_TAG_RE.match(chunk):
            continue

        part = chunk.strip()
        if not part:
            continue
        if _OPENING_TAG_RE.match(part):
            tag = _OPENING_TAG_RE.match(part).group(1).lower()

        text = _html_text(part)
        links = _anchors(part)
        prefix = _html_text(_strip_anchors(part)).replace("[", "").replace("]", "")
        if not text and not links:
            continue
        blocks.append({"tag": tag, "text": text, "prefix": prefix, "links": links})

    return blocks


def _normalize_label(label: str) -> str:
    cleaned = _LABEL_TAIL_RE.sub("", (label or "").strip())
    cleaned = re.sub(r"\s*[\[\(]\s*[\]\)]\s*$", "", cleaned)
    return cleaned.strip()


def _is_label(text: str) -> bool:
    value = (text or "").strip()
    if not value or len(value) > 60:
        return False
    if _LABEL_RE.match(value):
        return True
    return bool(_LANGUAGE_RE.match(value))


def _label_from_prefix(prefix: str) -> Optional[str]:
    value = (prefix or "").strip()
    if not value:
        return None
    match = _PREFIX_LABEL_RE.match(value)
    if not match:
        return None
    label = _normalize_label(match.group(1))
    return label or None


def _label_from_anchor(links: List[Dict[str, str]]) -> Optional[str]:
    if not links:
        return None
    label = (links[0].get("label") or "").strip()
    if not label or label.lower() in _ANCHOR_MARKERS:
        return None
    return label


def _split_title_label(rest: str) -> Tuple[str, Optional[str]]:
    """Split the tail of an episode header into a title and a label."""
    value = (rest or "").strip().rstrip(" \t\u2013\u2014-:")
    match = _TITLE_LABEL_RE.search(value)
    if match:
        label = match.group(0).strip()
        title = value[: match.start()].rstrip(" \t\u2013\u2014-:")
        if label:
            return title, label
    return value, None


def _split_list(value: str) -> List[str]:
    parts = []
    for part in re.split(r"\s*,\s*", (value or "").strip()):
        cleaned = part.strip(" \t\n\r\0\x0B()")
        cleaned = re.sub(r"^and\s+", "", cleaned, flags=re.I).strip()
        if cleaned:
            parts.append(cleaned)
    return list(dict.fromkeys(parts))


def _clean_season(value: str) -> str:
    match = re.search(r"\d+", value or "")
    return match.group(0) if match else (value or "").strip()


# --------------------------------------------------------------------------- #
# catalogue
# --------------------------------------------------------------------------- #


def fetch_post(slug: str, *, timeout: int = 45) -> Dict[str, Any]:
    """Read one catalogue post through the WordPress REST API."""
    url = f"{API_BASE}/posts?slug={slug}&_fields=id,slug,title,content,link"
    try:
        status, body, _ = http.fetch(url, timeout=timeout)
    except Exception as exc:  # noqa: BLE001
        raise RareToonError(f"The catalogue could not be reached: {exc}") from exc
    if status >= 400:
        raise RareToonError(f"The catalogue returned HTTP {status}.")
    try:
        payload = json.loads(body)
    except json.JSONDecodeError as exc:
        raise RareToonError("The catalogue returned an unreadable answer.") from exc
    if not isinstance(payload, list) or not payload:
        raise RareToonError("That page is not in the Rare Toons catalogue.")
    return payload[0]


def _thumbnail_of(body: str) -> Optional[str]:
    match = re.search(r'<img[^>]+src="([^"]+)"', body or "", re.I)
    return match.group(1) if match else None


def _media_id_of(post: Dict[str, Any]) -> Optional[int]:
    """Id of the featured image of a post, taken from its REST links."""
    links = post.get("_links") or {}
    entries = links.get("wp:featuredmedia") or []
    for entry in entries:
        href = str(entry.get("href") or "")
        match = re.search(r"/media/(\d+)", href)
        if match:
            return int(match.group(1))
    return None


def _featured_images(
    post_ids: List[int], *, timeout: int = 45
) -> Dict[int, str]:
    """Resolve the featured images of several posts in one request."""
    if not post_ids:
        return {}
    url = (
        f"{API_BASE}/media?include={','.join(str(item) for item in post_ids)}"
        "&_fields=id,source_url"
    )
    try:
        status, body, _ = http.fetch(url, timeout=timeout)
    except Exception as exc:  # noqa: BLE001
        log.warning("the featured images could not be read: %s", exc)
        return {}
    if status >= 400:
        return {}
    try:
        payload = json.loads(body)
    except json.JSONDecodeError:
        return {}
    if not isinstance(payload, list):
        return {}
    found: Dict[int, str] = {}
    for item in payload:
        try:
            found[int(item.get("id") or 0)] = str(item.get("source_url") or "")
        except (TypeError, ValueError):
            continue
    return {key: value for key, value in found.items() if value}


def search(query: str, *, page: int = 1, per_page: int = 20, timeout: int = 45) -> Dict[str, Any]:
    """Search the Rare Toons catalogue."""
    term = (query or "").strip()
    if not term:
        return {"query": "", "page": page, "count": 0, "results": []}

    url = (
        f"{API_BASE}/posts?search={querylib_quote(term)}"
        f"&per_page={per_page}&page={page}&_fields=id,slug,title,content,link,_links"
    )
    try:
        status, body, _ = http.fetch(url, timeout=timeout)
    except Exception as exc:  # noqa: BLE001
        raise RareToonError(f"The catalogue could not be reached: {exc}") from exc
    if status >= 400:
        raise RareToonError(f"The catalogue returned HTTP {status}.")

    try:
        payload = json.loads(body)
    except json.JSONDecodeError as exc:
        raise RareToonError("The catalogue returned an unreadable answer.") from exc
    if not isinstance(payload, list):
        raise RareToonError("The catalogue returned an unexpected answer.")

    results: List[Dict[str, Any]] = []
    missing_media: List[int] = []
    for post in payload:
        content = (post.get("content") or {}).get("rendered") or ""
        episodes = len(
            re.findall(
                r"(?:ep|episode)s?\.?\s*\d{1,3}\s*(?:[\u2013\u2014\-:.)]|\s)",
                _html_text(content),
                re.I,
            )
        )
        thumbnail = _thumbnail_of(content)
        media_id = _media_id_of(post)
        if not thumbnail and media_id:
            missing_media.append(media_id)
        results.append(
            {
                "id": int(post.get("id") or 0),
                "slug": str(post.get("slug") or ""),
                "title": _html_text((post.get("title") or {}).get("rendered") or ""),
                "url": str(post.get("link") or ""),
                "episodes": episodes,
                "thumbnail": thumbnail,
                "media_id": media_id,
            }
        )

    if missing_media:
        images = _featured_images(missing_media, timeout=timeout)
        for item in results:
            if not item.get("thumbnail"):
                media_id = item.get("media_id")
                if media_id and images.get(media_id):
                    item["thumbnail"] = images[media_id]

    return {"query": term, "page": page, "count": len(results), "results": results}


def _parse_info(blocks: List[Dict[str, Any]]) -> Tuple[Dict[str, Any], Dict[int, bool]]:
    info: Dict[str, Any] = {}
    consumed: Dict[int, bool] = {}

    for index, block in enumerate(blocks):
        text = block["text"]
        if not text:
            continue
        for field, pattern in _INFO_FIELDS:
            match = re.search(pattern, text, re.I)
            if not match:
                continue
            consumed[index] = True
            value = match.group(1).strip(" \t\n\r\0\x0B:,")
            if field == "season":
                info["season"] = _clean_season(value)
            elif field == "episode_count":
                info["episode_count"] = int(value)
            elif field == "release_year":
                info["release_year"] = value
            elif field == "runtime":
                info["runtime"] = value
            elif field == "genre":
                info["genres"] = _split_list(value)
            elif field == "language":
                info["languages"] = _split_list(value)
            elif field == "quality":
                info["qualities"] = _split_list(value.strip("()"))
            elif field == "synopsis":
                info["synopsis"] = value
            else:
                info["full_name"] = value
            break

    return info, consumed


def _external_links(links: List[Dict[str, str]]) -> List[Dict[str, str]]:
    external = []
    for link in links:
        host = (urlparse(link["url"]).hostname or "").lower()
        if "rareanimes" in host or "raretoonsindia" in host:
            continue
        external.append(link)
    return external


def _add_links(
    episodes: List[Dict[str, Any]], index: int, links: List[Dict[str, str]], label: Optional[str]
) -> None:
    if not links:
        return
    name = label or "Main"
    slot = None
    for position, variant in enumerate(episodes[index]["variants"]):
        if variant["label"].lower() == name.lower():
            slot = position
            break
    if slot is None:
        episodes[index]["variants"].append({"label": name, "links": []})
        slot = len(episodes[index]["variants"]) - 1

    for link in links:
        info = raretoon_hosts.classify(link["url"])
        episodes[index]["variants"][slot]["links"].append(
            {
                "label": link.get("label") or "",
                "url": link["url"],
                "host": info["id"],
                "host_label": info["label"],
                "file_id": info["file_id"],
                "resolvable": info["resolvable"],
            }
        )


def _parse_episodes(
    blocks: List[Dict[str, Any]], consumed: Dict[int, bool]
) -> List[Dict[str, Any]]:
    episodes: List[Dict[str, Any]] = []
    current: Optional[int] = None
    pending: Optional[str] = None
    section: Optional[str] = None
    new_section = False

    for index, block in enumerate(blocks):
        if index in consumed:
            continue

        prefix = (block["prefix"] or "").strip()
        links = block["links"]
        is_heading = block["tag"].startswith("h")

        if not _INFO_LINE_RE.match(prefix) and _EPISODE_RE.match(prefix):
            match = _EPISODE_RE.match(prefix)
            number = int(match.group(1))
            title, header_label = _split_title_label(match.group(2))

            existing = None
            for position, episode in enumerate(episodes):
                if episode["number"] == number:
                    existing = position
                    break
            if existing is None:
                episodes.append({"number": number, "title": title or None, "variants": []})
                existing = len(episodes) - 1
            elif episodes[existing]["title"] is None and title:
                episodes[existing]["title"] = title

            current = existing
            pending = None
            section = None
            new_section = False

            if links:
                variant_label = header_label or title or None
                _add_links(episodes, current, _external_links(links), variant_label)
            continue

        if not links:
            if _is_label(prefix):
                pending = _normalize_label(prefix)
                continue
            if is_heading and prefix:
                section = prefix
                new_section = True
                pending = None
            continue

        external = _external_links(links)
        if not external:
            continue

        if new_section and current is not None:
            episodes.append({"number": None, "title": section, "variants": []})
            current = len(episodes) - 1
            new_section = False

        if current is None:
            episodes.append({"number": None, "title": section, "variants": []})
            current = len(episodes) - 1
            new_section = False

        label = _label_from_prefix(prefix) or pending or _label_from_anchor(external)
        if label is None:
            label = "Main"
        else:
            pending = label

        _add_links(episodes, current, external, label)

    return episodes


def parse_post(post: Dict[str, Any]) -> Dict[str, Any]:
    """Turn a catalogue post into a structured series."""
    body = (post.get("content") or {}).get("rendered") or ""
    blocks = _blocks(body)
    info, consumed = _parse_info(blocks)
    episodes = _parse_episodes(blocks, consumed)
    title = _html_text((post.get("title") or {}).get("rendered") or "")

    return {
        "id": int(post.get("id") or 0),
        "slug": str(post.get("slug") or ""),
        "title": title,
        "url": str(post.get("link") or ""),
        "type": "series" if episodes else "movie",
        "info": info,
        "episodes": episodes,
        "counts": {
            "episodes": len(episodes),
            "links": sum(
                len(variant["links"])
                for episode in episodes
                for variant in episode["variants"]
            ),
        },
    }


def load_series(slug: str, *, timeout: int = 45) -> Dict[str, Any]:
    """Read and parse one series."""
    return parse_post(fetch_post(slug, timeout=timeout))


def _series_entries(series: Dict[str, Any]) -> List[Dict[str, Any]]:
    entries: List[Dict[str, Any]] = []
    for episode in series["episodes"]:
        if episode["number"] is None:
            continue
        variants = [variant for variant in episode["variants"] if variant["links"]]
        if not variants:
            continue
        variant = max(variants, key=lambda item: len(item["links"]))
        label = variant["label"]
        title = f"Episode {episode['number']}"
        if episode.get("title"):
            title = f"Episode {episode['number']} - {episode['title']}"
        if label and label.lower() != "main":
            title = f"{title} ({label})"
        entries.append(
            {
                "id": f"{series['slug']}-e{episode['number']}-{_slugify(label)}",
                "title": title,
                "url": episode_url(series["slug"], episode["number"], label),
                "duration": None,
                "thumbnail": None,
                "uploader": "Rare Toons India",
                "variant": label,
                "episode": episode["number"],
            }
        )
    return entries


def _variant_of(episode: Dict[str, Any], wanted: Optional[str]) -> Dict[str, Any]:
    variants = episode.get("variants") or []
    if not variants:
        return {"label": "Main", "links": []}
    if wanted:
        for variant in variants:
            if variant["label"].lower() == wanted.lower():
                return variant
        wanted_slug = _slugify(wanted)
        for variant in variants:
            if _slugify(variant["label"]) == wanted_slug:
                return variant
    for variant in variants:
        if variant["label"].lower() != "main":
            return variant
    return variants[0]


def _quality_from_height(label: str) -> Optional[int]:
    match = re.search(r"(\d{3,4})\s*[pP]", label or "")
    return int(match.group(1)) if match else None


def probe_series(url: str) -> Dict[str, Any]:
    """Turn a series page into a playlist of episodes."""
    slug = slug_from_url(url)
    if not slug:
        raise RareToonError("That link does not name a Rare Toons series.")
    series = load_series(slug)
    entries = _series_entries(series)
    if not entries:
        raise RareToonError("No episodes were found in that series.")
    return {
        "kind": "playlist",
        "id": series["url"] or url,
        "title": series["title"] or "Rare Toons India",
        "uploader": "Rare Toons India",
        "thumbnail": None,
        "duration": None,
        "webpage_url": url,
        "playlist_count": len(entries),
        "entries": entries,
        "extractor": "RareToonsIndia",
    }


def probe_episode(url: str, *, resolve_argon: bool = True) -> Dict[str, Any]:
    """Turn an episode page into a video with every quality it offers."""
    found = episode_from_url(url)
    if not found:
        raise RareToonError("That link does not name an episode.")
    slug, number = found
    series = load_series(slug)

    episode = None
    for entry in series["episodes"]:
        if entry["number"] == number:
            episode = entry
            break
    if episode is None:
        raise RareToonError(f"Episode {number} was not found in {series['title']}.")

    variant = _variant_of(episode, variant_from_url(url))
    links = variant.get("links") or []
    if not links:
        raise RareToonError(f"Episode {number} has no download links.")

    qualities: List[Dict[str, Any]] = []
    formats: List[Dict[str, Any]] = []
    host_report: List[Dict[str, Any]] = []
    variant_slug = _slugify(variant["label"]) or "main"

    argon_link = next((link for link in links if link["host"] == "argon"), None)
    argon_qualities: List[Dict[str, Any]] = []
    if argon_link and resolve_argon:
        resolved = raretoon_hosts.resolve_argon(argon_link["url"])
        if resolved.state == "ready":
            argon_qualities = list(resolved.extra.get("qualities") or [])
        else:
            host_report.append(
                {"name": "Argon", "state": "unresolved", "detail": resolved.detail[:160]}
            )
    elif argon_link:
        host_report.append({"name": "Argon", "state": "skipped", "detail": "not resolved"})

    for entry in argon_qualities:
        height = _quality_from_height(entry.get("label") or "")
        quality_id = f"{variant_slug}-argon-{_slugify(entry.get('label') or 'quality')}"
        qualities.append(
            {
                "id": quality_id,
                "label": f"{entry.get('label')} (Argon)",
                "hint": variant["label"],
                "selector": f"raretoon:{variant_slug}:argon:{_slugify(entry.get('label') or 'quality')}",
                "kind": "direct",
                "height": height,
                "hdr": False,
                "size": entry.get("size"),
                "requires_merge": False,
                "hosts": ["Argon"],
            }
        )
        formats.append(
            {
                "format_id": quality_id,
                "ext": "mkv",
                "height": height,
                "fps": None,
                "vcodec": "unknown",
                "acodec": "unknown",
                "filesize": entry.get("size"),
                "tbr": None,
                "protocol": "https",
                "format_note": entry.get("label"),
                "dynamic_range": None,
                "language": variant["label"],
                "container": "mkv",
                "host": "Argon",
            }
        )

    for link in links:
        if link["host"] == "argon":
            continue
        quality_id = f"{variant_slug}-{link['host']}"
        if quality_id in {quality["id"] for quality in qualities}:
            host_report.append(
                {"name": link["host_label"], "state": "mirror", "detail": link["url"]}
            )
            continue
        qualities.append(
            {
                "id": quality_id,
                "label": f"{link['host_label']} - {variant['label']}",
                "hint": link.get("label") or link["host_label"],
                "selector": f"raretoon:{variant_slug}:{link['host']}",
                "kind": "direct",
                "height": None,
                "hdr": False,
                "size": None,
                "requires_merge": False,
                "hosts": [link["host_label"]],
            }
        )
        formats.append(
            {
                "format_id": quality_id,
                "ext": "mkv",
                "height": None,
                "fps": None,
                "vcodec": "unknown",
                "acodec": "unknown",
                "filesize": None,
                "tbr": None,
                "protocol": "https",
                "format_note": link["host_label"],
                "dynamic_range": None,
                "language": variant["label"],
                "container": "mkv",
                "host": link["host_label"],
            }
        )
        host_report.append({"name": link["host_label"], "state": "ready", "detail": link["url"]})

    if not qualities:
        raise RareToonError(f"Episode {number} has no downloadable hosts.")

    qualities.sort(key=lambda item: item.get("height") or 0, reverse=True)
    best = qualities[0]
    qualities.insert(
        0,
        {
            "id": "best",
            "label": f"Best available - {best['label']}",
            "hint": ", ".join(best.get("hosts") or []),
            "selector": best["selector"],
            "kind": "direct",
            "height": best.get("height"),
            "hdr": False,
            "size": best.get("size"),
            "requires_merge": False,
            "hosts": best.get("hosts") or [],
        },
    )

    title = series["title"] or "Rare Toons India"
    if episode.get("number") is not None:
        title = f"{title} - Episode {episode['number']}"
    if episode.get("title"):
        title = f"{title}: {episode['title']}"

    return {
        "kind": "video",
        "id": url,
        "title": title,
        "uploader": "Rare Toons India",
        "thumbnail": None,
        "duration": None,
        "is_live": False,
        "webpage_url": url,
        "extractor": "RareToonsIndia",
        "ext": "mkv",
        "filesize": best.get("size"),
        "formats": formats,
        "qualities": qualities,
        "playlist_count": 0,
        "hosts": host_report,
        "episode": episode["number"],
        "variant": variant["label"],
    }


def probe(url: str) -> Dict[str, Any]:
    """Probe any rareanimes.foo URL."""
    if episode_from_url(url):
        return probe_episode(url)
    return probe_series(url)


# --------------------------------------------------------------------------- #
# downloading
# --------------------------------------------------------------------------- #


def _candidate(
    link: Dict[str, Any], resolved: raretoon_hosts.HostResult
) -> Dict[str, Any]:
    return {
        "host": link.get("host_label") or link.get("host") or "host",
        "url": resolved.url,
        "state": resolved.state,
        "detail": resolved.detail,
        "kind": resolved.kind,
        "referer": link.get("url"),
        "expected_size": resolved.size,
        "file_name": resolved.file_name,
    }


def resolve_sources(url: str, quality_id: str) -> List[Dict[str, Any]]:
    """Resolve the links of one quality into downloadable URLs.

    The requested host is tried first, the other hosts of the same variant
    follow as a fallback so a dead mirror does not stop the download.
    """
    found = episode_from_url(url)
    if not found:
        raise RareToonError("That link does not name an episode.")
    slug, number = found
    series = load_series(slug)

    episode = None
    for entry in series["episodes"]:
        if entry["number"] == number:
            episode = entry
            break
    if episode is None:
        raise RareToonError(f"Episode {number} was not found in {series['title']}.")

    parts = (quality_id or "").split(":")
    variant_slug = parts[0] if parts and parts[0] else _slugify(
        variant_from_url(url) or ""
    )
    wanted_host = parts[1] if len(parts) > 1 else ""
    wanted_quality = parts[2] if len(parts) > 2 else ""

    variant = _variant_of(episode, variant_from_url(url))
    if variant_slug and _slugify(variant["label"]) != variant_slug:
        for candidate_variant in episode.get("variants") or []:
            if _slugify(candidate_variant["label"]) == variant_slug:
                variant = candidate_variant
                break

    links = variant.get("links") or []
    ordered: List[Dict[str, Any]] = []
    for link in links:
        if link["host"] == wanted_host:
            ordered.append(link)
    for link in links:
        if link["host"] != wanted_host:
            ordered.append(link)

    candidates: List[Dict[str, Any]] = []
    for link in ordered:
        if link["host"] == "argon":
            resolved = raretoon_hosts.resolve_argon(link["url"])
            if resolved.state != "ready":
                candidates.append(
                    {
                        "host": "Argon",
                        "url": None,
                        "state": "unresolved",
                        "detail": resolved.detail,
                        "kind": "http",
                        "referer": link["url"],
                    }
                )
                continue
            qualities = resolved.extra.get("qualities") or []
            picked = None
            for entry in qualities:
                if _slugify(entry.get("label") or "") == wanted_quality:
                    picked = entry
                    break
            if picked is None and qualities:
                picked = qualities[0]
            if picked is None:
                continue
            candidates.append(
                {
                    "host": "Argon",
                    "url": picked["link"],
                    "state": "ready",
                    "detail": f"resolved through the Argon API ({picked.get('label')})",
                    "kind": "http",
                    "referer": link["url"],
                    "expected_size": picked.get("size"),
                    "file_name": picked.get("label"),
                    # Argon links can be tied to the address that asked for them,
                    # so the download goes out through the same exit.
                    "proxy": resolved.extra.get("proxy"),
                }
            )
            continue

        resolved = raretoon_hosts.resolve(link["url"])
        candidates.append(_candidate(link, resolved))

    if not candidates:
        raise RareToonError(f"Episode {number} has no downloadable hosts.")
    return candidates
