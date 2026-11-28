"""CF 挑战识别与 FlareSolverr 交接逻辑(不触网)。"""

import requests

from vpnsci import cf_bypass
from vpnsci.cf_bypass import CFBypass, looks_like_cf_challenge


def _resp(status, text="", ct="text/html"):
    r = requests.Response()
    r.status_code = status
    r._content = text.encode()
    r.headers["content-type"] = ct
    return r


CF_PAGE = "<html><title>Just a moment...</title><script src='/cdn-cgi/challenge-platform/x'></script>"


def test_challenge_detected():
    assert True is looks_like_cf_challenge(_resp(403, CF_PAGE))


def test_plain_403_is_not_challenge():
    assert False is looks_like_cf_challenge(_resp(403, "<html>Forbidden</html>"))


def test_pdf_200_is_not_challenge():
    assert False is looks_like_cf_challenge(_resp(200, "%PDF-1.7", "application/pdf"))


class _FakeClient:
    def __init__(self, solution):
        self.solution = solution
        self.calls = []
        self.proxies = []

    def is_available(self):
        return True

    def solve(self, url, proxy=""):
        self.calls.append(url)
        self.proxies.append(proxy)
        return self.solution


def _bypass(monkeypatch, first, solution):
    monkeypatch.setattr(cf_bypass, "request_with_retry", lambda method, url, **kw: first)
    b = CFBypass("http://127.0.0.1:8191/v1")
    b._client = _FakeClient(solution)
    return b


def test_non_challenge_response_returned_without_solving(monkeypatch):
    ok = _resp(200, "%PDF-1.7", "application/pdf")
    b = _bypass(monkeypatch, ok, None)
    assert ok is b.get("https://pubs.acs.org/doi/pdf/x")
    assert [] == b._client.calls


def test_challenge_solved_then_retried_with_clearance(monkeypatch):
    sol = {"user_agent": "UA/1", "cookies": [{"name": "cf_clearance", "value": "v", "domain": ".acs.org"}]}
    b = _bypass(monkeypatch, _resp(403, CF_PAGE), sol)
    seen = {}

    def fake_get(self, url, **kw):
        seen["ua"] = self.headers["User-Agent"]
        seen["cookie"] = self.cookies.get("cf_clearance")
        return _resp(200, "%PDF-1.7", "application/pdf")

    monkeypatch.setattr(requests.Session, "get", fake_get)
    resp = b.get("https://pubs.acs.org/doi/pdf/x", landing_url="https://pubs.acs.org/doi/x")
    assert 200 == resp.status_code
    assert ["https://pubs.acs.org/doi/x"] == b._client.calls
    assert {"ua": "UA/1", "cookie": "v"} == seen


def test_failed_solve_returns_original_challenge(monkeypatch):
    challenge = _resp(403, CF_PAGE)
    b = _bypass(monkeypatch, challenge, None)
    assert challenge is b.get("https://pubs.acs.org/doi/pdf/x")


def test_is_available_checks_root_not_v1(monkeypatch):
    from vpnsci.flaresolverr import FlareSolverrClient
    seen = []

    def fake_get(url, timeout):
        seen.append(url)
        return _resp(200)

    monkeypatch.setattr(requests, "get", fake_get)
    assert True is FlareSolverrClient("http://127.0.0.1:8191/v1").is_available()
    assert ["http://127.0.0.1:8191"] == seen


def test_tunnel_proxy_reaches_requests_and_flaresolverr(monkeypatch):
    sol = {"user_agent": "UA/1", "cookies": []}
    seen = {}

    def first(method, url, **kw):
        seen["first"] = kw.get("proxies")
        return _resp(403, CF_PAGE)

    def fake_get(self, url, **kw):
        seen["retry"] = self.proxies.get("https")
        return _resp(200, "%PDF-1.7", "application/pdf")

    monkeypatch.setattr(cf_bypass, "request_with_retry", first)
    monkeypatch.setattr(requests.Session, "get", fake_get)
    b = CFBypass("http://127.0.0.1:8191/v1")
    b._client = _FakeClient(sol)
    b.set_proxy("socks5h://127.0.0.1:1088")
    assert 200 == b.get("https://pubs.acs.org/doi/pdf/x").status_code
    assert {"http": "socks5h://127.0.0.1:1088", "https": "socks5h://127.0.0.1:1088"} == seen["first"]
    assert "socks5h://127.0.0.1:1088" == seen["retry"]
    # FlareSolverr 的 Chromium 不认 socks5h
    assert ["socks5://127.0.0.1:1088"] == b._client.proxies


def test_proxy_change_drops_cached_clearance():
    b = CFBypass("http://127.0.0.1:8191/v1")
    b._sessions["pubs.acs.org"] = (requests.Session(), 0.0)
    b.set_proxy("socks5h://127.0.0.1:1088")
    assert {} == b._sessions


def test_no_proxy_by_default(monkeypatch):
    seen = {}

    def first(method, url, **kw):
        seen["proxies"] = kw.get("proxies")
        return _resp(200, "%PDF-1.7", "application/pdf")

    monkeypatch.setattr(cf_bypass, "request_with_retry", first)
    CFBypass("http://127.0.0.1:8191/v1").get("https://pubs.acs.org/doi/pdf/x")
    assert None is seen["proxies"]
