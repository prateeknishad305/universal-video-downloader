"""Tests for the native YouTube source."""

from __future__ import annotations

import json

import pytest

from app import config, ytdlp_client
from app.sources import youtube

VIDEO_URL = "https://www.youtube.com/watch?v=dQw4w9WgXcQ"
SHORT_URL = "https://youtu.be/dQw4w9WgXcQ"
PLAYLIST_URL = "https://www.youtube.com/playlist?list=PLbpi6ZahtOH6Blw3RGYpWkSByi_T7Rygb"

# The shape YouTube hands out: every height in several codec families, with
# frame rates and HDR on top.
FORMATS = [
    {"format_id": "160", "ext": "mp4", "height": 144, "fps": 12,
     "vcodec": "avc1.4d400c", "acodec": "none", "filesize": 1_000_000,
     "tbr": 120.0, "dynamic_range": "SDR"},
    {"format_id": "133", "ext": "mp4", "height": 240, "fps": 25,
     "vcodec": "avc1.4d400d", "acodec": "none", "filesize": 2_000_000,
     "tbr": 200.0, "dynamic_range": "SDR"},
    {"format_id": "134", "ext": "mp4", "height": 360, "fps": 25,
     "vcodec": "avc1.42001E", "acodec": "none", "filesize": 5_000_000,
     "tbr": 500.0, "dynamic_range": "SDR"},
    {"format_id": "135", "ext": "mp4", "height": 480, "fps": 25,
     "vcodec": "avc1.4d401f", "acodec": "none", "filesize": 9_000_000,
     "tbr": 800.0, "dynamic_range": "SDR"},
    {"format_id": "136", "ext": "mp4", "height": 720, "fps": 25,
     "vcodec": "avc1.4d401f", "acodec": "none", "filesize": 18_000_000,
     "tbr": 1500.0, "dynamic_range": "SDR"},
    {"format_id": "137", "ext": "mp4", "height": 1080, "fps": 25,
     "vcodec": "avc1.640028", "acodec": "none", "filesize": 45_000_000,
     "tbr": 3500.0, "dynamic_range": "SDR"},
    {"format_id": "299", "ext": "mp4", "height": 1080, "fps": 60,
     "vcodec": "avc1.64002a", "acodec": "none", "filesize": 60_000_000,
     "tbr": 4500.0, "dynamic_range": "SDR"},
    {"format_id": "248", "ext": "webm", "height": 1080, "fps": 25,
     "vcodec": "vp09.00.50.08", "acodec": "none", "filesize": 40_000_000,
     "tbr": 3000.0, "dynamic_range": "SDR"},
    {"format_id": "303", "ext": "webm", "height": 1080, "fps": 60,
     "vcodec": "vp09.00.50.08", "acodec": "none", "filesize": 55_000_000,
     "tbr": 4200.0, "dynamic_range": "SDR"},
    {"format_id": "271", "ext": "webm", "height": 1440, "fps": 60,
     "vcodec": "vp09.00.51.08", "acodec": "none", "filesize": 120_000_000,
     "tbr": 9000.0, "dynamic_range": "HDR"},
    {"format_id": "313", "ext": "mp4", "height": 2160, "fps": 60,
     "vcodec": "vp09.00.51.08", "acodec": "none", "filesize": 250_000_000,
     "tbr": 18000.0, "dynamic_range": "HDR"},
    {"format_id": "401", "ext": "mp4", "height": 2160, "fps": 60,
     "vcodec": "av01.0.12M.08", "acodec": "none", "filesize": 200_000_000,
     "tbr": 15000.0, "dynamic_range": "HDR"},
    {"format_id": "140", "ext": "m4a", "height": None, "fps": None,
     "vcodec": "none", "acodec": "mp4a.40.2", "filesize": 5_500_000,
     "tbr": 128.0, "dynamic_range": None},
    {"format_id": "251", "ext": "webm", "height": None, "fps": None,
     "vcodec": "none", "acodec": "opus", "filesize": 4_000_000,
     "tbr": 130.0, "dynamic_range": None},
    {"format_id": "18", "ext": "mp4", "height": 360, "fps": 25,
     "vcodec": "avc1.42001E", "acodec": "mp4a.40.2", "filesize": 6_000_000,
     "tbr": 600.0, "dynamic_range": "SDR"},
]

VIDEO_INFO = {
    "id": "dQw4w9WgXcQ",
    "title": "Never Gonna Give You Up",
    "channel": "Rick Astley",
    "uploader": "Rick Astley",
    "duration": 212,
    "duration_string": "3:32",
    "upload_date": "20091025",
    "view_count": 1_500_000_000,
    "like_count": 17_000_000,
    "availability": "public",
    "is_live": False,
    "webpage_url": VIDEO_URL,
    "thumbnail": "https://i.ytimg.com/vi/dQw4w9WgXcQ/maxres.jpg",
    "formats": FORMATS,
    "chapters": [{"title": "Intro", "start_time": 0, "end_time": 30}],
}

PLAYLIST_INFO = {
    "id": "PLbpi6ZahtOH6Blw3RGYpWkSByi_T7Rygb",
    "title": "Top Trending Videos of the Week",
    "channel": "YouTube",
    "uploader": "YouTube",
    "webpage_url": PLAYLIST_URL,
    "entries": [
        {
            "id": "aaaaaaaaaaa",
            "title": "First video",
            "duration": 95,
            "url": "https://www.youtube.com/watch?v=aaaaaaaaaaa",
            "thumbnails": [{"url": "https://i.ytimg.com/vi/aaaaaaaaaaa/hq.jpg"}],
        },
        {
            "id": "bbbbbbbbbbb",
            "title": "Second video",
            "duration": 212,
            "channel": "Some Channel",
            "url": "https://www.youtube.com/watch?v=bbbbbbbbbbb",
        },
    ],
}


# --------------------------------------------------------------------------- #
# recognising the links
# --------------------------------------------------------------------------- #


def test_matches_the_youtube_hosts():
    assert youtube.matches(VIDEO_URL)
    assert youtube.matches(SHORT_URL)
    assert youtube.matches("https://m.youtube.com/watch?v=dQw4w9WgXcQ")
    assert youtube.matches("https://music.youtube.com/watch?v=dQw4w9WgXcQ")
    assert youtube.matches("https://www.youtube-nocookie.com/embed/dQw4w9WgXcQ")
    assert youtube.matches("https://youtube.com/@BlenderOfficial")


def test_does_not_match_another_site():
    assert not youtube.matches("https://vimeo.com/12345")
    assert not youtube.matches("https://notyoutube.com/watch?v=dQw4w9WgXcQ")
    assert not youtube.matches("https://youtube.com.evil.test/watch?v=x")
    assert not youtube.matches("")
    assert not youtube.matches("not a url at all")


def test_the_video_id_is_found_in_every_form():
    for url in (
        VIDEO_URL,
        SHORT_URL,
        "https://www.youtube.com/shorts/dQw4w9WgXcQ",
        "https://www.youtube.com/live/dQw4w9WgXcQ",
        "https://www.youtube.com/embed/dQw4w9WgXcQ",
        "https://www.youtube.com/v/dQw4w9WgXcQ",
        "https://music.youtube.com/watch?v=dQw4w9WgXcQ",
        "https://www.youtube-nocookie.com/embed/dQw4w9WgXcQ",
    ):
        assert youtube.video_id(url) == "dQw4w9WgXcQ", url


def test_a_link_without_a_video_id_has_none():
    assert youtube.video_id("https://www.youtube.com/feed/subscriptions") is None
    assert youtube.video_id("https://www.youtube.com/watch?v=tooshort") is None
    assert youtube.video_id("https://vimeo.com/dQw4w9WgXcQ") is None


def test_the_playlist_and_the_channel_are_found():
    assert youtube.playlist_id(PLAYLIST_URL) == "PLbpi6ZahtOH6Blw3RGYpWkSByi_T7Rygb"
    assert youtube.playlist_id("https://www.youtube.com/watch?v=abc&list=PL123") == "PL123"
    assert youtube.playlist_id(VIDEO_URL) is None
    assert youtube.channel_id("https://www.youtube.com/@BlenderOfficial") == "/@BlenderOfficial"
    assert youtube.channel_id("https://www.youtube.com/channel/UC123") == "/channel/UC123"
    assert youtube.channel_id(VIDEO_URL) is None


def test_the_kind_of_a_link():
    assert youtube.kind_of(VIDEO_URL) == "video"
    assert youtube.kind_of(SHORT_URL) == "video"
    assert youtube.kind_of(PLAYLIST_URL) == "playlist"
    assert youtube.kind_of("https://www.youtube.com/@BlenderOfficial") == "channel"
    assert youtube.kind_of("https://www.youtube.com/feed/subscriptions") == "unknown"


# --------------------------------------------------------------------------- #
# the quality menu
# --------------------------------------------------------------------------- #


def test_the_quality_menu_names_the_codec_families():
    ladder = youtube.build_quality_ladder(FORMATS)
    by_id = {quality["id"]: quality for quality in ladder}

    assert by_id["v1080"]["families"] == ["H.264", "VP9"]
    assert by_id["v2160"]["families"] == ["VP9", "AV1"]
    assert by_id["v1440"]["families"] == ["VP9"]
    assert by_id["v720"]["families"] == ["H.264"]


def test_the_quality_menu_names_the_frame_rate_and_the_hdr():
    ladder = youtube.build_quality_ladder(FORMATS)
    by_id = {quality["id"]: quality for quality in ladder}

    assert by_id["v1080"]["label"] == "1080p60"
    assert by_id["v720"]["label"] == "720p"
    assert by_id["v2160"]["label"] == "2160p60 HDR"
    assert by_id["v2160"]["hdr"] is True
    assert by_id["v720"]["hdr"] is False


def test_the_quality_menu_keeps_the_shape_of_the_other_sources():
    ladder = youtube.build_quality_ladder(FORMATS)
    by_id = {quality["id"]: quality for quality in ladder}

    assert ladder[0]["id"] == "best"
    assert ladder[0]["selector"] == "youtube:best"
    assert by_id["v1080"]["selector"] == "youtube:v1080"
    assert by_id["v1080"]["kind"] == "merged"
    assert by_id["v1080"]["requires_merge"] is True
    assert by_id["audio_mp3"]["kind"] == "audio"
    assert by_id["audio_mp3"]["selector"] == "youtube:audio_mp3"
    assert by_id["audio_original"]["kind"] == "audio"
    assert by_id["audio_original"]["selector"] == "youtube:audio_original"


def test_the_quality_menu_carries_a_size_estimate():
    ladder = youtube.build_quality_ladder(FORMATS)
    by_id = {quality["id"]: quality for quality in ladder}

    # The biggest 1080p file plus the biggest audio track.
    assert by_id["v1080"]["size"] == 60_000_000 + 5_500_000
    assert by_id["audio_mp3"]["size"] == 5_500_000


def test_the_height_of_the_best_entry_is_the_highest_one():
    ladder = youtube.build_quality_ladder(FORMATS)
    assert ladder[0]["height"] == 2160


def test_an_empty_format_list_still_gives_a_menu():
    ladder = youtube.build_quality_ladder([])
    assert [quality["id"] for quality in ladder] == [
        "best",
        "audio_mp3",
        "audio_original",
    ]


# --------------------------------------------------------------------------- #
# the format selectors
# --------------------------------------------------------------------------- #


def test_the_codec_families_are_tried_in_order():
    chain = youtube.selector_chain("v1080")
    assert "avc1" in chain[0]
    assert "vp09" in chain[1]
    assert "av01" in chain[2]
    # The plain selectors close the list, so a video that only offers a
    # progressive file is still downloaded.
    assert chain[-1] == "bestvideo[height<=1080]+bestaudio"


def test_the_best_quality_asks_for_everything():
    assert youtube.selector_chain("best") == ["bestvideo+bestaudio/best"]


def test_the_audio_qualities_ask_for_the_audio_only():
    assert youtube.selector_chain("audio_mp3") == ["bestaudio/best"]
    assert youtube.selector_chain("audio_original") == ["bestaudio/best"]


def test_an_unknown_quality_falls_back_to_the_best():
    assert youtube.selector_chain("nonsense") == ["bestvideo+bestaudio/best"]


def test_the_sources_carry_their_own_selector():
    sources = youtube.resolve_sources(VIDEO_URL, "v1080")
    assert len(sources) == len(youtube.selector_chain("v1080"))
    assert sources[0]["url"] == VIDEO_URL
    assert sources[0]["selector"].startswith("bestvideo")
    assert sources[0]["host"] == "H.264 (MP4)"
    assert sources[1]["host"] == "VP9"


# --------------------------------------------------------------------------- #
# the analysis
# --------------------------------------------------------------------------- #


def test_probe_describes_a_video(monkeypatch):
    monkeypatch.setattr(youtube, "_extract", lambda url, flat=False: dict(VIDEO_INFO))
    result = youtube.probe(VIDEO_URL)

    assert result["kind"] == "video"
    assert result["extractor"] == "YouTube"
    assert result["title"] == "Never Gonna Give You Up"
    assert result["uploader"] == "Rick Astley"
    assert result["duration"] == 212
    assert result["is_live"] is False
    assert result["playlist_count"] == 0
    assert result["formats"]
    assert result["qualities"]
    assert result["youtube"]["video_id"] == "dQw4w9WgXcQ"
    assert result["youtube"]["view_count"] == 1_500_000_000
    assert result["youtube"]["upload_date"] == "20091025"
    assert result["youtube"]["chapters"][0]["title"] == "Intro"


def test_probe_describes_a_playlist(monkeypatch):
    monkeypatch.setattr(youtube, "_extract", lambda url, flat=False: dict(PLAYLIST_INFO))
    result = youtube.probe(PLAYLIST_URL)

    assert result["kind"] == "playlist"
    assert result["extractor"] == "YouTube"
    assert result["playlist_count"] == 2
    assert result["entries"][0]["url"] == "https://www.youtube.com/watch?v=aaaaaaaaaaa"
    assert result["entries"][0]["duration"] == 95
    assert result["entries"][0]["thumbnail"].endswith("hq.jpg")
    assert result["entries"][1]["uploader"] == "Some Channel"


def test_a_playlist_is_expanded_flat(monkeypatch):
    seen = {}

    def fake_extract(url, flat=False):
        seen["flat"] = flat
        return dict(PLAYLIST_INFO)

    monkeypatch.setattr(youtube, "_extract", fake_extract)
    youtube.probe(PLAYLIST_URL)
    assert seen["flat"] is True


def test_a_channel_is_read_from_its_uploads_tab(monkeypatch):
    """A channel link on its own answers with the tabs, not with the videos."""
    seen = {}

    def fake_extract(url, flat=False):
        seen["url"] = url
        return dict(PLAYLIST_INFO)

    monkeypatch.setattr(youtube, "_extract", fake_extract)
    result = youtube.probe("https://www.youtube.com/@BlenderOfficial")

    assert seen["url"] == "https://www.youtube.com/@BlenderOfficial/videos"
    assert result["kind"] == "playlist"
    assert result["playlist_count"] == 2


def test_the_uploads_tab_is_not_appended_twice():
    assert youtube.channel_videos_url("https://www.youtube.com/@BlenderOfficial") == (
        "https://www.youtube.com/@BlenderOfficial/videos"
    )
    assert youtube.channel_videos_url("https://www.youtube.com/@BlenderOfficial/videos") == (
        "https://www.youtube.com/@BlenderOfficial/videos"
    )
    assert youtube.channel_videos_url(
        "https://www.youtube.com/channel/UC123?view_as=subscriber"
    ) == "https://www.youtube.com/channel/UC123/videos"


def test_an_empty_channel_is_reported(monkeypatch):
    monkeypatch.setattr(
        youtube,
        "_extract",
        lambda url, flat=False: {"id": "UC123", "title": "Empty", "entries": []},
    )
    with pytest.raises(youtube.YouTubeError) as excinfo:
        youtube.probe("https://www.youtube.com/channel/UC123")
    assert "no videos" in str(excinfo.value)


def test_an_empty_playlist_is_reported(monkeypatch):
    monkeypatch.setattr(
        youtube,
        "_extract",
        lambda url, flat=False: {"id": "PL1", "title": "Empty", "entries": []},
    )
    with pytest.raises(youtube.YouTubeError) as excinfo:
        youtube.probe(PLAYLIST_URL)
    assert "empty" in str(excinfo.value).lower()


def test_a_link_that_is_neither_a_video_nor_a_playlist_is_reported():
    with pytest.raises(youtube.YouTubeError):
        youtube.probe("https://www.youtube.com/feed/subscriptions")


# --------------------------------------------------------------------------- #
# the errors
# --------------------------------------------------------------------------- #


def test_the_bot_check_is_explained():
    message = youtube.friendly_error(
        "ERROR: [youtube] abc: Sign in to confirm you're not a bot. Use --cookies"
    )
    assert "not a bot" in message
    assert "COOKIES_FILE" in message
    assert "COOKIES_FROM_BROWSER" in message


def test_the_other_failures_are_explained():
    assert "private" in youtube.friendly_error("ERROR: [youtube] abc: Private video").lower()
    assert "members" in youtube.friendly_error("ERROR: [youtube] abc: Join this channel").lower()
    assert "not available" in youtube.friendly_error("ERROR: [youtube] abc: Video unavailable").lower()
    assert "not a YouTube video" in youtube.friendly_error("Unsupported URL: abc")
    assert "quality" in youtube.friendly_error("ERROR: Requested format is not available").lower()


def test_an_unknown_error_is_passed_on():
    assert youtube.friendly_error("something else entirely") == "something else entirely"


def test_the_video_is_named_in_the_error(monkeypatch):
    monkeypatch.setattr(
        youtube,
        "oembed",
        lambda url, timeout=15: {"title": "Never Gonna Give You Up"},
    )
    error = youtube._extraction_error(VIDEO_URL, RuntimeError("Sign in to confirm you're not a bot"))
    assert "Never Gonna Give You Up" in str(error)


# --------------------------------------------------------------------------- #
# the metadata that does not need a session
# --------------------------------------------------------------------------- #


def test_oembed_reads_the_title_and_the_channel(monkeypatch):
    def fake_fetch(url, **kwargs):
        assert url.startswith("https://www.youtube.com/oembed?")
        payload = {"title": "Big Buck Bunny", "author_name": "Blender"}
        return 200, json.dumps(payload), {}

    monkeypatch.setattr(youtube.http, "fetch", fake_fetch)
    meta = youtube.oembed(VIDEO_URL)
    assert meta["title"] == "Big Buck Bunny"
    assert meta["author_name"] == "Blender"


def test_oembed_answers_with_nothing_when_the_page_is_gone(monkeypatch):
    monkeypatch.setattr(youtube.http, "fetch", lambda url, **kwargs: (404, "", {}))
    assert youtube.oembed(VIDEO_URL) is None


def test_oembed_answers_with_nothing_when_the_body_is_broken(monkeypatch):
    monkeypatch.setattr(youtube.http, "fetch", lambda url, **kwargs: (200, "not json", {}))
    assert youtube.oembed(VIDEO_URL) is None


# --------------------------------------------------------------------------- #
# the options
# --------------------------------------------------------------------------- #


def test_the_player_clients_are_only_set_when_they_are_asked_for(monkeypatch):
    monkeypatch.setattr(config, "YOUTUBE_CLIENTS", "")
    assert youtube.extractor_args() == {}

    monkeypatch.setattr(config, "YOUTUBE_CLIENTS", "tv, web_safari")
    assert youtube.extractor_args() == {
        "extractor_args": {"youtube": {"player_client": ["tv", "web_safari"]}}
    }


def test_the_sponsorblock_categories_come_from_the_configuration(monkeypatch):
    monkeypatch.setattr(config, "YOUTUBE_SPONSORBLOCK", "sponsor,intro")
    assert youtube.sponsorblock_categories() == ["sponsor", "intro"]

    monkeypatch.setattr(config, "YOUTUBE_SPONSORBLOCK", "off")
    assert youtube.sponsorblock_categories() == []

    monkeypatch.setattr(config, "YOUTUBE_SPONSORBLOCK", "")
    assert youtube.sponsorblock_categories() == []


# --------------------------------------------------------------------------- #
# the engine
# --------------------------------------------------------------------------- #


def test_analyze_uses_the_native_source(monkeypatch):
    called = {}

    def fake_probe(url):
        called["url"] = url
        return {"kind": "video", "title": "Never Gonna Give You Up", "qualities": []}

    monkeypatch.setattr(youtube, "probe", fake_probe)
    analysis = ytdlp_client.analyze(VIDEO_URL)
    assert called["url"] == VIDEO_URL
    assert analysis["title"] == "Never Gonna Give You Up"


def test_analyze_explains_a_youtube_failure(monkeypatch):
    def fake_probe(url):
        raise youtube.YouTubeError("YouTube asked this server to prove it is not a bot.")

    monkeypatch.setattr(youtube, "probe", fake_probe)
    with pytest.raises(youtube.YouTubeError) as excinfo:
        ytdlp_client.analyze(VIDEO_URL)
    assert "not a bot" in str(excinfo.value)


def test_analyze_falls_back_to_the_generic_engine(monkeypatch):
    """An unexpected failure must not cost the user the download."""
    def fake_probe(url):
        raise RuntimeError("something unexpected")

    class FakeYdl:
        def __init__(self, opts):
            self.opts = opts

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def extract_info(self, url, download=False):
            return {
                "id": "dQw4w9WgXcQ",
                "title": "Never Gonna Give You Up",
                "formats": FORMATS,
                "webpage_url": url,
            }

    monkeypatch.setattr(youtube, "probe", fake_probe)
    monkeypatch.setattr(
        ytdlp_client, "_yt_dlp", lambda: type("M", (), {"YoutubeDL": FakeYdl})
    )
    analysis = ytdlp_client.analyze(VIDEO_URL)
    assert analysis["kind"] == "video"
    assert analysis["title"] == "Never Gonna Give You Up"


def test_download_media_routes_a_youtube_selector(monkeypatch):
    seen = {}

    def fake_download(url, quality_id, **kwargs):
        seen["url"] = url
        seen["quality_id"] = quality_id
        return "downloaded"

    monkeypatch.setattr(ytdlp_client, "_download_youtube", fake_download)
    result = ytdlp_client.download_media(
        VIDEO_URL, outtmpl="/tmp/x.%(ext)s", selector="youtube:v1080"
    )
    assert result == "downloaded"
    assert seen == {"url": VIDEO_URL, "quality_id": "v1080"}


def test_the_codec_families_are_tried_one_after_the_other(tmp_path, monkeypatch):
    """The first family that delivers wins, the others are the fallback."""
    tried = []

    def fake_direct(url, *, outtmpl, selector, **kwargs):
        tried.append(selector)
        if len(tried) < 3:
            raise RuntimeError("format not available")
        target = tmp_path / "video.mp4"
        target.write_bytes(b"video" * 100)
        return target

    monkeypatch.setattr(ytdlp_client, "_download_direct", fake_direct)
    path = ytdlp_client._download_youtube(
        VIDEO_URL, "v1080", outtmpl=str(tmp_path / "video.mp4")
    )

    assert path.exists()
    assert len(tried) == 3
    assert "avc1" in tried[0]
    assert "vp09" in tried[1]
    assert "av01" in tried[2]


def test_a_youtube_failure_is_explained(tmp_path, monkeypatch):
    def fake_direct(url, *, outtmpl, selector, **kwargs):
        raise RuntimeError("Sign in to confirm you're not a bot")

    monkeypatch.setattr(ytdlp_client, "_download_direct", fake_direct)
    with pytest.raises(youtube.YouTubeError) as excinfo:
        ytdlp_client._download_youtube(
            VIDEO_URL, "v1080", outtmpl=str(tmp_path / "video.mp4")
        )
    assert "not a bot" in str(excinfo.value)


def test_the_sponsorblock_cut_is_a_post_processor(tmp_path, monkeypatch):
    captured = {}

    class FakeYdl:
        def __init__(self, opts):
            self.opts = opts
            captured["opts"] = opts

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def extract_info(self, url, download=True):
            target = tmp_path / "video.mp4"
            target.write_bytes(b"video" * 100)
            return {"filepath": str(target)}

    monkeypatch.setattr(ytdlp_client, "_yt_dlp", lambda: type("M", (), {"YoutubeDL": FakeYdl}))
    monkeypatch.setattr(config, "YOUTUBE_CLIENTS", "tv")
    monkeypatch.setattr(config, "YOUTUBE_SPONSORBLOCK", "sponsor")

    ytdlp_client._download_youtube(
        VIDEO_URL,
        "v1080",
        outtmpl=str(tmp_path / "video.mp4"),
        sponsorblock=True,
    )

    opts = captured["opts"]
    assert opts["extractor_args"] == {"youtube": {"player_client": ["tv"]}}
    assert {"key": "SponsorBlock", "categories": ["sponsor"]} in opts["postprocessors"]


def test_the_subtitle_language_is_used(tmp_path, monkeypatch):
    captured = {}

    class FakeYdl:
        def __init__(self, opts):
            self.opts = opts
            captured["opts"] = opts

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def extract_info(self, url, download=True):
            target = tmp_path / "video.mp4"
            target.write_bytes(b"video" * 100)
            return {"filepath": str(target)}

    monkeypatch.setattr(ytdlp_client, "_yt_dlp", lambda: type("M", (), {"YoutubeDL": FakeYdl}))
    ytdlp_client._download_direct(
        VIDEO_URL,
        outtmpl=str(tmp_path / "video.mp4"),
        selector="best",
        subtitles=True,
        subtitle_lang="de",
    )
    assert captured["opts"]["subtitleslangs"] == ["de.*", "de"]