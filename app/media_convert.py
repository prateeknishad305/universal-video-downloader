"""Media conversion for the Telegram bot.

Telegram only plays MPEG4 videos, so an episode that arrives as a Matroska
file is remuxed into an MP4 container before it is sent.  A remux copies the
video stream bit for bit and only rewrites the container, which takes seconds
instead of the half an hour a re-encode of a full episode needs.  Only when
the codecs are not MPEG4 compatible is the video re-encoded.

The same module produces the JPEG thumbnail Telegram shows while the video is
still loading.
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import subprocess
from pathlib import Path
from typing import Any, Dict, Optional

from app.config import FFMPEG_THREADS

log = logging.getLogger(__name__)

THUMB_MAX_WIDTH = 320
THUMB_MAX_BYTES = 200 * 1024
THUMB_QUALITY_LADDER = (2, 3, 4, 6, 8, 12)
COVER_MAX_WIDTH = 1280
COVER_SAMPLE_POINTS = (0.08, 0.15, 0.25, 0.35, 0.5, 0.65)

_MP4_SUFFIXES = {".mp4", ".m4v", ".mov"}
_MP4_VIDEO_CODECS = {"h264", "hevc"}
_MP4_AUDIO_CODECS = {"aac", "mp3", "alac"}


def _binary(name: str) -> Optional[str]:
    return shutil.which(name)


def available() -> bool:
    """True when both ffmpeg and ffprobe are on the PATH."""
    return bool(_binary("ffmpeg") and _binary("ffprobe"))


def _run(command: list, timeout: int) -> bool:
    try:
        completed = subprocess.run(command, capture_output=True, timeout=timeout)
    except (OSError, subprocess.SubprocessError) as exc:
        log.warning("media command failed: %s", exc)
        return False
    if completed.returncode != 0:
        detail = completed.stderr.decode("utf-8", "replace").strip().splitlines()
        log.warning("media command returned %s: %s", completed.returncode, detail[-1] if detail else "")
        return False
    return True


def probe(path: Path) -> Dict[str, Any]:
    """Container, duration, size and the codecs of a media file."""
    ffprobe = _binary("ffprobe")
    if not ffprobe:
        return {}
    command = [
        ffprobe,
        "-v",
        "error",
        "-show_entries",
        "format=duration,format_name,size",
        "-show_entries",
        "stream=codec_type,codec_name,width,height",
        "-of",
        "json",
        str(path),
    ]
    try:
        completed = subprocess.run(command, capture_output=True, timeout=120)
    except (OSError, subprocess.SubprocessError) as exc:
        log.warning("ffprobe failed for %s: %s", path, exc)
        return {}
    if completed.returncode != 0:
        return {}
    try:
        payload = json.loads(completed.stdout.decode("utf-8", "replace") or "{}")
    except ValueError:
        return {}

    info: Dict[str, Any] = {}
    fmt = payload.get("format") or {}
    info["container"] = str(fmt.get("format_name") or "")
    try:
        info["duration"] = float(fmt.get("duration") or 0) or None
    except (TypeError, ValueError):
        info["duration"] = None
    try:
        info["size"] = int(fmt.get("size") or 0) or None
    except (TypeError, ValueError):
        info["size"] = None

    for stream in payload.get("streams") or []:
        kind = stream.get("codec_type")
        if kind == "video" and "video_codec" not in info:
            info["video_codec"] = str(stream.get("codec_name") or "").lower()
            info["width"] = int(stream.get("width") or 0)
            info["height"] = int(stream.get("height") or 0)
        elif kind == "audio" and "audio_codec" not in info:
            info["audio_codec"] = str(stream.get("codec_name") or "").lower()
    return info


def is_mp4(path: Path, info: Optional[Dict[str, Any]] = None) -> bool:
    """True when the file already is an MP4 Telegram can play."""
    details = info if info is not None else probe(path)
    container = str(details.get("container") or "")
    if "mp4" not in container and "mov" not in container:
        return False
    if path.suffix.lower() not in _MP4_SUFFIXES:
        return False
    return str(details.get("video_codec") or "") in _MP4_VIDEO_CODECS


def to_mp4(source: Path, destination: Optional[Path] = None) -> Optional[Path]:
    """Return an MP4 of *source*, or ``None`` when it cannot be converted."""
    ffmpeg = _binary("ffmpeg")
    if not ffmpeg or not source.exists():
        return None

    info = probe(source)
    if is_mp4(source, info):
        return source

    target = destination or source.with_suffix(".mp4")
    if target == source:
        target = source.with_name(f"{source.stem}.telegram.mp4")
    if target.exists() and target.stat().st_size > 0:
        return target

    video_codec = str(info.get("video_codec") or "")
    audio_codec = str(info.get("audio_codec") or "")
    copy_video = video_codec in _MP4_VIDEO_CODECS
    copy_audio = audio_codec in _MP4_AUDIO_CODECS

    command = [ffmpeg, "-y", "-hide_banner", "-loglevel", "error", "-i", str(source)]
    command += ["-map", "0:v:0", "-map", "0:a:0?"]
    if copy_video:
        command += ["-c:v", "copy"]
        if video_codec == "hevc":
            command += ["-tag:v", "hvc1"]
    else:
        command += ["-c:v", "libx264", "-preset", "ultrafast", "-crf", "26", "-threads", str(FFMPEG_THREADS)]
    if not audio_codec:
        command += ["-an"]
    elif copy_audio:
        command += ["-c:a", "copy"]
    else:
        command += ["-c:a", "aac", "-b:a", "128k"]
    command += ["-movflags", "+faststart", str(target)]

    if not _run(command, timeout=3600):
        return None
    log.info("remuxed %s into %s", source.name, target.name)
    return target


def _fit_thumbnail(image: Path, destination: Path) -> Optional[Path]:
    ffmpeg = _binary("ffmpeg")
    if not ffmpeg:
        return None
    for quality in THUMB_QUALITY_LADDER:
        command = [
            ffmpeg,
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-i",
            str(image),
            "-frames:v",
            "1",
            "-vf",
            f"scale={THUMB_MAX_WIDTH}:-2",
            "-q:v",
            str(quality),
            str(destination),
        ]
        if _run(command, timeout=120) and destination.exists():
            if destination.stat().st_size <= THUMB_MAX_BYTES:
                return destination
    return destination if destination.exists() else None


def _frame(source: Path, at_seconds: float, destination: Path) -> Optional[Path]:
    ffmpeg = _binary("ffmpeg")
    if not ffmpeg:
        return None
    command = [
        ffmpeg,
        "-y",
        "-hide_banner",
        "-loglevel",
        "error",
        "-ss",
        f"{max(0.0, at_seconds):.3f}",
        "-i",
        str(source),
        "-frames:v",
        "1",
        str(destination),
    ]
    return destination if _run(command, timeout=300) and destination.exists() else None


def _sample_frame(source: Path, at_seconds: float, destination: Path, width: int) -> Optional[Path]:
    ffmpeg = _binary("ffmpeg")
    if not ffmpeg:
        return None
    command = [
        ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
        "-ss", f"{max(0.0, at_seconds):.3f}", "-i", str(source),
        "-frames:v", "1",
        "-vf", f"scale='min({width},iw)':-2",
        "-q:v", "2", str(destination),
    ]
    return destination if _run(command, timeout=300) and destination.exists() else None


def best_frame(source: Path, destination: Optional[Path] = None, width: int = COVER_MAX_WIDTH) -> Optional[Path]:
    """Pick the most detailed of a few frames spread over the video.

    A single frame at a fixed time is often black (a fade in) or a title card.
    Frames are taken at several points and the one that compresses worst (the
    largest JPEG) is kept: black and flat frames compress to almost nothing,
    a frame with a face or a scene does not.
    """
    target = destination or source.with_name(f"{source.stem}.cover.jpg")
    info = probe(source)
    duration = float(info.get("duration") or 0)
    points = [duration * f for f in COVER_SAMPLE_POINTS] if duration > 20 else [min(2.0, duration / 2) if duration else 1.0]
    best: Optional[Path] = None
    best_size = -1
    candidates = []
    try:
        for index, moment in enumerate(points):
            candidate = source.with_name(f"{source.stem}.cand{index}.jpg")
            candidates.append(candidate)
            if _sample_frame(source, moment, candidate, width):
                size = candidate.stat().st_size
                if size > best_size:
                    best, best_size = candidate, size
        if best is None:
            return None
        shutil.copyfile(best, target)
        return target
    finally:
        for candidate in candidates:
            try:
                candidate.unlink()
            except OSError:
                pass


def embed_cover(video: Path, cover: Path) -> bool:
    """Attach *cover* to an MP4 as its cover picture, without re-encoding."""
    ffmpeg = _binary("ffmpeg")
    if not ffmpeg or not video.exists() or not cover.exists():
        return False
    if video.suffix.lower() not in _MP4_SUFFIXES:
        return False
    temp = video.with_name(f"{video.stem}.cover-tmp{video.suffix}")
    command = [
        ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
        "-i", str(video), "-i", str(cover),
        "-map", "0", "-map", "1", "-c", "copy",
        "-disposition:v:1", "attached_pic",
        "-movflags", "+faststart", str(temp),
    ]
    if not _run(command, timeout=3600) or not temp.exists() or temp.stat().st_size == 0:
        try:
            temp.unlink()
        except OSError:
            pass
        return False
    os.replace(temp, video)
    return True


def finalise_video(path: Path, max_reencode_minutes: int = 0, embed: bool = True) -> Path:
    """Make a downloaded video an MP4 with a good cover; never lose the file.

    Returns the path of the file to hand out.  Every step is best effort: when
    ffmpeg is missing or a step fails, the file as downloaded is returned.
    """
    if not available() or not path.exists():
        return path
    info = probe(path)
    result = path
    if not is_mp4(path, info):
        remuxable = str(info.get("video_codec") or "") in _MP4_VIDEO_CODECS
        minutes = float(info.get("duration") or 0) / 60
        if not remuxable and max_reencode_minutes and minutes > max_reencode_minutes:
            log.warning("%s is %.0f min and needs a re-encode; keeping the original", path.name, minutes)
            return path
        converted = to_mp4(path)
        if converted is None:
            return path
        if converted != path:
            try:
                path.unlink()
            except OSError:
                pass
        result = converted
    if embed:
        cover = best_frame(result)
        if cover is not None:
            try:
                embed_cover(result, cover)
            finally:
                try:
                    cover.unlink()
                except OSError:
                    pass
    return result


def thumbnail_from_video(source: Path, destination: Optional[Path] = None) -> Optional[Path]:
    """A Telegram thumbnail from the best frame of the video."""
    target = destination or source.with_name(f"{source.stem}.thumb.jpg")
    frame = best_frame(source, source.with_name(f"{source.stem}.frame.jpg"), width=640)
    if frame is None:
        return None
    try:
        return _fit_thumbnail(frame, target)
    finally:
        try:
            frame.unlink()
        except OSError:
            pass


def thumbnail_from_image(source: Path, destination: Optional[Path] = None) -> Optional[Path]:
    """Shrink an image (a catalogue poster) into a Telegram thumbnail."""
    target = destination or source.with_name(f"{source.stem}.thumb.jpg")
    if not source.exists():
        return None
    if source.suffix.lower() in {".jpg", ".jpeg"}:
        return _fit_thumbnail(source, target)
    return _fit_thumbnail(source, target)
