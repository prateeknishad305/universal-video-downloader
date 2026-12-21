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


# --- cover picture and MP4 finalising --------------------------------------- #
def _make_video(path, seconds=30, black_first=2):
    """A clip that starts black, then shows a busy test pattern."""
    import subprocess
    subprocess.run(
        ["ffmpeg", "-y", "-loglevel", "error",
         "-f", "lavfi", "-i", f"testsrc2=size=640x360:rate=10:duration={seconds}",
         "-f", "lavfi", "-i", f"sine=duration={seconds}",
         "-vf", f"fade=in:st={black_first}:d=0.5:color=black,format=yuv420p",
         "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac", str(path)],
        check=True,
    )


def test_best_frame_skips_black_frames(tmp_path):
    from app import media_convert as mc
    clip = tmp_path / "clip.mp4"
    _make_video(clip, seconds=30)
    cover = mc.best_frame(clip)
    assert cover is not None and cover.exists()
    assert cover.stat().st_size > 5000  # a black frame is a few hundred bytes


def test_embed_cover_adds_picture_stream(tmp_path):
    from app import media_convert as mc
    clip = tmp_path / "clip.mp4"
    _make_video(clip, seconds=10)
    cover = mc.best_frame(clip)
    assert mc.embed_cover(clip, cover)
    import subprocess
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "stream=codec_name:stream_disposition=attached_pic",
         "-of", "csv=p=0", str(clip)], capture_output=True, text=True).stdout
    assert "mjpeg" in out and "1" in out


def test_finalise_video_turns_mkv_into_mp4_with_cover(tmp_path):
    from app import media_convert as mc
    mp4 = tmp_path / "src.mp4"
    _make_video(mp4, seconds=10)
    mkv = tmp_path / "episode.mkv"
    import subprocess
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(mp4), "-c", "copy", str(mkv)], check=True)
    out = mc.finalise_video(mkv)
    assert out.suffix == ".mp4" and out.exists()
    assert not mkv.exists()
    assert mc.is_mp4(out)


def test_thumbnail_respects_telegram_limits(tmp_path):
    from app import media_convert as mc
    clip = tmp_path / "clip.mp4"
    _make_video(clip, seconds=30)
    thumb = mc.thumbnail_from_video(clip)
    assert thumb is not None
    assert thumb.stat().st_size <= mc.THUMB_MAX_BYTES
