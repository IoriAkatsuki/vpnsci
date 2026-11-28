"""隧道规则解析、健康缓存与路由判定(不触网)。"""

import base64
import json

import pytest
import requests

from vpnsci import tunnel
from vpnsci.config import Config
from vpnsci.tunnel import HealthCache, TunnelError, parse_rules, parse_server

FAKE_TOKEN = "00000000-1111-2222-3333-444444444444"
SERVER = "vpn.example.edu.cn:8443||218.0.0.2:8443||443"


def _rules(**over):
    data = {"token": FAKE_TOKEN, "server": SERVER, "spa_status": False,
            "gateway_list": [{"ip": SERVER, "dns": "10.10.240.10", "internalDNSResolveStatus": "true"}]}
    data.update(over)
    return data


def test_parse_server_full():
    assert [("vpn.example.edu.cn", 8443), ("218.0.0.2", 8443), ("218.0.0.2", 443)] == parse_server(SERVER)


@pytest.mark.parametrize("raw", ["", "||", "443"])
def test_parse_server_empty_or_bare_port(raw):
    assert [] == parse_server(raw)


def test_parse_server_bad_port_defaults_443():
    assert [("gw", 443)] == parse_server("gw:abc")


def test_parse_rules_uses_gateway_list_and_dns():
    r = parse_rules(_rules(), "student")
    assert ("vpn.example.edu.cn", 8443, "10.10.240.10", "student") == (r.host, r.port, r.dns, r.user)
    assert FAKE_TOKEN == r.token
    assert FAKE_TOKEN not in repr(r)


def test_parse_rules_lowercase_dns_key_and_disabled_dns():
    gw = {"ip": SERVER, "dns": "10.1.1.1", "internalDnsResolveStatus": "true"}
    assert "10.1.1.1" == parse_rules(_rules(gateway_list=[gw]), "u").dns
    gw_off = {"ip": SERVER, "dns": "10.1.1.1", "internalDNSResolveStatus": "false"}
    assert "" == parse_rules(_rules(gateway_list=[gw_off]), "u").dns


def test_parse_rules_falls_back_to_server_field():
    r = parse_rules(_rules(gateway_list=[]), "u")
    assert ("vpn.example.edu.cn", 8443, "") == (r.host, r.port, r.dns)


@pytest.mark.parametrize("over", [{"token": ""}, {"token": None}, {"spa_status": True},
                                  {"gateway_list": [], "server": ""}, {"token": "x" * 300}])
def test_parse_rules_errors(over):
    with pytest.raises(TunnelError) as e:
        parse_rules(_rules(**over), "u")
    assert FAKE_TOKEN not in str(e.value)


def test_parse_rules_needs_user():
    with pytest.raises(TunnelError):
        parse_rules(_rules(), "")


def _session_with_client_info(payload):
    s = requests.Session()
    raw = base64.b64encode(json.dumps(payload).encode()).decode().rstrip("=")
    s.cookies.set("clientInfo", raw)
    return s


def test_client_identity_ok():
    s = _session_with_client_info({"userId": "abc", "username": "B1"})
    assert ("abc", "B1") == tunnel.client_identity(s)


@pytest.mark.parametrize("payload", [{"userId": "abc"}, {"username": "B1"}])
def test_client_identity_missing_fields(payload):
    with pytest.raises(TunnelError):
        tunnel.client_identity(_session_with_client_info(payload))


def test_client_identity_missing_or_garbage_cookie():
    with pytest.raises(TunnelError):
        tunnel.client_identity(requests.Session())
    s = requests.Session()
    s.cookies.set("clientInfo", "!!!not-base64")
    with pytest.raises(TunnelError):
        tunnel.client_identity(s)


def test_fetch_rules_refuses_proxy_mode():
    class _Auth:
        config = Config(proxy_url="socks5://127.0.0.1:1080")
    with pytest.raises(TunnelError):
        tunnel.fetch_rules(_Auth())


def test_browser_proxy_strips_h():
    assert "socks5://127.0.0.1:1088" == tunnel.browser_proxy("socks5h://127.0.0.1:1088")
    assert "http://127.0.0.1:1088" == tunnel.browser_proxy("http://127.0.0.1:1088")


class _Clock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now


def test_health_cache_ttl():
    calls, clock = [], _Clock()
    cache = HealthCache(check=lambda p: calls.append(p) or True, clock=clock, ttl=60)
    assert cache.healthy("p") and cache.healthy("p")
    assert 1 == len(calls)
    clock.now = 61
    cache.healthy("p")
    assert 2 == len(calls)
    cache.invalidate()
    cache.healthy("p")
    assert 3 == len(calls)


def test_active_proxy_routing():
    healthy = HealthCache(check=lambda p: True)
    sick = HealthCache(check=lambda p: False)
    assert "" == tunnel.active_proxy(Config(tunnel_enabled=False), healthy)
    assert "socks5h://127.0.0.1:1088" == tunnel.active_proxy(Config(tunnel_enabled=True), healthy)
    assert "" == tunnel.active_proxy(Config(tunnel_enabled=True), sick)


def test_active_proxy_disabled_never_probes():
    calls = []
    tunnel.active_proxy(Config(tunnel_enabled=False), HealthCache(check=lambda p: calls.append(p)))
    assert [] == calls


def _status(code):
    r = requests.Response()
    r.status_code = code
    return r


def test_probe_retries_then_succeeds(monkeypatch):
    seq = iter([requests.ConnectionError("x"), _status(302)])

    def fake_get(url, **kw):
        item = next(seq)
        if isinstance(item, Exception):
            raise item
        return item

    monkeypatch.setattr(tunnel.requests, "get", fake_get)
    assert True is tunnel.probe("socks5h://127.0.0.1:1088")


def test_probe_fails_on_errors_and_5xx(monkeypatch):
    monkeypatch.setattr(tunnel.requests, "get", lambda url, **kw: _status(502))
    assert False is tunnel.probe("socks5h://127.0.0.1:1088")

    def boom(url, **kw):
        raise requests.ConnectionError("down")
    monkeypatch.setattr(tunnel.requests, "get", boom)
    assert False is tunnel.probe("socks5h://127.0.0.1:1088")
