"""Elsevier API 应可经注入的 GET 函数(WebVPN 出口)请求。"""

from vpnsci.sources import elsevier_api


class _Resp:
    status_code = 401
    text = ""

    def raise_for_status(self):
        pass


def test_fetch_fulltext_uses_injected_http_get():
    calls = []

    def fake_get(url, **kwargs):
        calls.append((url, kwargs["headers"]["X-ELS-APIKey"]))
        return _Resp()

    result = elsevier_api.fetch_fulltext("10.1016/x", api_key="k", http_get=fake_get)
    assert None is result
    assert [("https://api.elsevier.com/content/article/doi/10.1016/x", "k")] == calls


def test_fetch_fulltext_without_key_makes_no_request():
    def boom(url, **kwargs):
        raise AssertionError("should not be called")

    assert None is elsevier_api.fetch_fulltext("10.1016/x", api_key="", http_get=boom)


def test_fetch_fulltext_falls_back_to_direct_when_gateway_errors(monkeypatch):
    import requests
    direct_calls = []

    def broken_gateway(url, **kwargs):
        raise requests.ConnectionError("gateway down")

    def fake_direct(method, url, **kwargs):
        direct_calls.append(url)
        return _Resp()

    monkeypatch.setattr(elsevier_api, "request_with_retry", fake_direct)
    elsevier_api.fetch_fulltext("10.1016/x", api_key="k", http_get=broken_gateway)
    assert ["https://api.elsevier.com/content/article/doi/10.1016/x"] == direct_calls
