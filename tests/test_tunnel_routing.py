"""fetcher 在隧道启用/健康与否时的路由(不触网)。"""

import pytest

from vpnsci import fetcher as fm
from vpnsci.config import Config
from vpnsci.models import Paper

DOI = "10.1002/adma.202311515"
URL = "https://onlinelibrary.wiley.com/doi/10.1002/adma.202311515"


class _ReachedWebVPN(Exception):
    pass


def _fetcher(tmp_path, monkeypatch, healthy, enabled=True):
    cfg = Config(school="南京邮电大学", tunnel_enabled=enabled, output_dir=str(tmp_path / "p"),
                 cache_dir=str(tmp_path / "c"), cookie_path=str(tmp_path / "k.json"),
                 chrome_profile_dir=str(tmp_path / "cp"), carsi_cookie_dir=str(tmp_path / "cc"),
                 carsi_profile_dir=str(tmp_path / "cpp"))
    f = fm.PaperFetcher(cfg, interactive=False)
    f._tunnel_health._check = lambda p: healthy
    monkeypatch.setattr(f, "_try_open_access", lambda doi: None)
    monkeypatch.setattr(f, "_resolve_doi", lambda doi: URL)
    return f


def test_healthy_tunnel_takes_tunnel_path(tmp_path, monkeypatch):
    f = _fetcher(tmp_path, monkeypatch, healthy=True)
    seen = {}
    monkeypatch.setattr(f, "_fetch_via_tunnel", lambda d, u, p: seen.update(d=d, u=u) or p)
    monkeypatch.setattr(f, "_try_publisher_pdf", lambda *a: pytest.fail("WebVPN path used"))
    f.fetch(DOI, use_cache=False)
    assert {"d": DOI, "u": URL} == seen
    assert "socks5h://127.0.0.1:1088" == f._cf._proxy
    assert URL == f._gateway_url(URL)


@pytest.mark.parametrize("healthy,enabled", [(False, True), (True, False)])
def test_unhealthy_or_disabled_keeps_webvpn_path(tmp_path, monkeypatch, healthy, enabled):
    f = _fetcher(tmp_path, monkeypatch, healthy=healthy, enabled=enabled)
    monkeypatch.setattr(f, "_fetch_via_tunnel", lambda *a: pytest.fail("tunnel path used"))

    def webvpn(*a):
        raise _ReachedWebVPN  # 到达原 WebVPN 路径即停止, 不再触网

    monkeypatch.setattr(f, "_try_publisher_pdf", webvpn)
    with pytest.raises(_ReachedWebVPN):
        f.fetch(DOI, use_cache=False)
    assert "" == f._cf._proxy


def test_tunnel_path_order_and_metadata_reason(tmp_path, monkeypatch):
    f = _fetcher(tmp_path, monkeypatch, healthy=True)
    f._route_proxy = "socks5h://127.0.0.1:1088"
    order = []
    monkeypatch.setattr(f, "_tunnel_browser_pdf", lambda *a: order.append("browser"))
    monkeypatch.setattr(f, "_tunnel_requests_pdf", lambda *a: order.append("requests"))
    monkeypatch.setattr(f, "_tunnel_html", lambda u, p: order.append("html") or p)
    paper = f._fetch_via_tunnel(DOI, URL, Paper(doi=DOI))
    assert ["browser", "requests", "html"] == order
    assert "metadata_only" == paper.status
    assert "隧道" in paper.status_reason


def test_tunnel_browser_success_short_circuits(tmp_path, monkeypatch):
    f = _fetcher(tmp_path, monkeypatch, healthy=True)
    got = Paper(doi=DOI, full_text="x" * fm.MIN_FULLTEXT_LEN, source="tunnel_browser")
    monkeypatch.setattr(f, "_tunnel_browser_pdf", lambda *a: got)
    monkeypatch.setattr(f, "_tunnel_requests_pdf", lambda *a: pytest.fail("not needed"))
    paper = f._fetch_via_tunnel(DOI, URL, Paper(doi=DOI))
    assert ("ok", "tunnel_browser") == (paper.status, paper.source)


def test_tunnel_failure_with_dead_tunnel_falls_back_to_webvpn(tmp_path, monkeypatch):
    f = _fetcher(tmp_path, monkeypatch, healthy=True)
    probes = iter([True, False])  # 路由判定时健康, 失败后复探已断
    f._tunnel_health._check = lambda p: next(probes)
    monkeypatch.setattr(f, "_fetch_via_tunnel", lambda d, u, p: Paper(doi=d, status="metadata_only"))

    def webvpn(*a):
        raise _ReachedWebVPN

    monkeypatch.setattr(f, "_try_publisher_pdf", webvpn)
    with pytest.raises(_ReachedWebVPN):
        f.fetch(DOI, use_cache=False)
    assert "" == f._route_proxy


def test_tunnel_failure_with_live_tunnel_returns_reason(tmp_path, monkeypatch):
    f = _fetcher(tmp_path, monkeypatch, healthy=True)
    monkeypatch.setattr(f, "_fetch_via_tunnel", lambda d, u, p: Paper(doi=d, status="metadata_only"))
    monkeypatch.setattr(f, "_try_publisher_pdf", lambda *a: pytest.fail("WebVPN path used"))
    assert "metadata_only" == f.fetch(DOI, use_cache=False).status


def test_route_switch_closes_other_browser(tmp_path, monkeypatch):
    f = _fetcher(tmp_path, monkeypatch, healthy=True)
    closed = []
    monkeypatch.setattr(f._tunnel_browser, "close", lambda: closed.append("tunnel"))

    class _Auth:
        browser_context = object()

        def close(self):
            closed.append("webvpn")

    f._auth = _Auth()
    f._set_route("socks5h://127.0.0.1:1088")
    f._set_route("")
    assert ["webvpn", "tunnel"] == closed
