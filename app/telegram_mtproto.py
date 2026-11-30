"""MTProto uploader built on Pyrogram.

The hosted Bot API refuses any file over 50 MB, which is far below the size of
a full anime episode.  A bot that speaks MTProto itself, using the same bot
token but on the client protocol, can upload files up to 2 GB.  This module
keeps a single lazy client alive and hands it the local files the downloader
already produced.

The client is created with ``no_updates=True``: the Bot API long poller stays
the only consumer of updates, so the two libraries never fight over
``getUpdates``.
"""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from typing import Any, Dict, Optional

from app.config import DATA_DIR, TELEGRAM_API_HASH, TELEGRAM_API_ID, TELEGRAM_BOT_TOKEN

log = logging.getLogger(__name__)

SESSION_NAME = "uvd-mtproto"

_client: Any = None
_start_lock: Optional[asyncio.Lock] = None


def available() -> bool:
    """True when MTProto can be used at all (library + credentials present)."""
    if not (TELEGRAM_BOT_TOKEN and TELEGRAM_API_ID and TELEGRAM_API_HASH):
        return False
    try:
        import pyrogram  # noqa: F401
    except Exception:
        return False
    return True


async def _get_client() -> Any:
    global _client, _start_lock
    if _start_lock is None:
        _start_lock = asyncio.Lock()
    async with _start_lock:
        if _client is not None:
            return _client
        from pyrogram import Client

        client = Client(
            SESSION_NAME,
            api_id=TELEGRAM_API_ID,
            api_hash=TELEGRAM_API_HASH,
            bot_token=TELEGRAM_BOT_TOKEN,
            workdir=str(DATA_DIR),
            no_updates=True,
            in_memory=False,
        )
        await client.start()
        _client = client
        log.info("MTProto uploader connected")
        return client


async def _stop_client() -> None:
    global _client
    client, _client = _client, None
    if client is None:
        return
    try:
        await client.stop()
    except Exception as exc:  # pragma: no cover - shutdown is best effort
        log.warning("MTProto shutdown failed: %s", exc)


async def stop() -> None:
    await _stop_client()


def _media_kwargs(path: Path, meta: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    kwargs: Dict[str, Any] = {}
    if not meta:
        return kwargs
    duration = meta.get("duration")
    if duration:
        kwargs["duration"] = int(duration)
    width = meta.get("width")
    height = meta.get("height")
    if width:
        kwargs["width"] = int(width)
    if height:
        kwargs["height"] = int(height)
    return kwargs


async def send_video(
    chat_id: int,
    path: Path,
    caption: Optional[str] = None,
    thumb: Optional[Path] = None,
    meta: Optional[Dict[str, Any]] = None,
    on_progress: Optional[Any] = None,
) -> Any:
    """Upload *path* as a streaming video and return the sent message."""
    client = await _get_client()
    kwargs = _media_kwargs(path, meta)
    if on_progress is not None:
        kwargs["progress"] = on_progress
    return await client.send_video(
        chat_id=chat_id,
        video=str(path),
        caption=caption,
        thumb=str(thumb) if thumb else None,
        supports_streaming=True,
        **kwargs,
    )


async def send_document(
    chat_id: int,
    path: Path,
    caption: Optional[str] = None,
    thumb: Optional[Path] = None,
    on_progress: Optional[Any] = None,
) -> Any:
    """Upload *path* as a plain document and return the sent message."""
    client = await _get_client()
    kwargs: Dict[str, Any] = {}
    if on_progress is not None:
        kwargs["progress"] = on_progress
    return await client.send_document(
        chat_id=chat_id,
        document=str(path),
        caption=caption,
        thumb=str(thumb) if thumb else None,
        **kwargs,
    )
