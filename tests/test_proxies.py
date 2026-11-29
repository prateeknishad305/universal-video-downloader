"""Tests for the live proxy pool."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.sources import proxies  # noqa: E402


def test_a_plain_exit_line_becomes_a_proxy_url():
    assert (
        proxies.normalize_proxy("1.2.3.4:8080:user:pass")
        == "http://user:pass@1.2.3.4:8080"
    )


def test_the_credentials_are_url_encoded():
    line = proxies.normalize_proxy("1.2.3.4:8080:us er:pa/ss")

    assert line == "http://us%20er:pa%2Fss@1.2.3.4:8080"


def test_a_line_with_a_scheme_keeps_it():
    assert proxies.normalize_proxy("https://user:pass@1.2.3.4:8080") == (
        "https://user:pass@1.2.3.4:8080"
    )


def test_a_proxy_without_credentials_is_kept():
    assert proxies.normalize_proxy("1.2.3.4:8080") == "http://1.2.3.4:8080"


def test_comments_and_empty_lines_are_skipped():
    assert proxies.normalize_proxy("# a comment") is None
    assert proxies.normalize_proxy("") is None


def test_the_pool_skips_the_broken_lines():
    pool = proxies.parse_pool(
        "\n".join(
            [
                "# list",
                "1.2.3.4:8080:user:pass",
                "",
                "not a proxy",
                "5.6.7.8:8080:user:pass",
            ]
        )
    )

    assert pool == [
        "http://user:pass@1.2.3.4:8080",
        "http://user:pass@5.6.7.8:8080",
    ]


def test_a_blocked_answer_is_recognised():
    assert proxies.blocked(403, "")
    assert proxies.blocked(200, "Just a moment...")
    assert proxies.blocked(200, "Checking your browser before accessing")
    assert not proxies.blocked(200, "<html><body>episode</body></html>")
    assert not proxies.blocked(200, "")


def test_the_fetch_falls_back_to_an_exit(monkeypatch):
    from app.sources import http as http_client

    calls = []

    def fake_fetch(url, **kwargs):
        calls.append(kwargs.get("proxy"))
        if not kwargs.get("proxy"):
            return 403, "Just a moment...", {}
        return 200, "<html>episode</html>", {}

    monkeypatch.setattr(http_client, "fetch", fake_fetch)
    monkeypatch.setattr(proxies, "working_proxy", lambda url, timeout=12: "http://u:p@1.2.3.4:8080")

    status, body, _ = proxies.fetch_with_exit("https://example.com/episode")

    assert status == 200
    assert "episode" in body
    assert calls == [None, "http://u:p@1.2.3.4:8080"]


def test_a_good_answer_is_not_fetched_twice(monkeypatch):
    from app.sources import http as http_client

    calls = []

    def fake_fetch(url, **kwargs):
        calls.append(kwargs.get("proxy"))
        return 200, "<html>episode</html>", {}

    monkeypatch.setattr(http_client, "fetch", fake_fetch)
    monkeypatch.setattr(proxies, "working_proxy", lambda url, timeout=12: "http://u:p@1.2.3.4:8080")

    status, body, _ = proxies.fetch_with_exit("https://example.com/episode")

    assert status == 200
    assert calls == [None]


def test_without_an_exit_the_blocked_answer_is_kept(monkeypatch):
    from app.sources import http as http_client

    def fake_fetch(url, **kwargs):
        return 403, "blocked", {}

    monkeypatch.setattr(http_client, "fetch", fake_fetch)
    monkeypatch.setattr(proxies, "working_proxy", lambda url, timeout=12: None)

    status, body, _ = proxies.fetch_with_exit("https://example.com/episode")

    assert status == 403
    assert body == "blocked"


def test_the_pool_is_empty_when_the_feature_is_off(monkeypatch):
    monkeypatch.setattr("app.config.PROXY_FETCH_URL", "")

    assert proxies.fetch_pool(force=True) == []
    assert proxies.working_proxy("https://example.com") is None


def test_a_json_feed_is_read():
    payload = (
        '{"count": 2, "proxies": ['
        '{"endpoint": "http://1.2.3.4:8080"},'
        '{"proxy_url": "socks5://user:pass@5.6.7.8:1080"}]}'
    )

    assert proxies.parse_pool(payload) == [
        "http://1.2.3.4:8080",
        "socks5h://user:pass@5.6.7.8:1080",
    ]


def test_the_feed_can_need_a_token(monkeypatch):
    from app.sources import http as http_client

    seen = {}

    def fake_fetch(url, **kwargs):
        seen[url] = kwargs.get("headers")
        return 200, "1.2.3.4:8080:user:pass", {}

    monkeypatch.setattr(http_client, "fetch", fake_fetch)
    monkeypatch.setattr("app.config.PROXY_FETCH_URL", "https://feeds.example/live.txt")
    monkeypatch.setattr("app.config.PROXY_FETCH_TOKEN", "secret")

    pool = proxies.fetch_pool(force=True)

    assert pool == ["http://user:pass@1.2.3.4:8080"]
    assert seen["https://feeds.example/live.txt"]["Authorization"] == "Bearer secret"


def test_several_feeds_are_read(monkeypatch):
    from app.sources import http as http_client

    answers = {
        "https://feeds.example/one.txt": "1.2.3.4:8080:user:pass",
        "https://feeds.example/two.txt": "5.6.7.8:8080:user:pass",
    }

    def fake_fetch(url, **kwargs):
        return 200, answers.get(url, ""), {}

    monkeypatch.setattr(http_client, "fetch", fake_fetch)
    monkeypatch.setattr(
        "app.config.PROXY_FETCH_URL",
        "https://feeds.example/one.txt, https://feeds.example/two.txt",
    )

    pool = proxies.fetch_pool(force=True)

    assert pool == [
        "http://user:pass@1.2.3.4:8080",
        "http://user:pass@5.6.7.8:8080",
    ]


def test_the_credentials_never_show_up_in_the_log(monkeypatch):
    import logging

    records = []

    class Handler(logging.Handler):
        def emit(self, record):
            records.append(record.getMessage())

    logger = logging.getLogger("app.sources.proxies")
    handler = Handler()
    previous_level = logger.level
    logger.setLevel(logging.INFO)
    logger.addHandler(handler)
    try:
        logger.info("the exit %s reaches the host", proxies._safe("http://user:pass@1.2.3.4:8080"))
    finally:
        logger.removeHandler(handler)
        logger.setLevel(previous_level)

    assert records
    assert "pass" not in records[0]
    assert "1.2.3.4" in records[0]


def test_encoded_credentials_are_not_encoded_twice():
    """A feed that hands over a URL carries the credentials percent-encoded.

    Encoding them a second time would hand the proxy a different password
    than the one it knows, and it answers 407.
    """
    line = proxies.normalize_proxy("http://us%3D%3D:pa%3D%3D@1.2.3.4:8080")

    assert line == "http://us%3D%3D:pa%3D%3D@1.2.3.4:8080"


def test_the_pool_line_of_a_feed_is_read_as_it_is():
    """The pool feed of the fetcher answers with raw credentials."""
    assert proxies.normalize_proxy("1.2.3.4:8080:us==:pa==") == (
        "http://us%3D%3D:pa%3D%3D@1.2.3.4:8080"
    )


def test_a_password_with_a_colon_is_kept_whole():
    assert proxies.normalize_proxy("1.2.3.4:8080:user:pa:ss") == (
        "http://user:pa%3Ass@1.2.3.4:8080"
    )
