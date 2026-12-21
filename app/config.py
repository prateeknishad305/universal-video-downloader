"""Application configuration, driven by environment variables."""

from __future__ import annotations

import importlib.util
import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
STATIC_DIR = BASE_DIR / "static"

DATA_DIR = Path(os.environ.get("DATA_DIR", BASE_DIR / "data")).resolve()
DOWNLOAD_DIR = Path(os.environ.get("DOWNLOAD_DIR", DATA_DIR / "downloads")).resolve()
DATA_DIR.mkdir(parents=True, exist_ok=True)
DOWNLOAD_DIR.mkdir(parents=True, exist_ok=True)

# How many downloads may run at the same time.
MAX_CONCURRENT_JOBS = int(os.environ.get("MAX_CONCURRENT_JOBS", "3"))

# Network timeout (seconds) used for every HTTP request yt-dlp makes.
REQUEST_TIMEOUT = int(os.environ.get("REQUEST_TIMEOUT", "45"))

# Optional bearer-style token. When set, every /api route requires it.
API_TOKEN = (os.environ.get("API_TOKEN") or "").strip() or None

# Optional authentication aids for sites that require a logged-in session.
COOKIES_FROM_BROWSER = (os.environ.get("COOKIES_FROM_BROWSER") or "").strip() or None
COOKIES_FILE = (os.environ.get("COOKIES_FILE") or "").strip() or None

# Optional outbound proxy, e.g. http://127.0.0.1:8080
PROXY = (os.environ.get("PROXY") or "").strip() or None

# The live exit lists that are used for the pages that block datacenter IPs.
# Several addresses can be given, separated by commas.
PROXY_FETCH_URL = (
    os.environ.get("UVD_PROXY_FETCH_URL")
    or (
        "https://etherealproxyfetch-cka2.onrender.com/live.txt,"
        "https://etherealproxyfetch.onrender.com/live.txt"
    )
).strip()
# Bearer token for a protected exit list.
PROXY_FETCH_TOKEN = (os.environ.get("UVD_PROXY_FETCH_TOKEN") or "").strip() or None
PROXY_TRIES = int(os.environ.get("UVD_PROXY_TRIES") or "8")

# Whether to embed subtitles when the source provides them.
EMBED_SUBTITLES = (os.environ.get("EMBED_SUBTITLES") or "0").strip() in {"1", "true", "yes"}

# The language of the subtitles that are embedded.  "en" matches the English
# subtitles and the automatically generated ones.
SUBTITLE_LANG = (os.environ.get("UVD_SUBTITLE_LANG") or "en").strip() or "en"

# The player clients the YouTube extractor may use, in the order yt-dlp
# should try them.  Empty leaves the choice to yt-dlp itself.  "tv" and
# "ios" reach the 1080p tiers the web player keeps for signed-in viewers,
# "web_safari" still delivers the H.264 files.
YOUTUBE_CLIENTS = (os.environ.get("UVD_YOUTUBE_CLIENTS") or "").strip()

# The SponsorBlock categories that are cut out of a YouTube download.  The
# cut only runs when a request asks for it; an empty value (or "off") turns
# the feature off for good.
YOUTUBE_SPONSORBLOCK = (os.environ.get("UVD_YOUTUBE_SPONSORBLOCK") or "sponsor").strip()

# --- optional MongoDB job history ---------------------------------------- #
MONGO_URI = (os.environ.get("MONGO_URI") or "").strip() or None
MONGO_DB = (os.environ.get("MONGO_DB") or "universal_downloader").strip()
MONGO_COLLECTION = (os.environ.get("MONGO_COLLECTION") or "jobs").strip()

# --- optional Telegram bot ----------------------------------------------- #
TELEGRAM_BOT_TOKEN = (os.environ.get("TELEGRAM_BOT_TOKEN") or "").strip() or None
TELEGRAM_ALLOWED_CHATS = {
    item.strip()
    for item in (os.environ.get("TELEGRAM_ALLOWED_CHATS") or "").split(",")
    if item.strip()
}
# Base URL of a self-hosted Bot API server (for example http://127.0.0.1:8081).
# A local server accepts files of 2 GB, the hosted one only 50 MB.
TELEGRAM_API_BASE = (os.environ.get("TELEGRAM_API_BASE") or "").strip().rstrip("/")
TELEGRAM_MAX_UPLOAD_MB = int(
    os.environ.get("TELEGRAM_MAX_UPLOAD_MB") or ("2000" if TELEGRAM_API_BASE else "50")
)

# Credentials of a Telegram application.  Together with the bot token they let
# the bot speak MTProto directly, which lifts the upload limit of the hosted
# Bot API from 50 MB to 2 GB.
TELEGRAM_API_ID = int((os.environ.get("TELEGRAM_API_ID") or "0").strip() or 0)
TELEGRAM_API_HASH = (os.environ.get("TELEGRAM_API_HASH") or "").strip() or None

# Public base URL of this instance (used in Telegram messages).
PUBLIC_URL = (os.environ.get("PUBLIC_URL") or "").strip().rstrip("/")

# Browser impersonation (curl_cffi) clears most Cloudflare challenges.
IMPERSONATION_AVAILABLE = importlib.util.find_spec("curl_cffi") is not None

# Browser automation (Playwright) is used for links that are gated behind a
# JavaScript challenge.  The browser profile is kept between runs so that a
# clearance cookie survives a restart.
BROWSER_ENABLED = (os.environ.get("UVD_BROWSER_ENABLED") or "1").strip().lower() not in {
    "0",
    "false",
    "no",
}
BROWSER_EXECUTABLE = (os.environ.get("UVD_BROWSER_EXECUTABLE") or "").strip() or None
BROWSER_HEADLESS = (os.environ.get("UVD_BROWSER_HEADLESS") or "1").strip().lower() not in {
    "0",
    "false",
    "no",
}
BROWSER_TIMEOUT_MS = int(os.environ.get("UVD_BROWSER_TIMEOUT_MS", "45000"))
BROWSER_PROFILE_DIR = Path(
    os.environ.get("UVD_BROWSER_PROFILE") or (DATA_DIR / "browser-profile")
).resolve()

# Remote Chromium (Playwright REST API).  A deployment without a local
# Chromium can borrow one from a remote service that speaks the same API.
REMOTE_BROWSER_URL = (os.environ.get("UVD_REMOTE_BROWSER_URL") or "").strip().rstrip("/")
REMOTE_BROWSER_TOKEN = (os.environ.get("UVD_REMOTE_BROWSER_TOKEN") or "").strip() or None
REMOTE_BROWSER_TIMEOUT_MS = int(os.environ.get("UVD_REMOTE_BROWSER_TIMEOUT_MS", "60000"))

# Rare Toons India (rareanimes.foo) catalogue.  The site publishes its posts
# through the WordPress REST API, so only the base URL is configurable.
RARETOON_API_BASE = (
    os.environ.get("UVD_RARETOON_API_BASE") or "https://www.rareanimes.foo/wp-json/wp/v2"
).strip().rstrip("/")

# A downloaded file smaller than this is treated as a placeholder instead of
# the requested media.  ffprobe checks the content on top of that.
MIN_MEDIA_BYTES = int(os.environ.get("UVD_MIN_MEDIA_BYTES", str(16 * 1024)))

# Largest file the downloader accepts, in MB.  0 means no limit.
MAX_FILE_MB = int(os.environ.get("UVD_MAX_FILE_MB", "0"))

# How many finished jobs are kept in memory before the oldest ones are dropped.
MAX_HISTORY_JOBS = int(os.environ.get("UVD_MAX_HISTORY_JOBS", "200"))

# Free space (MB) that has to stay available for a new download to start.
MIN_FREE_DISK_MB = int(os.environ.get("UVD_MIN_FREE_DISK_MB", "0"))

# How many threads ffmpeg may use.  A small container runs out of memory when
# ffmpeg decodes with every core it can see.
def _flag(name: str, default: str = "1") -> bool:
    return (os.environ.get(name) or default).strip().lower() not in {"0", "false", "no"}


# Deliver videos as MP4 and put a cover picture inside the file.
OUTPUT_MP4 = _flag("UVD_OUTPUT_MP4")
EMBED_COVER = _flag("UVD_EMBED_COVER")
# A file whose codecs cannot be remuxed is re-encoded only up to this length;
# a long one is kept as it is, because a re-encode would outlast a small host.
MP4_REENCODE_MAX_MINUTES = int(os.environ.get("UVD_MP4_REENCODE_MAX_MINUTES") or "60")

FFMPEG_THREADS = max(1, int(os.environ.get("UVD_FFMPEG_THREADS", "2")))

# The host the service runs on, used for the public links in the answers.
RENDER = bool(os.environ.get("RENDER"))

DEFAULT_HOST = os.environ.get("HOST", "127.0.0.1")
DEFAULT_PORT = int(os.environ.get("PORT", "8000"))
