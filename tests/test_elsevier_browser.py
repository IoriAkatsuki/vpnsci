"""Turnstile 点击与 ScienceDirect 隧道浏览器下载(假页面, 不触网)。"""

import base64

from vpnsci import elsevier_browser as eb
from vpnsci import turnstile

PII = "S2542435118304720"
ARTICLE = f"https://www.sciencedirect.com/science/article/pii/{PII}"
PDFFT = f"{ARTICLE}/pdfft?md5=abc&pid=1-s2.0-{PII}-main.pdf"
PDF_URL = f"https://pdf.sciencedirectassets.com/1/1-s2.0-{PII}-main.pdf?X=1"
PDF = b"%PDF-1.7" + b"x" * 6000


class _Elem:
    def __init__(self, box):
        self._box = box

    def bounding_box(self):
        return self._box


class _Frame:
    def __init__(self, url, box=None, detached=False):
        self.url, self._box, self._detached = url, box, detached

    def frame_element(self):
        if self._detached:
            raise RuntimeError("Frame has been detached")
        return _Elem(self._box)


class _Mouse:
    def __init__(self):
        self.clicks = []

    def click(self, x, y):
        self.clicks.append((x, y))


class _Page:
    def __init__(self, frames=()):
        self.frames, self.mouse, self.waits = list(frames), _Mouse(), 0

    def wait_for_timeout(self, ms):
        self.waits += 1  # 真实页面在等待中处理导航事件


def test_click_turnstile_clicks_checkbox_inside_widget():
    page = _Page([_Frame("https://www.sciencedirect.com/"),
                  _Frame("https://challenges.cloudflare.com/cdn-cgi/x", {"x": 600, "y": 240, "width": 300, "height": 65})])
    assert turnstile.click_checkbox(page)
    (x, y), = page.mouse.clicks
    assert 600 < x < 660 and 240 < y < 305


def test_click_turnstile_ignores_missing_or_detached_widget():
    page = _Page([_Frame("https://challenges.cloudflare.com/a", detached=True),
                  _Frame("https://challenges.cloudflare.com/b", {"x": 0, "y": 0, "width": 0, "height": 0})])
    assert not turnstile.click_checkbox(page)
    assert not turnstile.click_checkbox(_Page())
    assert [] == page.mouse.clicks


def test_pii_from_url():
    assert PII == eb.pii_from_url(ARTICLE + "?via%3Dihub")
    assert eb.pii_from_url("https://doi.org/10.1016/x") is None


class _SdPage(_Page):
    """模拟: 文章页 → 点 pdfft → 落到 sciencedirectassets 的 PDF 地址。"""

    def __init__(self, pdfft=PDFFT, pdf=PDF):
        super().__init__()
        self.url, self._pdfft, self._pdf, self.closed = "about:blank", pdfft, pdf, False
        self.fetched = None

    def goto(self, url, **kw):
        self.url = PDF_URL if url == self._pdfft else url

    def evaluate(self, js, arg=None):
        if js == eb.PDFFT_JS:
            assert PII == arg
            return self._pdfft
        self.fetched = arg[0]
        return {"status": 200, "b64": base64.b64encode(self._pdf).decode()}

    def close(self):
        self.closed = True


class _Ctx:
    def __init__(self, page):
        self.page = page

    def new_page(self):
        return self.page


def test_download_follows_pdfft_and_fetches_in_page():
    page = _SdPage()
    pdf = eb.download(_Ctx(page), ARTICLE, poll_s=0)
    assert PDF == pdf
    assert PDF_URL == page.fetched  # 在 PDF 域同源 fetch
    assert page.closed


def test_download_returns_none_without_own_pdf_link():
    page = _SdPage(pdfft=None)
    assert eb.download(_Ctx(page), ARTICLE, poll_s=0, wait_s=0) is None
    assert page.closed


def test_download_rejects_non_pdf_body():
    page = _SdPage(pdf=b"<!doctype html>robot")
    assert eb.download(_Ctx(page), ARTICLE, poll_s=0) is None


def test_await_clicks_turnstile_until_ready(monkeypatch):
    frame = _Frame("https://challenges.cloudflare.com/x", {"x": 0, "y": 0, "width": 300, "height": 65})
    page = _Page([frame])
    monkeypatch.setattr(eb, "CLICK_INTERVAL_S", 0)
    calls = iter([None, None, "ok"])
    assert "ok" == eb._await(page, lambda: next(calls), wait_s=5, poll_s=0)
    assert 2 == len(page.mouse.clicks)
    assert 2 == page.waits  # 等待走 page.wait_for_timeout(处理事件), 而非 time.sleep
