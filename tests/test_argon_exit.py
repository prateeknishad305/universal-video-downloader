"""Argon answers a datacenter address with 403; the flow retries through an exit."""
import json

from app.sources import raretoon_hosts as hosts
from app.sources import proxies

PAGE = 'x window.juicyData = {"data": {"routes": {"links": "/api/l"}, "token": "tok"}}; </script>'


def _install(monkeypatch, blocked_without_proxy=True):
    calls = []

    class FakeSession:
        def get(self, url, timeout=30, proxy=None, **kw):
            calls.append(("get", proxy))
            if proxy is None and blocked_without_proxy:
                return 403, "forbidden", {}
            return 200, PAGE, {}

        def post(self, url, json=None, headers=None, referer=None, timeout=30, proxy=None, **kw):
            calls.append(("post", proxy, headers))
            return 200, __import__("json").dumps(
                {"success": True, "qualities": [{"label": "720p", "link": "https://cdn/x.mp4", "size": "100 MB"}]}
            ), {}

    monkeypatch.setattr(hosts.http, "Session", FakeSession)
    return calls


def test_blocked_page_is_retried_through_an_exit(monkeypatch):
    calls = _install(monkeypatch)
    monkeypatch.setattr(proxies, "candidate_exits", lambda *a, **k: ["http://u:secret@1.2.3.4:80"])
    result = hosts.resolve_argon("https://argon.razorshell.space/downlead/abc")
    assert result.state == "ready"
    assert result.extra["proxy"] == "http://u:secret@1.2.3.4:80"
    post = [c for c in calls if c[0] == "post"][0]
    assert post[2]["X-Requested-With"] == "XMLHttpRequest"
    assert post[1] == "http://u:secret@1.2.3.4:80"


def test_direct_success_uses_no_exit(monkeypatch):
    _install(monkeypatch, blocked_without_proxy=False)
    monkeypatch.setattr(proxies, "candidate_exits", lambda *a, **k: (_ for _ in ()).throw(AssertionError))
    result = hosts.resolve_argon("https://argon.razorshell.space/downlead/abc")
    assert result.state == "ready" and result.extra["proxy"] is None


def test_still_blocked_reports_without_leaking_credentials(monkeypatch):
    class Always403:
        def get(self, *a, **k):
            return 403, "no", {}

    monkeypatch.setattr(hosts.http, "Session", Always403)
    monkeypatch.setattr(proxies, "candidate_exits", lambda *a, **k: ["http://u:secret@1.2.3.4:80"])
    result = hosts.resolve_argon("https://argon.razorshell.space/downlead/abc")
    assert result.state == "unknown" and "403" in result.detail
    assert "secret" not in result.detail


def test_download_retries_403_through_an_exit(monkeypatch, tmp_path):
    from app import config, ytdlp_client as yc

    monkeypatch.setattr(config, "PROXY", "")
    seen = []

    def fake_direct(url, **kw):
        seen.append(kw.get("proxy"))
        if kw.get("proxy") is None:
            raise RuntimeError("HTTP Error 403: Forbidden")
        return tmp_path / "ok.mp4"

    monkeypatch.setattr(yc, "_download_direct", fake_direct)
    monkeypatch.setattr(yc.proxies, "candidate_exits", lambda *a, **k: ["http://e:1"])
    path = yc._download_source_list(
        [{"host": "Argon", "url": "https://cdn/x.mp4", "state": "ready"}],
        outtmpl=str(tmp_path / "o.%(ext)s"), mode="video", subtitles=False,
        on_progress=None, on_log=None, should_cancel=None,
    )
    assert path.name == "ok.mp4" and seen == [None, "http://e:1"]
