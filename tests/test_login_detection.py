"""登录完成检测回归测试：EnLink 登录页预下发会话 cookie 不能被误判为已登录。"""

import pytest

from vpnsci.auth import WebVPNAuth
from vpnsci.config import Config

BASE = "https://vpn.njupt.edu.cn:8443"
# EnLink 在未认证的登录页就会下发这两个 cookie
PRE_AUTH_COOKIES = [
    {"name": "GUESTSESSIONID", "domain": "vpn.njupt.edu.cn"},
    {"name": "ENSSESSIONID", "domain": "vpn.njupt.edu.cn"},
]


@pytest.fixture
def enlink_auth(tmp_path):
    cfg = Config(
        webvpn_base_url=BASE,
        output_dir=str(tmp_path / "papers"),
        cache_dir=str(tmp_path / "cache"),
        cookie_path=str(tmp_path / "cookies.json"),
        chrome_profile_dir=str(tmp_path / "profile"),
        carsi_cookie_dir=str(tmp_path / "carsi"),
    )
    return WebVPNAuth(cfg, mode="enlink")


@pytest.mark.parametrize("url", [
    f"{BASE}/enlink/sso/login",
    f"{BASE}/enlink/sso/login?redirect=%2F",
    f"{BASE}/login",
])
def test_enlink_login_page_with_session_cookie_is_not_success(enlink_auth, url):
    assert False is enlink_auth._check_login_success(url, PRE_AUTH_COOKIES)


def test_enlink_gateway_after_login_is_success(enlink_auth):
    url = f"{BASE}/enlink/#/client/app"
    assert True is enlink_auth._check_login_success(url, PRE_AUTH_COOKIES)


def test_enlink_external_cas_page_is_not_success(enlink_auth):
    url = "https://cas.njupt.edu.cn/cas/login?service=x"
    assert False is enlink_auth._check_login_success(url, PRE_AUTH_COOKIES)
