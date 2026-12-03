"""Native support for YouTube.

YouTube is the one site that needs more than "hand the URL to yt-dlp":

* the link arrives in many shapes - ``watch?v=``, ``youtu.be/``, ``/shorts/``,
  ``/live/``, ``/embed/``, a playlist, a channel, an ``@handle``, the music
  domain, the no-cookie domain - and every one of them has to be recognised
  before anything else happens;
* a video that is only reachable with a signed-in session is the most common
  failure of a self-hosted downloader, so the failure has to say what to do
  about it instead of passing a raw extractor error to the user;
* the quality menu is richer than the generic one, because YouTube delivers
  every height in several codec families (H.264, VP9, AV1), with frame rates
  and HDR on top of that;
* a playlist or a channel has to expand into the list of its videos with
  their durations and thumbnails.

The module keeps the yt-dlp engine for the actual work and adds the
recognition, the menu, the failover between the codec families and the
explanations around them.
"""

from __future__ import annotations

import json
import re
import urllib.parse
from typing import Any, Dict, List, Optional

from . import http

SITE = "youtube.com"
SHORT_SITE = "youtu.be"
NOCOOKIE_SITE = "youtube-nocookie.com"

OEMBED_URL = "https://www.youtube.com/oembed"

# A YouTube video id is eleven characters of the URL-safe alphabet.
_VIDEO_ID_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")
# /shorts/<id>, /live/<id>, /embed/<id>, /v/<id>, /e/<id>
_PATH_VIDEO_RE = re.compile(r"^/(?:shorts|live|embed|v|e)/([A-Za-z0-9_-]{11})")
# /channel/<id>, /c/<name>, /user/<name>, /@<handle>
_CHANNEL_PATH_RE = re.compile(
    r"^/(?:channel/(?:UC[\w-]{22}|[\w-]+)|c/[\w.-]+|user/[\w.-]+|@[\w.-]+)"
)

# The codec families YouTube delivers a height in.  The order is the order in
# which they are tried: H.264 plays everywhere, VP9 and AV1 are smaller and
# reach further up, but not every device understands them.
_FAMILIES = (
    ("H.264", ("avc1", "avc3")),
    ("VP9", ("vp09", "vp9")),
    ("AV1", ("av01",)),
    ("H.265", ("hev1", "hvc1")),
)


class YouTubeError(Exception):
    """Raised when a YouTube link cannot be turned into a download."""


# --------------------------------------------------------------------------- #
# recognising the links
# --------------------------------------------------------------------------- #


def _host(url: str) -> str:
    try:
        return (urllib.parse.urlparse(url or "").hostname or "").lower()
    except ValueError:
        return ""


def _path(url: str) -> str:
    try:
        return urllib.parse.urlparse(url or "").path or ""
    except ValueError:
        return ""


def _query(url: str) -> Dict[str, List[str]]:
    try:
        return urllib.parse.parse_qs(urllib.parse.urlparse(url or "").query)
    except ValueError:
        return {}


def matches(url: str) -> bool:
    """True when *url* points at YouTube."""
    host = _host(url)
    if not host:
        return False
    if host == SHORT_SITE or host.endswith("." + SHORT_SITE):
        return True
    return (
        host == SITE
        or host.endswith("." + SITE)
        or host == NOCOOKIE_SITE
        or host.endswith("." + NOCOOKIE_SITE)
    )


def video_id(url: str) -> Optional[str]:
    """The eleven character id of the video *url* points at, if any."""
    host = _host(url)
    path = _path(url)

    if host == SHORT_SITE or host.endswith("." + SHORT_SITE):
        candidate = path.lstrip("/").split("/")[0]
        return candidate if _VIDEO_ID_RE.match(candidate) else None

    if not (
        host == SITE
        or host.endswith("." + SITE)
        or host == NOCOOKIE_SITE
        or host.endswith("." + NOCOOKIE_SITE)
    ):
        return None

    if path.rstrip("/") == "/watch":
        candidate = (_query(url).get("v") or [""])[0]
        return candidate if _VIDEO_ID_RE.match(candidate) else None

    match = _PATH_VIDEO_RE.match(path)
    if match:
        return match.group(1)
    return None


def playlist_id(url: str) -> Optional[str]:
    """The playlist id of *url*, if it carries one."""
    candidate = (_query(url).get("list") or [""])[0]
    return candidate or None


def channel_id(url: str) -> Optional[str]:
    """The channel of *url*, if it points at one."""
    path = _path(url)
    match = _CHANNEL_PATH_RE.match(path)
    if not match:
        return None
    return match.group(0).rstrip("/")


def kind_of(url: str) -> str:
    """What *url* is: ``video``, ``playlist``, ``channel`` or ``unknown``."""
    if video_id(url):
        return "video"
    if playlist_id(url):
        return "playlist"
    if channel_id(url):
        return "channel"
    return "unknown"


def channel_videos_url(url: str) -> str:
    """The uploads tab of a channel.

    A channel link on its own answers with the tabs of the channel (Videos,
    Live, Shorts) instead of the videos themselves, so the uploads tab is
    asked for.
    """
    path = _path(url).rstrip("/")
    if path.endswith("/videos"):
        return url
    base = url.split("?")[0].split("#")[0].rstrip("/")
    return f"{base}/videos"


def watch_url(video: str) -> str:
    """The canonical watch link of a video id."""
    return f"https://www.youtube.com/watch?v={video}"


def thumbnail_for(video: str, quality: str = "hqdefault") -> str:
    """The thumbnail of a video id."""
    return f"https://i.ytimg.com/vi/{video}/{quality}.jpg"


# --------------------------------------------------------------------------- #
# the metadata that does not need a session
# --------------------------------------------------------------------------- #


def oembed(url: str, timeout: int = 15) -> Optional[Dict[str, Any]]:
    """Read title, channel and thumbnail from the oEmbed endpoint.

    The endpoint answers without a session, so it still works on a server
    whose address YouTube blocks for the media extraction.  It is used to
    name the video in an error message and to fill in a playlist header.
    """
    query = urllib.parse.urlencode({"url": url, "format": "json"})
    status, body, _ = http.fetch(
        f"{OEMBED_URL}?{query}",
        timeout=timeout,
        impersonate="chrome",
        headers={"Accept": "application/json"},
    )
    if status >= 400:
        return None
    try:
        payload = json.loads(body)
    except (TypeError, ValueError):
        return None
    return payload if isinstance(payload, dict) else None


# --------------------------------------------------------------------------- #
# the errors
# --------------------------------------------------------------------------- #


def friendly_error(message: str) -> str:
    """Turn a raw extractor error into something the user can act on."""
    lowered = (message or "").lower()

    if "sign in to confirm" in lowered or "confirm you're not a bot" in lowered:
        return (
            "YouTube asked this server to prove that it is not a bot. That check "
            "usually fails on a datacenter address. Export the cookies of a "
            "signed-in browser into a cookies.txt, point COOKIES_FILE at it (or "
            "set COOKIES_FROM_BROWSER=chrome) and try again."
        )
    if "members-only" in lowered or "join this channel" in lowered:
        return (
            "That video is for the members of its channel. The cookies of a "
            "channel member are needed to watch it."
        )
    if "private video" in lowered:
        return "That video is private, so only the channel that owns it can watch it."
    if "age-restricted" in lowered or "age restricted" in lowered:
        return (
            "That video is age restricted. The cookies of a signed-in browser "
            "are needed to watch it."
        )
    if "video unavailable" in lowered:
        return (
            "YouTube says that video is not available. It may have been removed, "
            "or it may be blocked in this region."
        )
    if "unsupported url" in lowered:
        return "That link is not a YouTube video, playlist or channel."
    if "unable to download webpage" in lowered or "failed to parse" in lowered:
        return (
            "YouTube did not answer the request. The site may be blocking this "
            "address; the cookies of a signed-in browser help here too."
        )
    if "requested format is not available" in lowered:
        return (
            "YouTube does not offer that quality for this video. Pick another "
            "one - the 1080p and the 2160p tiers need a signed-in session."
        )
    return message or "YouTube did not return any information for that link."


def _extraction_error(url: str, exc: Exception) -> YouTubeError:
    """The error of a failed extraction, with the video named when possible."""
    hint = friendly_error(str(exc))
    meta = oembed(url)
    title = (meta or {}).get("title")
    if title:
        return YouTubeError(f"{hint} (link: {title})")
    return YouTubeError(hint)


# --------------------------------------------------------------------------- #
# the quality menu
# --------------------------------------------------------------------------- #


def _family_of(fmt: Dict[str, Any]) -> str:
    """The codec family a format belongs to."""
    vcodec = (fmt.get("vcodec") or "").lower()
    for label, prefixes in _FAMILIES:
        for prefix in prefixes:
            if vcodec.startswith(prefix):
                return label
    return vcodec or "unknown"


def _size_of(fmt: Dict[str, Any]) -> int:
    return int(fmt.get("filesize") or fmt.get("filesize_approx") or 0)


def build_quality_ladder(formats: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Build the YouTube quality menu from the raw format list.

    Every height YouTube offers becomes one entry that names the codec
    families it is available in, and the download falls back from one family
    to the next when one of them is missing or breaks.
    """
    from .. import ytdlp_client

    video_formats = [f for f in formats if (f.get("vcodec") or "none") != "none"]
    audio_formats = [f for f in formats if (f.get("acodec") or "none") != "none"]
    combined = [
        f
        for f in formats
        if (f.get("vcodec") or "none") != "none" and (f.get("acodec") or "none") != "none"
    ]

    best_combined = max(
        combined,
        key=lambda f: (f.get("height") or 0, f.get("tbr") or 0),
        default=None,
    )
    best_video = max(
        video_formats,
        key=lambda f: (f.get("height") or 0, f.get("tbr") or 0),
        default=None,
    )
    # The best entry names the highest picture the video offers, even when
    # that picture only arrives as a separate stream.
    reference = max(
        video_formats + combined,
        key=lambda f: (f.get("height") or 0, f.get("tbr") or 0),
        default=None,
    ) or {}
    best_height = reference.get("height")
    best_hdr = (reference.get("dynamic_range") or "SDR") != "SDR"

    audio_size = ytdlp_client._best_audio_size(formats)
    best_size = None
    if best_combined and best_combined.get("height") == best_height:
        best_size = _size_of(best_combined)
    if not best_size:
        best_size = (
            (ytdlp_client._best_video_size(formats, best_height) + audio_size) or None
        )

    ladder: List[Dict[str, Any]] = [
        {
            "id": "best",
            "label": "Best quality (original file, no re-encode)",
            "hint": (
                "Picks the highest quality YouTube offers, merging the video and "
                "the audio stream with ffmpeg when they arrive separately."
            ),
            "selector": "youtube:best",
            "kind": "combined",
            "height": best_height,
            "hdr": best_hdr,
            "size": best_size,
            "requires_merge": best_combined is None
            or best_combined.get("height") != best_height,
        }
    ]

    tiers: Dict[int, Dict[str, Any]] = {}
    for fmt in video_formats:
        height = fmt.get("height")
        if not height:
            continue
        tier = tiers.setdefault(
            int(height), {"families": [], "fps": 0, "hdr": False, "size": 0}
        )
        family = _family_of(fmt)
        if family not in tier["families"]:
            tier["families"].append(family)
        fps = fmt.get("fps") or 0
        if fps > tier["fps"]:
            tier["fps"] = fps
        if (fmt.get("dynamic_range") or "SDR") != "SDR":
            tier["hdr"] = True
        tier["size"] = max(tier["size"], _size_of(fmt))

    for height in sorted(tiers, reverse=True):
        tier = tiers[height]
        families = tier["families"]
        fps = tier["fps"]
        estimate = (tier["size"] + audio_size) or None

        label = f"{height}p"
        if fps >= 50:
            label += str(int(fps))
        if tier["hdr"]:
            label += " HDR"

        details = [" / ".join(families)]
        if fps:
            details.append(f"{int(fps)} fps")
        details.append("best video + best audio, merged with ffmpeg")

        ladder.append(
            {
                "id": f"v{height}",
                "label": label,
                "hint": " · ".join(details),
                "selector": f"youtube:v{height}",
                "kind": "merged",
                "height": height,
                "hdr": tier["hdr"],
                "size": estimate,
                "requires_merge": True,
                "families": families,
            }
        )

    ladder.append(
        {
            "id": "audio_mp3",
            "label": "Audio only - MP3 (192 kbps)",
            "hint": "Extracts the audio track and converts it to MP3.",
            "selector": "youtube:audio_mp3",
            "kind": "audio",
            "height": None,
            "hdr": False,
            "size": audio_size or None,
            "requires_merge": False,
        }
    )
    ladder.append(
        {
            "id": "audio_original",
            "label": "Audio only - original format (m4a/opus)",
            "hint": "Keeps the source codec (m4a, opus, wav...).",
            "selector": "youtube:audio_original",
            "kind": "audio",
            "height": None,
            "hdr": False,
            "size": audio_size or None,
            "requires_merge": False,
        }
    )
    return ladder


def selector_chain(quality_id: str) -> List[str]:
    """The format selectors that are tried for *quality_id*, in order.

    The codec families come first - H.264 plays everywhere, VP9 and AV1 are
    smaller - and the plain quality selectors close the list, so a video
    that only offers a progressive file is still downloaded.
    """
    if quality_id in {"audio_mp3", "audio_original"}:
        return ["bestaudio/best"]
    if quality_id == "best":
        return ["bestvideo+bestaudio/best"]

    match = re.match(r"^v(\d+)$", quality_id or "")
    if not match:
        return ["bestvideo+bestaudio/best"]

    height = int(match.group(1))
    return [
        f"bestvideo[height<={height}][vcodec^=avc1]+bestaudio",
        f"bestvideo[height<={height}][vcodec^=vp09]+bestaudio",
        f"bestvideo[height<={height}][vcodec^=av01]+bestaudio",
        f"best[height<={height}]",
        f"bestvideo[height<={height}]+bestaudio",
    ]


def _host_label(selector: str) -> str:
    """A readable name for the codec family a selector asks for."""
    if "avc1" in selector:
        return "H.264 (MP4)"
    if "vp09" in selector:
        return "VP9"
    if "av01" in selector:
        return "AV1"
    if "bestaudio" in selector and "bestvideo" not in selector:
        return "audio only"
    return "best available"


# --------------------------------------------------------------------------- #
# the yt-dlp options that belong to YouTube
# --------------------------------------------------------------------------- #


def extractor_args() -> Dict[str, Any]:
    """The yt-dlp options that steer the YouTube extractor.

    ``UVD_YOUTUBE_CLIENTS`` names the player clients that may be used, in
    the order yt-dlp should try them.  The default is empty, which leaves the
    choice to yt-dlp itself.  ``tv`` and ``ios`` reach the 1080p tiers that
    the web player keeps for signed-in viewers, and ``web_safari`` still
    delivers the H.264 files.
    """
    from .. import config

    clients = [
        item.strip()
        for item in (config.YOUTUBE_CLIENTS or "").split(",")
        if item.strip()
    ]
    if not clients:
        return {}
    return {"extractor_args": {"youtube": {"player_client": clients}}}


def sponsorblock_categories() -> List[str]:
    """The SponsorBlock categories that are cut out of a download."""
    from .. import config

    raw = (config.YOUTUBE_SPONSORBLOCK or "").strip()
    if not raw or raw.lower() in {"off", "none", "0", "false"}:
        return []
    return [item.strip() for item in raw.split(",") if item.strip()]


# --------------------------------------------------------------------------- #
# the extraction
# --------------------------------------------------------------------------- #


def _extract(url: str, *, flat: bool = False) -> Dict[str, Any]:
    """Ask yt-dlp about *url*."""
    from .. import ytdlp_client

    yt_dlp = ytdlp_client._yt_dlp()
    opts = ytdlp_client.base_opts()
    opts.update(
        {
            "skip_download": True,
            "extract_flat": "in_playlist" if flat else False,
            "logger": ytdlp_client.CollectingLogger(),
            "noplaylist": False,
        }
    )
    opts.update(extractor_args())

    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(url, download=False)
    except Exception as exc:  # noqa: BLE001 - every failure is explained below
        raise _extraction_error(url, exc) from exc

    if not info:
        raise YouTubeError("YouTube did not return any information for that link.")
    return info


def _thumbnail(info: Dict[str, Any]) -> Optional[str]:
    from .. import ytdlp_client

    return ytdlp_client._pick_thumbnail(info)


def _entries(info: Dict[str, Any]) -> List[Dict[str, Any]]:
    """The videos of a playlist or a channel."""
    entries: List[Dict[str, Any]] = []
    for entry in info.get("entries") or []:
        if not entry:
            continue
        url = (
            entry.get("webpage_url")
            or entry.get("original_url")
            or entry.get("url")
            or ""
        )
        video = entry.get("id") if _VIDEO_ID_RE.match(str(entry.get("id") or "")) else None
        video = video or video_id(url)
        if not video:
            continue
        entries.append(
            {
                "id": video,
                "title": entry.get("title") or video,
                "url": watch_url(video),
                "duration": entry.get("duration"),
                "thumbnail": _thumbnail(entry) or thumbnail_for(video),
                "uploader": entry.get("uploader") or entry.get("channel"),
                "playlist_title": entry.get("playlist_title"),
            }
        )
    return entries


def _chapters(info: Dict[str, Any]) -> List[Dict[str, Any]]:
    chapters = []
    for chapter in info.get("chapters") or []:
        if not isinstance(chapter, dict):
            continue
        chapters.append(
            {
                "title": chapter.get("title") or "",
                "start_time": chapter.get("start_time"),
                "end_time": chapter.get("end_time"),
            }
        )
    return chapters


def probe_video(url: str) -> Dict[str, Any]:
    """Describe one YouTube video."""
    from .. import ytdlp_client

    info = _extract(url)
    raw_formats = info.get("formats") or []
    video = info.get("id") or video_id(url)

    return {
        "kind": "video",
        "id": video,
        "title": info.get("title") or "Untitled",
        "uploader": info.get("uploader") or info.get("channel"),
        "thumbnail": _thumbnail(info) or (thumbnail_for(video) if video else None),
        "duration": info.get("duration"),
        "is_live": bool(info.get("is_live")),
        "webpage_url": info.get("webpage_url") or url,
        "extractor": "YouTube",
        "ext": info.get("ext"),
        "filesize": info.get("filesize") or info.get("filesize_approx"),
        "formats": [ytdlp_client._format_to_dict(f) for f in raw_formats],
        "qualities": build_quality_ladder(raw_formats),
        "playlist_count": 0,
        "youtube": {
            "video_id": video,
            "channel_id": info.get("channel_id"),
            "channel_url": info.get("channel_url"),
            "upload_date": info.get("upload_date"),
            "view_count": info.get("view_count"),
            "like_count": info.get("like_count"),
            "comment_count": info.get("comment_count"),
            "categories": info.get("categories") or [],
            "chapters": _chapters(info),
            "availability": info.get("availability"),
            "live_status": info.get("live_status"),
            "was_live": bool(info.get("was_live")),
            "duration_string": info.get("duration_string"),
        },
    }


def probe_playlist(url: str, kind: str = "playlist") -> Dict[str, Any]:
    """Describe a YouTube playlist or a channel."""
    if kind == "channel":
        info = _extract(channel_videos_url(url), flat=True)
    else:
        info = _extract(url, flat=True)
    entries = _entries(info)
    if not entries:
        if kind == "channel":
            raise YouTubeError(
                "That channel has no videos, or they are all private."
            )
        raise YouTubeError(
            "That YouTube playlist is empty - it may be private, or every video "
            "in it has been removed."
        )

    meta = oembed(url) or {}
    return {
        "kind": "playlist",
        "id": info.get("id") or playlist_id(url),
        "title": info.get("title") or meta.get("title") or "YouTube playlist",
        "uploader": info.get("uploader") or info.get("channel") or meta.get("author_name"),
        "thumbnail": _thumbnail(info) or meta.get("thumbnail_url"),
        "webpage_url": info.get("webpage_url") or url,
        "playlist_count": len(entries),
        "entries": entries,
        "extractor": "YouTube",
        "youtube": {
            "playlist_id": info.get("id") or playlist_id(url),
            "channel_id": info.get("channel_id") or info.get("uploader_id"),
            "channel_url": info.get("channel_url"),
            "description": info.get("description"),
        },
    }


def probe(url: str) -> Dict[str, Any]:
    """Describe any YouTube link."""
    kind = kind_of(url)
    if kind in {"playlist", "channel"}:
        return probe_playlist(url, kind=kind)
    if kind == "video":
        return probe_video(url)
    raise YouTubeError(
        "That link does not point at a YouTube video, playlist or channel."
    )


# --------------------------------------------------------------------------- #
# the download
# --------------------------------------------------------------------------- #


def resolve_sources(url: str, quality_id: str) -> List[Dict[str, Any]]:
    """The formats that are tried for *quality_id*, in order.

    YouTube hands out signed links that expire, so every candidate is the
    same page with a different format selector - the engine extracts it
    again for each attempt.
    """
    sources: List[Dict[str, Any]] = []
    for selector in selector_chain(quality_id):
        sources.append(
            {
                "host": _host_label(selector),
                "url": url,
                "selector": selector,
                "impersonate": None,
                "extra_opts": extractor_args(),
                "state": "ready",
                "detail": selector,
            }
        )
    return sources