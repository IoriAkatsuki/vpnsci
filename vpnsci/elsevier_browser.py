"""ScienceDirect 经隧道的无头浏览器下载 PDF。

流程(2026-11-29 实测): 文章页(过 Turnstile) → 取本文的 pdfft 链接(带 md5, 页面上还有推荐文章的
链接, 必须按 PII 匹配) → 导航过去, 跳到 pdf.sciencedirectassets.com(再过一次 Turnstile)
→ 在 PDF 域页内同源 fetch。直接 fetch pdfft 或用 requests 会被判机器人(403)。
"""

import base64
import logging
import re
import time

from . import turnstile
from .carsi_browser import FETCH_JS

logger = logging.getLogger(__name__)

ARTICLE_BASE = "https://www.sciencedirect.com/science/article/pii/"
PDF_HOST = "pdf.sciencedirectassets.com"
NAV_TIMEOUT_MS = 60_000
FETCH_TIMEOUT_MS = 120_000
STEP_WAIT_S = 60  # 含过 Turnstile 的时间; 过挑战后页面会重载, 链接稍后才出现
CLICK_INTERVAL_S = 8  # 点击后组件要几秒校验, 连点会打断(实测 4s 常需多点, 8s 冷启动 3/3 通过)
MIN_PDF_BYTES = 5000

PDFFT_JS = """(pii) => {
  const a = [...document.querySelectorAll('a[href*="/pdfft?"]')]
    .find(a => a.href.includes('/pii/' + pii + '/'));
  return a ? a.href : null;
}"""


def pii_from_url(url: str) -> str | None:
    m = re.search(r"/pii/([A-Z0-9]+)", url or "", re.I)
    return m.group(1).upper() if m else None


def _await(page, ready, wait_s: float, poll_s: float):
    """轮询 ready() 直到真值或超时; 未就绪时间隔点击 Turnstile(标题由 JS 设置, 不能靠标题判断挑战)。"""
    deadline = time.monotonic() + wait_s
    last_click = time.monotonic()  # 首次点击前先等一轮, 给非交互挑战自行放行的机会
    while True:
        try:
            val = ready()
        except Exception:  # 跳转中执行上下文被销毁, 视为暂未就绪
            val = None
        now = time.monotonic()
        if val or now >= deadline:
            return val
        if now - last_click >= CLICK_INTERVAL_S and turnstile.click_checkbox(page):
            last_click = now
        # 不能用 time.sleep: sync Playwright 只在 API 调用期间处理事件, page.url 会一直停在旧值
        page.wait_for_timeout(poll_s * 1000)


def _goto(page, url: str) -> None:
    try:
        page.goto(url, wait_until="domcontentloaded", timeout=NAV_TIMEOUT_MS)
    except Exception as e:  # PDF 导航可能报 aborted/超时, 以最终 URL 为准
        logger.info("ScienceDirect navigation: %s", str(e)[:120])


def _is_pdf_page(page) -> str | None:
    url = page.url
    return url if PDF_HOST in url and ".pdf" in url.split("?")[0] else None


def download(ctx, article_url: str, poll_s: float = 2,
             wait_s: float = STEP_WAIT_S) -> bytes | None:
    """返回 PDF 字节; 无订阅/验证未过/非 PDF 时返回 None。"""
    pii = pii_from_url(article_url)
    if not pii:
        return None
    page = ctx.new_page()
    try:
        _goto(page, ARTICLE_BASE + pii)
        pdfft = _await(page, lambda: page.evaluate(PDFFT_JS, pii), wait_s, poll_s)
        if not pdfft:
            logger.info("ScienceDirect: no PDF link for %s (not entitled or still challenged)", pii)
            return None
        _goto(page, pdfft)
        pdf_url = _await(page, lambda: _is_pdf_page(page), wait_s, poll_s)
        if not pdf_url:
            logger.info("ScienceDirect: PDF page not reached (at %s)", page.url[:80])
            return None
        res = page.evaluate(FETCH_JS, [pdf_url, FETCH_TIMEOUT_MS])
    finally:
        page.close()
    body = base64.b64decode(res.get("b64") or "") if isinstance(res, dict) else b""
    if body[:5] != b"%PDF-" or len(body) < MIN_PDF_BYTES:
        logger.info("ScienceDirect: fetched body is not a PDF (%d bytes)", len(body))
        return None
    return body
