"""Tests for the ffmpeg based MP4 conversion and thumbnail extraction."""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import media_convert  # noqa: E402

FFMPEG = shutil.which("ffmpeg")
FFPROBE = shutil.which("ffprobe")

pytestmark = pytest.mark.skipif(
    not (FFMPEG and FFPROBE), reason="ffmpeg is not installed"
)


def _make_mkv(path: Path, seconds: int = 2) -> Path:
    command = [
        FFMPEG,
        "-y",
        "-hide_banner",
        "-loglevel",
        "error",
        "-f",
        "lavfi",
        "-i",
        f"testsrc=size=320x240:rate=10:duration={seconds}",
        "-f",
        "lavfi",
        "-i",
        f"sine=frequency=440:duration={seconds}",
        "-c:v",
        "libx264",
        "-c:a",
        "aac",
        "-shortest",
        str(path),
    ]
    subprocess.run(command, check=True, capture_output=True, timeout=180)
    return path


def test_probe_reads_the_container_and_the_codecs(tmp_path):
    source = _make_mkv(tmp_path / "clip.mkv")

    info = media_convert.probe(source)

    assert "matroska" in info["container"]
    assert info["video_codec"] == "h264"
    assert info["audio_codec"] == "aac"
    assert info["width"] == 320
    assert info["height"] == 240
    assert info["duration"] > 0


def test_a_matroska_file_is_remuxed_into_an_mp4(tmp_path):
    source = _make_mkv(tmp_path / "clip.mkv")
    target = tmp_path / "clip.mp4"

    result = media_convert.to_mp4(source, target)

    assert result == target
    assert target.exists()
    assert target.stat().st_size > 0
    info = media_convert.probe(target)
    assert "mp4" in info["container"]
    assert media_convert.is_mp4(target, info)


def test_an_mp4_is_returned_untouched(tmp_path):
    source = _make_mkv(tmp_path / "clip.mkv")
    target = media_convert.to_mp4(source, tmp_path / "clip.mp4")
    stamp = target.stat().st_mtime_ns

    again = media_convert.to_mp4(target, tmp_path / "other.mp4")

    assert again == target
    assert target.stat().st_mtime_ns == stamp


def test_a_thumbnail_is_taken_from_the_video(tmp_path):
    source = _make_mkv(tmp_path / "clip.mkv")
    target = tmp_path / "clip.thumb.jpg"

    thumb = media_convert.thumbnail_from_video(source, target)

    assert thumb == target
    assert thumb.exists()
    assert thumb.stat().st_size > 0
    assert thumb.stat().st_size <= media_convert.THUMB_MAX_BYTES
    assert thumb.read_bytes()[:2] == b"\xff\xd8"


def test_a_missing_file_has_no_thumbnail(tmp_path):
    assert media_convert.thumbnail_from_video(tmp_path / "nope.mkv") is None
    assert media_convert.to_mp4(tmp_path / "nope.mkv") is None
