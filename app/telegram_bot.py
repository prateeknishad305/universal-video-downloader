"""Telegram bot front end.

The bot is a thin skin over the same engine the web UI uses: it analyses a
link, offers the available qualities as an inline keyboard, downloads the
chosen one and uploads the finished file back into the chat.

Enable it by setting ``TELEGRAM_BOT_TOKEN`` (and optionally
``TELEGRAM_ALLOWED_CHATS`` to restrict who may use it).  When the token is
absent the bot never starts and the web app behaves exactly as before.
"""

from __future__ import annotations

import asyncio
import logging
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from . import config
from . import fileparts
from . import media_convert
from . import telegram_mtproto
from .jobs import JobManager

log = logging.getLogger(__name__)

try:  # pragma: no cover - depends on the environment
    from telegram import (
        InlineKeyboardButton,
        InlineKeyboardMarkup,
        InputFile,
        InputMediaDocument,
        Update,
    )
    from telegram.error import NetworkError, TimedOut
    from telegram.ext import (
        Application,
        CallbackQueryHandler,
        CommandHandler,
        ContextTypes,
        MessageHandler,
        filters,
    )

    TELEGRAM_AVAILABLE = True
except Exception:  # pragma: no cover
    TELEGRAM_AVAILABLE = False

    Application = Any  # type: ignore[assignment,misc]
    CallbackQueryHandler = CommandHandler = Any  # type: ignore[assignment,misc]
    InputFile = InputMediaDocument = Any  # type: ignore[assignment,misc]
    MessageHandler = Any  # type: ignore[assignment,misc]
    filters = None  # type: ignore[assignment]
    NetworkError = TimedOut = Any  # type: ignore[assignment,misc]


TELEGRAM_UPLOAD_LIMIT_MB = 50  # Bot API limit for sendDocument / sendVideo
MT_PROTO_LIMIT_MB = 2000  # MTProto (a bot logged in on the client protocol) limit
_URL_RE = re.compile(r"https?://[^\s<>\"']+")
_VIDEO_SUFFIXES = {".mp4", ".webm", ".mov", ".m4v"}
_PROGRESS_INTERVAL = 1.0
_PART_SIZE_MB = 45
_UPLOAD_ATTEMPTS = 3
_CATALOGUE_CARDS = 8


# --------------------------------------------------------------------------- #
# pure helpers (unit tested)
# --------------------------------------------------------------------------- #


def format_size(value: Optional[float]) -> str:
    """Human readable byte size."""
    if not value or value <= 0:
        return "unknown size"
    units = ("B", "KB", "MB", "GB", "TB")
    number = float(value)
    index = 0
    while number >= 1024 and index < len(units) - 1:
        number /= 1024
        index += 1
    return f"{number:.1f} {units[index]}"


def extract_url(text: str) -> Optional[str]:
    """Pull the first http(s) URL out of a message."""
    match = _URL_RE.search(text or "")
    if not match:
        return None
    return match.group(0).rstrip(".,);")


def describe_analysis(analysis: Dict[str, Any]) -> str:
    """Short summary of an analysed media item."""
    title = analysis.get("title") or "Untitled"
    lines = [f"*{title}*"]

    if analysis.get("kind") == "playlist":
        lines.append(f"🎞️ Playlist with {analysis.get('playlist_count', 0)} items.")
        return "\n".join(lines)

    details = []
    if analysis.get("duration"):
        minutes = int(analysis["duration"] // 60)
        seconds = int(analysis["duration"] % 60)
        details.append(f"{minutes}:{seconds:02d}")
    if analysis.get("uploader"):
        details.append(str(analysis["uploader"]))
    if analysis.get("extractor"):
        details.append(str(analysis["extractor"]))
    if details:
        lines.append(" | ".join(details))
    return "\n".join(lines)


def build_quality_buttons(analysis: Dict[str, Any], plan_id: str) -> List[List[Dict[str, str]]]:
    """Inline-keyboard rows for the available qualities.

    Each button is ``{"text": ..., "data": ...}`` so the layout can be tested
    without the Telegram library installed.
    """
    rows: List[List[Dict[str, str]]] = []
    for quality in analysis.get("qualities", []):
        label = quality.get("label") or quality.get("id")
        size = quality.get("size")
        text = f"{label} ({format_size(size)})" if size else str(label)
        rows.append(
            [
                {
                    "text": text[:60],
                    "data": f"dl|{quality.get('id')}|{plan_id}"[:64],
                }
            ]
        )
    return rows


def build_episode_buttons(
    analysis: Dict[str, Any], plan_id: str, limit: int = 10, offset: int = 0
) -> List[List[Dict[str, str]]]:
    """Inline-keyboard rows listing the episodes of a playlist.

    Long series are paged: the last row offers the next ten episodes.
    """
    entries = analysis.get("entries") or []
    rows: List[List[Dict[str, str]]] = []
    window = entries[offset : offset + limit]
    for index, entry in enumerate(window):
        title = str(entry.get("title") or entry.get("id") or offset + index + 1)
        rows.append(
            [{"text": f"{offset + index + 1}. {title}"[:60], "data": f"ep|{offset + index}|{plan_id}"[:64]}]
        )
    if offset + limit < len(entries):
        rows.append(
            [
                {
                    "text": f"➕ More ({len(entries) - offset - limit} left)",
                    "data": f"epnext|{offset + limit}|{plan_id}"[:64],
                }
            ]
        )
    return rows


def build_catalogue_buttons(results: List[Dict[str, Any]], plan_id: str) -> List[List[Dict[str, str]]]:
    """Inline-keyboard rows for a Rare Toons catalogue search.

    Every result gets its own row and its own ``EP`` button: pressing it opens
    the episode list of that series.
    """
    rows: List[List[Dict[str, str]]] = []
    for index, item in enumerate(results):
        title = str(item.get("title") or item.get("slug") or index + 1)
        rows.append([{"text": f"📺 Ep - {title}"[:60], "data": f"cat|{index}|{plan_id}"[:64]}])
    return rows


def build_start_buttons() -> List[List[Dict[str, str]]]:
    """Inline-keyboard rows shown under the welcome message."""
    return [
        [{"text": "⭐ Rare Toons", "data": "menu|raretoon"}],
        [
            {"text": "🌐 Sites", "data": "menu|sites"},
            {"text": "📂 History", "data": "menu|history"},
        ],
    ]


def format_progress(job: Dict[str, Any]) -> str:
    """Progress line shown while a download runs."""
    status = job.get("status")
    if status == "completed":
        return f"✅ Done: {job.get('filename') or 'file saved'}"
    if status == "error":
        return f"❌ Failed: {job.get('error') or 'unknown error'}"
    if status == "cancelled":
        return "🚫 Cancelled."

    percent = float(job.get("progress") or 0)
    bar_length = 20
    filled = int(bar_length * percent / 100)
    bar = "█" * filled + "░" * (bar_length - filled)

    parts = [f"[{bar}] {percent:.1f}%"]
    if job.get("downloaded_bytes"):
        parts.append(format_size(job.get("downloaded_bytes")))
        if job.get("total_bytes"):
            parts[-1] += f" / {format_size(job.get('total_bytes'))}"
    if job.get("speed"):
        parts.append(f"⚡ {format_size(job.get('speed'))}/s")
    if job.get("eta") is not None:
        parts.append(f"ETA {int(job.get('eta'))}s")
    parts.append(str(job.get("stage") or "working..."))
    return " ".join(parts)


def can_upload(size: Optional[float], limit_mb: int = TELEGRAM_UPLOAD_LIMIT_MB) -> bool:
    """True when the file fits into a normal Bot API upload."""
    if not size:
        return True
    return size <= limit_mb * 1024 * 1024


def format_caption(job: Dict[str, Any]) -> str:
    """Caption attached to the uploaded file."""
    title = job.get("title") or job.get("filename") or "Download"
    caption = str(title)
    if job.get("quality_label"):
        caption += f"\n{job['quality_label']}"
    if job.get("filename"):
        caption += f"\n{job['filename']}"
    return caption[:1024]


def format_parts_caption(
    job: Dict[str, Any],
    parts: Sequence[Path],
    original: str,
    limit_mb: int = TELEGRAM_UPLOAD_LIMIT_MB,
) -> str:
    """Caption of the first part of a split upload."""
    caption = format_caption(job)
    names = [part.name for part in parts]
    command = fileparts.merge_command(original, names)
    caption += (
        f"\n\n✂️ Split into {len(parts)} parts "
        f"({limit_mb} MB each), they are the raw bytes of the file."
        f"\n🔧 Merge them again:\n{command}"
    )
    return caption[:1024]


# --------------------------------------------------------------------------- #
# the bot
# --------------------------------------------------------------------------- #


class TelegramDownloadBot:
    """Wires Telegram handlers to the shared job manager."""

    def __init__(self, manager: JobManager, web_url: str = "") -> None:
        self.manager = manager
        self.web_url = web_url.rstrip("/")
        self.application: Optional[Any] = None

    # -- helpers ---------------------------------------------------------- #
    def _authorised(self, update: Any) -> bool:
        allowed = config.TELEGRAM_ALLOWED_CHATS
        if not allowed:
            return True
        chat = getattr(update, "effective_chat", None)
        chat_id = str(getattr(chat, "id", ""))
        return chat_id in allowed

    async def _reply(self, update: Any, text: str, reply_markup: Any = None) -> None:
        message = getattr(update, "effective_message", None)
        if message is None:
            return
        await message.reply_text(text, reply_markup=reply_markup)

    # -- commands --------------------------------------------------------- #
    async def on_start(self, update: Any, context: Any) -> None:
        if not self._authorised(update):
            return
        rows = build_start_buttons()
        keyboard = InlineKeyboardMarkup(
            [
                [InlineKeyboardButton(button["text"], callback_data=button["data"]) for button in row]
                for row in rows
            ]
        )
        await self._reply(
            update,
            "👋 Send me a link and I will download it for you.\n\n"
            "I support 1,700+ sites, including toonworld4all.me, rareanimes.foo, "
            "YouTube, TikTok, X/Twitter, Instagram and more.\n\n"
            "Tap ⭐ Rare Toons to browse the anime catalogue, or just paste a link.\n\n"
            "Commands:\n"
            "/help - how to use me\n"
            "/sites - how many sites are supported\n"
            "/history - your recent downloads",
            reply_markup=keyboard,
        )

    async def on_help(self, update: Any, context: Any) -> None:
        if not self._authorised(update):
            return
        await self._reply(
            update,
            "🛠️ How to use me:\n\n"
            "1. Send a link (or any message containing a link).\n"
            "2. Pick a quality from the buttons.\n"
            "3. I download it and upload the file here as an MP4.\n\n"
            "⭐ Tap the Rare Toons button on /start to browse the catalogue.\n"
            "💡 For a playlist, send the season link and choose an episode.\n"
            "🛑 Every download shows its job id - send /cancel <id> to stop it.",
        )

    async def on_sites(self, update: Any, context: Any) -> None:
        if not self._authorised(update):
            return
        from .ytdlp_client import supported_extractors

        names = await asyncio.to_thread(supported_extractors)
        await self._reply(update, f"🌐 I can handle {len(names)} different sites.")

    async def on_history(self, update: Any, context: Any) -> None:
        if not self._authorised(update):
            return
        history = self.manager.history(limit=10)
        if not history:
            await self._reply(update, "📭 No downloads yet.")
            return
        lines = ["📂 Your recent downloads:"]
        for item in history:
            lines.append(f"- {item.get('title') or item.get('id')} [{item.get('status')}]")
        await self._reply(update, "\n".join(lines))

    async def on_menu(self, update: Any, context: Any) -> None:
        """Handle the buttons under the welcome message."""
        query = getattr(update, "callback_query", None)
        if query is None:
            return
        if not self._authorised(update):
            await query.answer("Not authorised.", show_alert=True)
            return
        await query.answer()
        parts = (query.data or "").split("|")
        action = parts[1] if len(parts) > 1 else ""

        if action == "sites":
            from .ytdlp_client import supported_extractors

            names = await asyncio.to_thread(supported_extractors)
            await query.message.reply_text(f"🌐 I can handle {len(names)} different sites.")
            return

        if action == "history":
            history = self.manager.history(limit=10)
            if not history:
                await query.message.reply_text("📭 No downloads yet.")
                return
            lines = ["📂 Your recent downloads:"]
            for item in history:
                lines.append(f"- {item.get('title') or item.get('id')} [{item.get('status')}]")
            await query.message.reply_text("\n".join(lines))
            return

        if action == "raretoon":
            data = getattr(context, "user_data", None)
            if data is not None:
                data["raretoon_pending"] = True
            await query.message.reply_text(
                "⭐ Send me the title you are looking for.\n\nExample: black clover"
            )

    async def _search_catalogue(self, message: Any, term: str) -> None:
        """Search the Rare Toons catalogue and send one card per result."""
        from .sources import raretoon

        status = await message.reply_text(f"🔎 Searching for {term}...")
        try:
            payload = await asyncio.to_thread(raretoon.search, term)
        except Exception as exc:  # noqa: BLE001
            await status.edit_text(f"❌ The catalogue could not be read.\n\n{exc}")
            return

        results = payload.get("results") or []
        if not results:
            await status.edit_text(f"😕 Nothing matched '{term}'.")
            return

        plan = {"kind": "raretoon_search", "results": results, "query": term}
        plan_id = self.manager.store_plan(plan)
        await status.edit_text(
            f"⭐ *{term}* - {len(results)} match(es).\n"
            "Tap 📺 Episodes under a poster to open its episode list."
        )
        for index, item in enumerate(results[:_CATALOGUE_CARDS]):
            await self._send_catalogue_card(message, item, index, plan_id)

    async def _send_catalogue_card(
        self, message: Any, item: Dict[str, Any], index: int, plan_id: str
    ) -> Any:
        """Send a poster with an ``Episodes`` button underneath it."""
        title = str(item.get("title") or item.get("slug") or index + 1)
        caption = f"⭐ {title}"
        episodes = item.get("episodes")
        if episodes:
            caption += f"\n🎞️ {episodes} episodes"
        keyboard = InlineKeyboardMarkup(
            [
                [
                    InlineKeyboardButton(
                        "📺 Episodes", callback_data=f"cat|{index}|{plan_id}"[:64]
                    )
                ]
            ]
        )
        thumbnail = item.get("thumbnail")
        if thumbnail:
            try:
                return await message.reply_photo(
                    photo=thumbnail, caption=caption, reply_markup=keyboard
                )
            except Exception as exc:  # noqa: BLE001
                log.warning("the poster for %s could not be sent: %s", title, exc)
        return await message.reply_text(caption, reply_markup=keyboard)

    # -- link handling ---------------------------------------------------- #
    async def _offer(
        self, message: Any, analysis: Dict[str, Any], plan_id: str, edit: bool = True
    ) -> None:
        """Show the episode or quality keyboard for an analysed item.

        ``edit`` rewrites the given message (it carries text); ``edit=False``
        sends a fresh message instead, which is needed when the message the
        button hangs off is a photo and cannot be turned into text.
        """
        summary = describe_analysis(analysis)

        async def show(text: str, keyboard: Any) -> None:
            if edit:
                await message.edit_text(text, reply_markup=keyboard)
            else:
                await message.reply_text(text, reply_markup=keyboard)

        if analysis.get("kind") == "playlist":
            rows = build_episode_buttons(analysis, plan_id)
            if not rows:
                await show("❌ That playlist is empty.", None)
                return
            keyboard = InlineKeyboardMarkup(
                [
                    [InlineKeyboardButton(button["text"], callback_data=button["data"]) for button in row]
                    for row in rows
                ]
            )
            await show(f"{summary}\n\n🎞️ Pick an episode:", keyboard)
            return

        rows = build_quality_buttons(analysis, plan_id)
        if not rows:
            await show("❌ That link has no downloadable formats.", None)
            return
        keyboard = InlineKeyboardMarkup(
            [
                [InlineKeyboardButton(button["text"], callback_data=button["data"]) for button in row]
                for row in rows
            ]
        )
        await show(f"{summary}\n\n⚡ Pick a quality:", keyboard)

    async def on_message(self, update: Any, context: Any) -> None:
        if not self._authorised(update):
            return
        message = getattr(update, "effective_message", None)
        if message is None or not message.text:
            return

        data = getattr(context, "user_data", None)
        if data is not None and data.pop("raretoon_pending", False):
            term = message.text.strip()
            if term and not extract_url(term) and not term.startswith("/"):
                await self._search_catalogue(message, term)
                return

        url = extract_url(message.text)
        if not url:
            return

        status = await message.reply_text("🔎 Analysing the link...")
        try:
            analysis = await asyncio.to_thread(self.manager.analyse, url)
        except Exception as exc:  # noqa: BLE001
            await status.edit_text(f"❌ Could not read that link.\n\n{exc}")
            return

        plan_id = self.manager.store_plan(analysis)
        await self._offer(status, analysis, plan_id)

    async def on_quality(self, update: Any, context: Any) -> None:
        query = getattr(update, "callback_query", None)
        if query is None:
            return
        if not self._authorised(update):
            await query.answer("Not authorised.", show_alert=True)
            return

        await query.answer()
        parts = (query.data or "").split("|")
        if not parts:
            return
        kind = parts[0]

        if kind == "cancel":
            job_id = parts[1] if len(parts) > 1 else ""
            if self.manager.cancel(job_id):
                await query.edit_message_text("🛑 Cancelling...")
            else:
                await query.edit_message_text("⚠️ That download is not running any more.")
            return

        if len(parts) != 3:
            return
        kind, value, plan_id = parts

        plan = self.manager.get_plan(plan_id)
        if not plan:
            await query.edit_message_text("⌛ That offer expired - send the link again.")
            return

        if kind == "cat":
            results = plan.get("results") or []
            index = int(value)
            if index >= len(results):
                await query.message.reply_text("⚠️ That entry is no longer available.")
                return
            url = results[index].get("url")
            if not url:
                await query.message.reply_text("⚠️ That entry has no link.")
                return
            await query.message.reply_text("🔎 Reading the series...")
            try:
                analysis = await asyncio.to_thread(self.manager.analyse, url)
            except Exception as exc:  # noqa: BLE001
                await query.message.reply_text(f"❌ Could not read that series.\n\n{exc}")
                return
            new_plan_id = self.manager.store_plan(analysis)
            await self._offer(query.message, analysis, new_plan_id, edit=False)
            return

        if kind == "epnext":
            offset = int(value)
            rows = build_episode_buttons(plan, plan_id, offset=offset)
            keyboard = InlineKeyboardMarkup(
                [
                    [InlineKeyboardButton(button["text"], callback_data=button["data"]) for button in row]
                    for row in rows
                ]
            )
            await query.edit_message_text(
                f"{describe_analysis(plan)}\n\n🎞️ Pick an episode:", reply_markup=keyboard
            )
            return

        if kind == "ep":
            entries = plan.get("entries") or []
            index = int(value)
            if index >= len(entries):
                await query.edit_message_text("⚠️ That episode is no longer available.")
                return
            entry = entries[index]
            url = entry.get("url")
            title = entry.get("title")
            await query.edit_message_text(f"🔎 Reading {title or 'episode'}...")
            try:
                analysis = await asyncio.to_thread(self.manager.analyse, url)
            except Exception as exc:  # noqa: BLE001
                await query.edit_message_text(f"❌ Could not read that episode.\n\n{exc}")
                return
            plan_id = self.manager.store_plan(analysis)
            quality = next(
                (q for q in analysis.get("qualities", []) if q.get("id") == "best"), None
            ) or (analysis.get("qualities") or [{}])[0]
        else:
            analysis = plan
            url = plan.get("webpage_url") or plan.get("url")
            title = plan.get("title")
            quality = next(
                (q for q in analysis.get("qualities", []) if q.get("id") == value), None
            )
            if quality is None:
                await query.edit_message_text("⚠️ That quality is no longer available.")
                return

        message = await query.edit_message_text(f"⬇️ Starting download: {title or 'file'}")
        job = self.manager.create_from_analysis(
            url,
            analysis,
            quality_id=quality.get("id", "best"),
            mode="audio" if quality.get("kind") == "audio" else "video",
        )
        await self._follow(job.id, message)

    async def on_cancel(self, update: Any, context: Any) -> None:
        if not self._authorised(update):
            return
        message = getattr(update, "effective_message", None)
        if message is None or not message.text:
            return
        parts = message.text.split()
        job_id = parts[-1].lstrip("/") if parts else ""

        if not job_id or job_id.lower() == "cancel":
            running = [
                job
                for job in self.manager.all()
                if job.status not in {"completed", "error", "cancelled"}
            ]
            if not running:
                await self._reply(update, "🟢 No download is running.")
                return
            lines = ["🛑 Running downloads - send /cancel <id>:"]
            for job in running:
                lines.append(f"- `{job.id}` {job.title}")
            await self._reply(update, "\n".join(lines))
            return

        if self.manager.cancel(job_id):
            await self._reply(update, "🛑 Cancelling...")
        else:
            await self._reply(update, "⚠️ No running download with that id.")

    # -- progress --------------------------------------------------------- #
    async def _follow(self, job_id: str, message: Any) -> None:
        last = ""
        keyboard = InlineKeyboardMarkup(
            [[InlineKeyboardButton("🛑 Cancel", callback_data=f"cancel|{job_id}")]]
        )
        while True:
            job = self.manager.get(job_id)
            if job is None:
                break
            snapshot = job.to_dict()
            line = f"{format_progress(snapshot)}\n🆔 Job id: `{job_id}`"
            if line != last:
                last = line
                try:
                    await message.edit_text(line, reply_markup=keyboard)
                except Exception:  # pragma: no cover - message may be gone
                    pass
            if snapshot["status"] in {"completed", "error", "cancelled"}:
                break
            await asyncio.sleep(_PROGRESS_INTERVAL)

        job = self.manager.get(job_id)
        if job is None:
            return
        snapshot = job.to_dict()

        if snapshot["status"] != "completed":
            try:
                await message.edit_text(format_progress(snapshot), reply_markup=None)
            except Exception:  # pragma: no cover
                pass
            return

        # Use the job object for the path: the public snapshot deliberately
        # hides server-side paths.
        path = Path(job.filepath or "")
        if not job.filepath or not path.exists():
            await message.edit_text("❌ The file disappeared before it could be sent.")
            return

        await self._deliver(message, snapshot, path)

    async def _deliver(self, message: Any, snapshot: Dict[str, Any], path: Path) -> None:
        """Turn the finished file into an MP4 and send it with a thumbnail."""
        caption = format_caption(snapshot)
        info: Dict[str, Any] = {}
        media_path = path
        thumb: Optional[Path] = None
        temporary: List[Path] = []

        try:
            if media_convert.available():
                info = await asyncio.to_thread(media_convert.probe, path)
                if info.get("video_codec") and not media_convert.is_mp4(path, info):
                    try:
                        await message.edit_text(
                            "🔧 Preparing the episode as MP4...", reply_markup=None
                        )
                    except Exception:  # pragma: no cover
                        pass
                    converted = await asyncio.to_thread(media_convert.to_mp4, path)
                    if converted is not None:
                        media_path = converted
                        if converted != path:
                            temporary.append(converted)
                        info = await asyncio.to_thread(media_convert.probe, converted) or info

            size = media_path.stat().st_size
            if info.get("video_codec"):
                thumb = await asyncio.to_thread(media_convert.thumbnail_from_video, media_path)
                if thumb is not None and thumb.parent == media_path.parent:
                    temporary.append(thumb)

            if telegram_mtproto.available() and size <= MT_PROTO_LIMIT_MB * 1024 * 1024:
                chat_id = getattr(message, "chat_id", None)
                if chat_id is not None:
                    try:
                        await message.edit_text(
                            "⬆️ Uploading the episode via MTProto...", reply_markup=None
                        )
                    except Exception:  # pragma: no cover
                        pass
                    try:
                        await telegram_mtproto.send_video(
                            chat_id=chat_id,
                            path=media_path,
                            caption=caption,
                            thumb=thumb,
                            meta=info,
                        )
                    except Exception as exc:  # noqa: BLE001
                        log.warning("the MTProto upload failed, falling back: %s", exc)
                    else:
                        try:
                            await message.edit_text("✅ Sent.", reply_markup=None)
                        except Exception:  # pragma: no cover
                            pass
                        return

            limit_mb = config.TELEGRAM_MAX_UPLOAD_MB or TELEGRAM_UPLOAD_LIMIT_MB
            if not can_upload(size, limit_mb):
                if config.TELEGRAM_API_BASE:
                    link = (
                        f"{self.web_url}/api/jobs/{snapshot['id']}/file" if self.web_url else ""
                    )
                    hint = (
                        f"\n\n🔗 Grab it from the web interface instead:\n{link}"
                        if link
                        else "\n\n🔗 Raise TELEGRAM_MAX_UPLOAD_MB or use a local Bot API server."
                    )
                    await message.edit_text(
                        f"⚠️ The file is {format_size(size)}, which is larger than the "
                        f"{limit_mb} MB Telegram upload limit.{hint}"
                    )
                    return
                await self._send_parts(message, media_path, snapshot, limit_mb)
                return

            try:
                if media_path.suffix.lower() in _VIDEO_SUFFIXES:
                    kwargs: Dict[str, Any] = {
                        "video": str(media_path),
                        "caption": caption,
                        "supports_streaming": True,
                    }
                    if thumb is not None:
                        kwargs["thumbnail"] = InputFile(str(thumb))
                    await message.reply_video(**kwargs)
                else:
                    await message.reply_document(document=str(media_path), caption=caption)
                await message.edit_text("✅ Sent.", reply_markup=None)
            except Exception as exc:  # noqa: BLE001
                await message.edit_text(
                    f"❌ Could not upload the file: {exc}", reply_markup=None
                )
        finally:
            for item in temporary:
                try:
                    item.unlink()
                except OSError:
                    pass

    async def _send_parts(
        self,
        message: Any,
        path: Path,
        snapshot: Dict[str, Any],
        limit_mb: int,
    ) -> None:
        """Send a file that is too big as a series of parts."""
        size = path.stat().st_size
        limit_bytes = min(limit_mb, _PART_SIZE_MB) * 1024 * 1024
        try:
            parts = await asyncio.get_running_loop().run_in_executor(
                None,
                fileparts.split_file,
                path,
                limit_bytes,
            )
        except Exception as exc:  # noqa: BLE001
            await message.edit_text(f"❌ Could not split the file: {exc}", reply_markup=None)
            return

        if not parts:
            await message.edit_text("❌ The file is empty.", reply_markup=None)
            return

        try:
            await message.edit_text(
                f"✂️ Splitting into {len(parts)} parts of {format_size(limit_bytes)}...",
                reply_markup=None,
            )
            names = [part.name for part in parts]
            original = path.name
            command = fileparts.merge_command(original, names)
            script = fileparts.build_merge_script(original, names)

            for index, part in enumerate(parts):
                caption = (
                    format_parts_caption(snapshot, parts, original, limit_mb)
                    if index == 0
                    else f"✂️ Part {index + 1} of {len(parts)}"
                )
                await self._send_part(message, part, caption)

            script_path = path.parent / f"{original}.merge.sh"
            script_path.write_text(script, encoding="utf-8")
            try:
                await message.reply_document(
                    document=str(script_path),
                    caption=(
                        "🧩 Merge script - put it next to the parts and run:\n"
                        f"sh {script_path.name}"
                    ),
                )
            finally:
                try:
                    script_path.unlink()
                except OSError:
                    pass

            await message.edit_text(
                f"✅ Sent in {len(parts)} parts.\n\n🔧 Merge them again:\n{command}",
                reply_markup=None,
            )
        except Exception as exc:  # noqa: BLE001
            await message.edit_text(f"❌ Could not upload the parts: {exc}", reply_markup=None)
        finally:
            fileparts.cleanup_parts(parts)

    async def _send_part(self, message: Any, part: Path, caption: str) -> None:
        """Send one part as its own request.

        The Bot API refuses a multipart body that carries more than one big
        file ("Request Entity Too Large"), so every part travels alone.

        A part is tens of megabytes, and a connection that dies halfway
        through the body is not unusual -- the transport reports "Too little
        data for declared Content-Length" and the part is gone.  The part is
        sent again with a fresh handle, because the first attempt has already
        read the file to the end.
        """
        last: Optional[BaseException] = None
        for attempt in range(1, _UPLOAD_ATTEMPTS + 1):
            handle = part.open("rb")
            try:
                await message.reply_document(
                    document=InputFile(
                        handle,
                        filename=part.name,
                        read_file_handle=False,
                    ),
                    caption=caption,
                )
                return
            except (NetworkError, TimedOut) as exc:
                last = exc
                log.warning(
                    "the part %s did not go through (attempt %s): %s",
                    part.name,
                    attempt,
                    exc,
                )
                if attempt < _UPLOAD_ATTEMPTS:
                    await asyncio.sleep(2 * attempt)
            finally:
                try:
                    handle.close()
                except OSError:
                    pass
        raise last if last else RuntimeError("the part could not be sent")


# --------------------------------------------------------------------------- #
# lifecycle helpers
# --------------------------------------------------------------------------- #


def build_application(manager: JobManager, web_url: str = "") -> Optional[Any]:
    """Create the Telegram application, or ``None`` when unavailable."""
    if not TELEGRAM_AVAILABLE or not config.TELEGRAM_BOT_TOKEN:
        return None

    bot = TelegramDownloadBot(manager, web_url=web_url)
    builder = Application.builder().token(config.TELEGRAM_BOT_TOKEN)
    if config.TELEGRAM_API_BASE:
        builder = builder.base_url(config.TELEGRAM_API_BASE)
    application = builder.build()

    application.add_handler(CommandHandler("start", bot.on_start))
    application.add_handler(CommandHandler("help", bot.on_help))
    application.add_handler(CommandHandler("sites", bot.on_sites))
    application.add_handler(CommandHandler("history", bot.on_history))
    application.add_handler(CommandHandler("cancel", bot.on_cancel))
    application.add_handler(CallbackQueryHandler(bot.on_menu, pattern=r"^menu\|"))
    application.add_handler(CallbackQueryHandler(bot.on_quality))
    application.add_handler(CommandHandler("download", bot.on_message))
    # A pasted link is the normal way to use the bot, so every message that
    # carries a URL is handled - not only the /download command.
    application.add_handler(
        MessageHandler(filters.Entity(filters.MessageEntity.URL), bot.on_message)
    )
    application.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, bot.on_message))

    bot.application = application
    return bot.application


async def start_bot(manager: JobManager, web_url: str = "") -> Optional[Any]:
    """Start long polling.  Returns the application so it can be stopped."""
    application = build_application(manager, web_url=web_url)
    if application is None:
        if config.TELEGRAM_BOT_TOKEN and not TELEGRAM_AVAILABLE:
            log.warning("TELEGRAM_BOT_TOKEN is set but python-telegram-bot is not installed")
        return None

    await application.initialize()
    await application.start()
    await application.updater.start_polling(drop_pending_updates=True)
    log.info("Telegram bot is polling")
    return application


async def stop_bot(application: Optional[Any]) -> None:
    """Stop a bot started by :func:`start_bot`."""
    if application is None:
        return
    try:
        await application.updater.stop()
        await application.stop()
        await application.shutdown()
    except Exception:  # pragma: no cover - best effort
        pass
    try:
        await telegram_mtproto.stop()
    except Exception:  # pragma: no cover - best effort
        pass
