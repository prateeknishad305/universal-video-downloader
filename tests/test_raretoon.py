"""Tests for the Rare Toons India source (rareanimes.foo).

The tests never touch the network: the WordPress REST API and the host
resolvers are replaced with deterministic stubs.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.sources import raretoon, raretoon_hosts  # noqa: E402

POST = {
    "id": 42,
    "slug": "black-clover-episodes-hindi-subbed-download-hd",
    "title": {"rendered": "Black Clover Episodes Hindi Subbed Download HD"},
    "link": "https://www.rareanimes.foo/black-clover-episodes-hindi-subbed-download-hd/",
    "content": {
        "rendered": """
        <p><img src="https://www.rareanimes.foo/wp-content/uploads/cover.jpg" /></p>
        <p>Full Name: Black Clover</p>
        <p>Season: 01</p>
        <p>Episodes: 24</p>
        <p>Network: TV Tokyo</p>
        <p>Year: 2018</p>
        <p>Language: Hindi</p>
        <p>Quality: HD</p>
        <p>Synopsis: A young witch grows up.</p>
        <p>Episode 1 - The Beginning</p>
        <p>Hindi Sub - <a href="https://hubcloud.mov/drive/abc123">WatchMultiQuality</a>
        <a href="https://pixeldrain.com/u/abc123">WatchNow</a></p>
        <p>Episode 2 - The Journey</p>
        <p>Hindi Sub - <a href="https://hubcloud.mov/drive/def456">WatchMultiQuality</a></p>
        """
    },
}


@pytest.fixture()
def series(monkeypatch):
    monkeypatch.setattr(raretoon, "fetch_post", lambda slug, timeout=45: dict(POST))
    return raretoon.load_series("black-clover-episodes-hindi-subbed-download-hd")


# --------------------------------------------------------------------------- #
# URL helpers
# --------------------------------------------------------------------------- #


def test_matches_only_raretoon_pages():
    assert raretoon.matches("https://www.rareanimes.foo/black-clover/")
    assert not raretoon.matches("https://www.youtube.com/watch?v=abc")


def test_slug_and_episode_round_trip():
    url = raretoon.episode_url("my-series", 12, "Hindi Sub")
    assert raretoon.slug_from_url(url) == "my-series"
    assert raretoon.episode_from_url(url) == ("my-series", 12)
    assert raretoon.variant_from_url(url) == "Hindi Sub"


# --------------------------------------------------------------------------- #
# parsing
# --------------------------------------------------------------------------- #


def test_parse_post_reads_info_and_episodes(series):
    assert series["title"].startswith("Black Clover")
    assert series["type"] == "series"
    assert series["info"]["season"] == "01"
    assert series["info"]["full_name"] == "Black Clover"
    assert series["counts"]["episodes"] == 2
    assert series["counts"]["links"] == 3


def test_episode_links_carry_their_host(series):
    first = series["episodes"][0]
    hosts = {link["host"] for link in first["variants"][0]["links"]}
    assert hosts == {"hubcloud", "pixeldrain"}


def test_series_entries_build_virtual_episode_urls(series):
    entries = raretoon._series_entries(series)
    assert len(entries) == 2
    assert entries[0]["url"].startswith("https://www.rareanimes.foo/")
    assert "/episode/1/" in entries[0]["url"]
    assert entries[0]["episode"] == 1


# --------------------------------------------------------------------------- #
# catalogue search
# --------------------------------------------------------------------------- #


def test_search_lists_matching_series(monkeypatch):
    captured = {}

    def fake_fetch(url, timeout=45):
        captured["url"] = url
        body = (
            '[{"id": 7, "slug": "one-piece", "title": {"rendered": "One Piece"}, '
            '"link": "https://www.rareanimes.foo/one-piece/", "content": {"rendered": '
            '"<p><img src=\\"cover.jpg\\"></p><p>Episode 1</p>"}}]'
        )
        return 200, body, {}

    monkeypatch.setattr(raretoon.http, "fetch", fake_fetch)
    payload = raretoon.search("one piece")

    assert "search=one%20piece" in captured["url"]
    assert payload["count"] == 1
    assert payload["results"][0]["title"] == "One Piece"
    assert payload["results"][0]["thumbnail"] == "cover.jpg"


def test_search_without_a_term_returns_nothing():
    payload = raretoon.search("   ")
    assert payload["count"] == 0
    assert payload["results"] == []


# --------------------------------------------------------------------------- #
# host classification
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "url,expected",
    [
        ("https://hubcloud.mov/drive/abc", "hubcloud"),
        ("https://hubcloud.ist/drive/abc", "hubcloud"),
        ("https://pixeldrain.com/u/abc", "pixeldrain"),
        ("https://argon.razorshell.space/downlead/abc", "argon"),
        ("https://gofile.io/d/abc", "gofile"),
        ("https://mega.nz/file/abc#key", "mega"),
        ("https://example.com/file.mp4", "direct"),
        ("https://www.youtube.com/watch?v=abc", "external"),
    ],
)
def test_classify(url, expected):
    assert raretoon_hosts.classify(url)["id"] == expected


# --------------------------------------------------------------------------- #
# resolution
# --------------------------------------------------------------------------- #


def test_resolve_sources_prefers_the_requested_host(monkeypatch, series):
    def fake_resolve(url, timeout=45):
        host = "hubcloud" if "hubcloud" in url else "pixeldrain"
        return raretoon_hosts.HostResult(
            url=f"https://cdn.example/{host}.mp4",
            state="ready",
            detail="ok",
            file_name=f"{host}.mp4",
            size=1024,
            kind="direct",
        )

    monkeypatch.setattr(raretoon_hosts, "resolve", fake_resolve)
    monkeypatch.setattr(raretoon, "load_series", lambda slug, timeout=45: series)

    url = raretoon.episode_url("black-clover-episodes-hindi-subbed-download-hd", 1, "Hindi Sub")
    candidates = raretoon.resolve_sources(url, "hindi-sub:hubcloud")

    assert candidates, "at least one candidate must be returned"
    assert candidates[0]["url"].endswith("hubcloud.mp4")
    assert candidates[0]["state"] == "ready"


def test_resolve_sources_falls_back_to_another_host(monkeypatch, series):
    def fake_resolve(url, timeout=45):
        if "hubcloud" in url:
            return raretoon_hosts.HostResult(
                url="", state="missing", detail="the file does not exist", kind="direct"
            )
        return raretoon_hosts.HostResult(
            url="https://cdn.example/pixeldrain.mp4",
            state="ready",
            detail="ok",
            size=2048,
            kind="direct",
        )

    monkeypatch.setattr(raretoon_hosts, "resolve", fake_resolve)
    monkeypatch.setattr(raretoon, "load_series", lambda slug, timeout=45: series)

    url = raretoon.episode_url("black-clover-episodes-hindi-subbed-download-hd", 1, "Hindi Sub")
    candidates = raretoon.resolve_sources(url, "hindi-sub:hubcloud")

    states = {candidate["host"]: candidate["state"] for candidate in candidates}
    assert states.get("HubCloud") == "missing"
    assert any(candidate["url"] for candidate in candidates)


def test_rotated_host_domains_are_still_recognised():
    from app.sources import raretoon_hosts as h

    assert h.classify("https://hubcloud.foo/drive/abc123")["id"] == "hubcloud"
    assert h.classify("https://hubcloud.foo/drive/abc123")["file_id"] == "abc123"
    assert h.classify("https://argon.newdomain.xyz/downlead/zz9")["id"] == "argon"
    assert h.classify("https://pixeldrain.net/u/abc")["id"] == "pixeldrain"
    assert h.classify("https://hubcloud.foo/other")["id"] == "external"


def test_hubcloud_handler_on_a_new_domain_is_found():
    from app.sources import raretoon_hosts as h

    page = '<a href="https://newhandler.example/hubcloud.php?host=hubcloud&amp;id=abc&amp;token=t">go</a>'
    match = h._HUB_HANDLER_RE.search(page)
    assert match and match.group(0).startswith("https://newhandler.example/hubcloud.php?")
    old = 'x https://gamerxyt.com/hubcloud.php?host=hubcloud&id=1 y'
    assert h._HUB_HANDLER_RE.search(old)
