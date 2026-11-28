"""出版商 PDF 直链构造回归测试。"""

import pytest

from vpnsci.fetcher import PaperFetcher

build = PaperFetcher._build_publisher_pdf_url
IEEE_PDF = "https://ieeexplore.ieee.org/stampPDF/getPDF.jsp?tp=&arnumber=52187"


@pytest.mark.parametrize("resolved", [
    "https://ieeexplore.ieee.org/document/52187/",
    "https://ieeexplore.ieee.org/document/52187",
    "https://ieeexplore.ieee.org/abstract/document/52187?casa_token=x",
    "https://ieeexplore.ieee.org/stamp/stamp.jsp?tp=&arnumber=52187",
])
def test_ieee_pdf_url_from_article_url(resolved):
    assert IEEE_PDF == build("10.1109/4.52187", resolved)


def test_ieee_without_arnumber_returns_none():
    assert None is build("10.1109/4.52187", "https://ieeexplore.ieee.org/xpl/conhome")


def test_linkinghub_normalized_to_sciencedirect():
    url = "https://linkinghub.elsevier.com/retrieve/pii/S0167926025000719"
    expected = "https://www.sciencedirect.com/science/article/pii/S0167926025000719"
    assert expected == PaperFetcher._normalize_article_url(url)


def test_non_linkinghub_url_unchanged():
    url = "https://ieeexplore.ieee.org/document/52187/"
    assert url == PaperFetcher._normalize_article_url(url)


def test_browser_pdf_urls_sciencedirect_are_absolute():
    urls = PaperFetcher._build_browser_pdf_urls(
        "10.1016/j.vlsi.2025.102414",
        "https://www.sciencedirect.com/science/article/pii/S0167926025000719")
    assert all(u.startswith("https://www.sciencedirect.com/science/article/pii/S0167926025000719/pdfft")
               for u in urls)
    assert 2 == len(urls)


def test_browser_pdf_urls_wiley():
    urls = PaperFetcher._build_browser_pdf_urls(
        "10.1002/cta.4100", "https://onlinelibrary.wiley.com/doi/10.1002/cta.4100")
    assert "https://onlinelibrary.wiley.com/doi/pdfdirect/10.1002/cta.4100" == urls[0]


@pytest.mark.parametrize("title", ["Security Verification", "Just a moment...", "请稍候…",
                                   "Attention Required! | Cloudflare"])
def test_challenge_titles_detected(title):
    assert True is PaperFetcher._is_challenge_title(title)


@pytest.mark.parametrize("title", [
    "A novel low-hardware-cost scan chain",
    "Formal verification of hardware designs - ScienceDirect",
    "Security verification for IoT devices: a survey",
    "基于形式化验证的电路设计",
])
def test_article_title_not_challenge(title):
    assert False is PaperFetcher._is_challenge_title(title)


def _bare_fetcher(api_key=""):
    from vpnsci.config import Config
    f = PaperFetcher.__new__(PaperFetcher)
    f.config = Config(elsevier_api_key=api_key)
    return f


def test_metadata_reason_suggests_elsevier_key(monkeypatch):
    monkeypatch.delenv("ELSEVIER_API_KEY", raising=False)
    reason = _bare_fetcher()._metadata_only_reason(
        "https://www.sciencedirect.com/science/article/pii/S0167926025000719")
    assert "Elsevier API key" in reason


def test_metadata_reason_generic_for_other_publishers():
    reason = _bare_fetcher()._metadata_only_reason("https://ieeexplore.ieee.org/document/1/")
    assert "Elsevier" not in reason


class _ExpiredAuth:
    needs_login = True

    def login(self, force=False):
        return False


def test_webvpn_expired_in_non_interactive_mode_reports_needs_login():
    from vpnsci.models import Paper
    f = _bare_fetcher()
    f._auth = _ExpiredAuth()
    paper = f._fetch_via_webvpn("https://ieeexplore.ieee.org/document/1/", Paper(doi="10.1109/x"))
    assert "needs_login" == paper.status
    assert "vpnsci login" in paper.status_reason
