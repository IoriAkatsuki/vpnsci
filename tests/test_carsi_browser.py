"""CARSI 浏览器路径的纯逻辑部分(不启动浏览器)。"""

import base64
import json

import pytest

from vpnsci import carsi_browser
from vpnsci.carsi_browser import CarsiBrowser, site_for, sso_step
from vpnsci.cookie_store import merge_saved_cookies
from vpnsci.config import Config

WILEY = carsi_browser.SITES["wiley"]
IDP_HOST = "idp.njupt.edu.cn"


@pytest.mark.parametrize("url", [
    "https://onlinelibrary.wiley.com/doi/10.1002/cta.4100",
    "https://advanced.onlinelibrary.wiley.com/doi/10.1002/adma.202311515",
])
def test_site_for_wiley(url):
    assert "wiley" == site_for(url)


@pytest.mark.parametrize("url", [
    "https://ieeexplore.ieee.org/document/1/",
    "https://www.sciencedirect.com/science/article/pii/S1",
    "https://notwiley.com.evil.org/x",
])
def test_site_for_unsupported(url):
    assert None is site_for(url)


class _FakeLocator:
    def __init__(self, n):
        self.n = n

    def count(self):
        return self.n


class _FakePage:
    def __init__(self, url, title="", password_inputs=0):
        self.url = url
        self._title = title
        self._pw = password_inputs
        self.evaluated = []

    def title(self):
        return self._title

    def locator(self, selector):
        return _FakeLocator(self._pw)

    def evaluate(self, js, arg=None):
        self.evaluated.append(js)
        return True


def test_sso_step_done_on_article_page():
    page = _FakePage("https://advanced.onlinelibrary.wiley.com/doi/10.1002/adma.1", "NIR-II dyes")
    assert "done" == sso_step(page, WILEY, IDP_HOST)


@pytest.mark.parametrize("url,title", [
    ("https://onlinelibrary.wiley.com/action/ssostart?idp=x", "Institutional Login"),
    ("https://onlinelibrary.wiley.com/doi/10.1002/x", "请稍候…"),
    ("https://onlinelibrary.wiley.com/doi/10.1002/x", "Just a moment..."),
])
def test_sso_step_pending_during_flow_or_challenge(url, title):
    assert "pending" == sso_step(_FakePage(url, title), WILEY, IDP_HOST)


def test_sso_step_accepts_consent_on_idp():
    page = _FakePage("https://idp.njupt.edu.cn/idp/profile/SAML2/POST/SSO?execution=e1s3", "声明")
    assert "pending" == sso_step(page, WILEY, IDP_HOST)
    assert [carsi_browser.CONSENT_JS] == page.evaluated


def test_sso_step_login_when_password_form():
    page = _FakePage("https://i.njupt.edu.cn/user-login/user/login?service=x", "统一身份认证", 1)
    assert "login" == sso_step(page, WILEY, IDP_HOST)


def test_merge_saved_cookies_replaces_same_key_and_keeps_others(tmp_path):
    path = tmp_path / "cookies.json"
    path.write_text(json.dumps([
        {"name": "tgc", "value": "old", "domain": "i.njupt.edu.cn", "path": "/", "expires": 1},
        {"name": "ENSSESSIONID", "value": "vpn", "domain": "vpn.njupt.edu.cn", "path": "/", "expires": 0},
    ]))
    fresh = [
        {"name": "tgc", "value": "new", "domain": "i.njupt.edu.cn", "path": "/", "expires": -1},
        {"name": "cf_clearance", "value": "x", "domain": ".wiley.com", "path": "/", "expires": 9},
    ]
    assert 1 == merge_saved_cookies(str(path), fresh, "njupt.edu.cn")
    saved = {(c["name"], c["value"], c["expires"]) for c in json.loads(path.read_text())}
    assert {("ENSSESSIONID", "vpn", 0), ("tgc", "new", 0)} == saved


class _PdfPage:
    def __init__(self, result):
        self.result = result

    def evaluate(self, js, arg=None):
        return self.result


def _browser(tmp_path):
    return CarsiBrowser(Config(carsi_idp_entity_id="https://idp.njupt.edu.cn/idp/shibboleth",
                               output_dir=str(tmp_path), cache_dir=str(tmp_path),
                               cookie_path=str(tmp_path / "c.json"),
                               chrome_profile_dir=str(tmp_path / "p"), carsi_cookie_dir=str(tmp_path / "cc"),
                               carsi_profile_dir=str(tmp_path / "cp")))


def test_fetch_pdf_ok(tmp_path):
    pdf = b"%PDF-1.7" + b"0" * 6000
    page = _PdfPage({"status": 200, "ct": "application/pdf", "b64": base64.b64encode(pdf).decode()})
    res = _browser(tmp_path)._fetch_pdf(page, "wiley", "10.1002/x")
    assert ("ok", pdf) == (res.status, res.pdf)


def test_fetch_pdf_html_403_is_not_entitled(tmp_path):
    page = _PdfPage({"status": 403, "ct": "text/html", "b64": base64.b64encode(b"<html>").decode()})
    res = _browser(tmp_path)._fetch_pdf(page, "wiley", "10.1002/x")
    assert ("not_entitled", None) == (res.status, res.pdf)
    assert "403" in res.reason


def test_fetch_pdf_js_error(tmp_path):
    res = _browser(tmp_path)._fetch_pdf(_PdfPage({"error": "TypeError: Failed to fetch"}), "wiley", "10.1002/x")
    assert "error" == res.status
