"""CARSI 机构登录 + 无头浏览器下载 PDF。

适用: WebVPN 反代过不了 Cloudflare 且经 CARSI 认学校 IdP 的出版商(2026-11-27 实测仅 Wiley)。
流程: 注入已保存的统一认证 cookie(tgc, 免密 SSO) → 出版商 ssostart?idp= → IdP 自动勾选条款
并记住属性发布 → 回到出版商(登录态是会话 cookie, 留在本进程的浏览器上下文) → 打开文章页
→ 页内同源 fetch PDF(真浏览器指纹, 带会话 cookie)。
sync Playwright 绑定创建线程, 所有浏览器操作都放在专属单线程执行器中。
"""

import base64
import logging
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote, urlparse

from .browser_args import BROWSER_ARGS
from .config import Config
from .cookie_store import inject_saved_cookies, merge_saved_cookies
from .sso_autologin import fill_cas_form, load_credentials

logger = logging.getLogger(__name__)

SITES = {
    "wiley": {
        "hosts": ("wiley.com",),
        "origin": "https://onlinelibrary.wiley.com",
        "pdf_path": "/doi/pdfdirect/{doi}",
    },
}
CHALLENGE_TITLE_PREFIXES = ("请稍候", "Just a moment", "Loading")
LOGIN_URL_MARKERS = ("ssostart", "login", "wayf", "shib")
SSO_TIMEOUT_S = 240
SESSION_REFRESH_S = 3600  # 出版商会话超过此时长则重新 SSO(403 无法区分"未订阅"与"会话失效")
INTERACTIVE_TIMEOUT_S = 300
ARTICLE_TIMEOUT_S = 120
POLL_S = 3
NAV_TIMEOUT_MS = 90_000
PDF_FETCH_TIMEOUT_MS = 120_000
MIN_PDF_BYTES = 5000

# Shibboleth IdP: 勾选使用条款(my-tou) + 记住对该 SP 的属性发布同意, 然后提交
CONSENT_JS = """() => {
  const tou = document.querySelector('input[name=_shib_idp_consentIds][value=my-tou]');
  if (tou && !tou.checked) tou.click();
  const remember = document.querySelector('input[value=_shib_idp_rememberConsent]');
  if (remember) remember.click();
  const ok = document.querySelector('[name=_eventId_proceed]');
  if (ok) { ok.click(); return true; }
  return false;
}"""

# 页内同源 fetch, 返回 base64 以跨越 evaluate 边界
FETCH_JS = """async ([url, ms]) => {
  const ctl = new AbortController(); const tm = setTimeout(() => ctl.abort(), ms);
  try {
    const r = await fetch(url, {credentials: 'include', signal: ctl.signal});
    const buf = new Uint8Array(await r.arrayBuffer());
    let s = ''; const CH = 0x8000;
    for (let i = 0; i < buf.length; i += CH) s += String.fromCharCode.apply(null, buf.subarray(i, i + CH));
    return {status: r.status, ct: r.headers.get('content-type') || '', b64: btoa(s)};
  } catch (e) { return {error: String(e)}; } finally { clearTimeout(tm); }
}"""


@dataclass
class CarsiResult:
    pdf: bytes | None = None
    status: str = ""  # ok / needs_login / timeout / not_entitled / error
    reason: str = ""


def site_for(url: str) -> str | None:
    """URL 属于哪个已支持的出版商。"""
    host = (urlparse(url).hostname or "").lower()
    for key, site in SITES.items():
        if any(host == h or host.endswith("." + h) for h in site["hosts"]):
            return key
    return None


def _is_challenge(title: str) -> bool:
    return not title or title.startswith(CHALLENGE_TITLE_PREFIXES)


def _sso_start_url(site: dict, idp_entity_id: str, return_path: str) -> str:
    return (f"{site['origin']}/action/ssostart?idp={quote(idp_entity_id, safe='')}"
            f"&redirectUri={quote(return_path, safe='')}")


class CarsiBrowser:
    """在单线程中持有一个无头持久化浏览器上下文, 跨多次下载复用出版商登录态。"""

    def __init__(self, config: Config):
        self.config = config
        self._idp_host = urlparse(config.carsi_idp_entity_id).hostname or ""
        self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="carsi-browser")
        self._ctx = None
        self._page = None
        self._signed_in: dict[str, float] = {}  # site key → 登录时间

    def download(self, doi: str, url: str) -> CarsiResult:
        """下载 doi 的 PDF(阻塞, 在浏览器线程中执行)。"""
        return self._pool.submit(self._download, doi, url).result()

    def close(self):
        self._pool.submit(self._close).result()
        self._pool.shutdown(wait=True)

    # ---- 以下方法只在浏览器线程中运行 ----

    def _download(self, doi: str, url: str) -> CarsiResult:
        key = site_for(url)
        if not key:
            return CarsiResult(status="error", reason=f"不支持的出版商: {url}")
        try:
            page = self._ensure_page()
            if time.time() - self._signed_in.get(key, 0) > SESSION_REFRESH_S:
                if key in self._signed_in:
                    # 已登录上下文里重新 SSO 会卡在 IdP Authn/External(实测), 重建上下文再登录
                    self._close()
                    page = self._ensure_page()
                failed = self._sign_in(page, SITES[key], doi)
                if failed:
                    if failed.status == "timeout":
                        self._close()  # 卡死的挑战可能污染上下文, 下次重建
                    return failed
                self._signed_in[key] = time.time()
            elif not self._open_article(page, doi):
                return CarsiResult(status="timeout", reason="打开文章页超时(Cloudflare 验证未通过), 请稍后重试。")
            return self._fetch_pdf(page, key, doi)
        except Exception as e:  # 浏览器崩溃等: 重置上下文, 下次重建
            logger.warning("CARSI browser error: %s", e)
            self._close()
            return CarsiResult(status="error", reason=f"CARSI 浏览器出错: {e}")

    def _ensure_page(self):
        if self._ctx is None:
            from cloakbrowser import launch_persistent_context
            Path(self.config.carsi_profile_dir).mkdir(parents=True, exist_ok=True)
            self._ctx = launch_persistent_context(
                self.config.carsi_profile_dir, headless=True, humanize=True, args=BROWSER_ARGS)
            self._page = self._ctx.new_page()
        inject_saved_cookies(self._ctx, self.config.cookie_path)
        return self._page

    def _sign_in(self, page, site: dict, doi: str) -> CarsiResult | None:
        """CARSI 登录; 成功返回 None(页面停在该文文章页), 否则返回失败结果。"""
        # profile 会恢复上次的 IdP 会话 cookie, 其服务端会话已失效 → "problem finding your session"(实测成败交替)
        page.context.clear_cookies(domain=self._idp_host)
        page.goto(_sso_start_url(site, self.config.carsi_idp_entity_id, "/doi/" + doi),
                  wait_until="domcontentloaded", timeout=NAV_TIMEOUT_MS)
        deadline = time.time() + SSO_TIMEOUT_S
        last = ""
        auto_tried = False
        while time.time() < deadline:
            time.sleep(POLL_S)
            cur = f"{_safe_title(page)[:30]} | {page.url[:90]}"
            if cur != last:
                logger.info("CARSI SSO: %s", cur)
                last = cur
            state = sso_step(page, site, self._idp_host)
            if state == "done":
                logger.info("CARSI sign-in done: %s", page.url[:80])
                return None
            if state == "login":
                creds = None if auto_tried else load_credentials(self.config.school)
                if creds and fill_cas_form(page, *creds):
                    auto_tried = True  # 只试一次, 防止密码错误时反复提交导致锁号
                    continue
                return CarsiResult(status="needs_login", reason=_login_hint(auto_tried))
        logger.warning("CARSI SSO timed out at %s | %s", _safe_title(page)[:30], page.url[:120])
        return CarsiResult(status="timeout", reason="CARSI 登录超时(Cloudflare 验证或 SSO 未完成), 请稍后重试。")

    def _open_article(self, page, doi: str) -> bool:
        page.goto(f"https://doi.org/{doi}", wait_until="domcontentloaded", timeout=NAV_TIMEOUT_MS)
        deadline = time.time() + ARTICLE_TIMEOUT_S
        while time.time() < deadline:
            if not _is_challenge(_safe_title(page)):
                return True
            time.sleep(POLL_S)
        return False

    def _fetch_pdf(self, page, key: str, doi: str) -> CarsiResult:
        path = SITES[key]["pdf_path"].format(doi=doi)  # 相对路径 = 与文章页同源(含子域名)
        res = page.evaluate(FETCH_JS, [path, PDF_FETCH_TIMEOUT_MS])
        if res.get("error"):
            return CarsiResult(status="error", reason=f"PDF 请求失败: {res['error'][:80]}")
        data = base64.b64decode(res["b64"])
        if data[:5] == b"%PDF-" and len(data) > MIN_PDF_BYTES:
            return CarsiResult(pdf=data, status="ok")
        return CarsiResult(status="not_entitled", reason=(
            f"已通过 CARSI 以学校身份登录 {key}, 但 PDF 请求返回 HTTP {res['status']}"
            f"({res['ct'][:30]}), 可能学校未订阅该刊或该年份。"))

    def _close(self):
        if self._ctx is not None:
            try:
                self._ctx.close()
            except Exception:
                pass
        self._ctx = self._page = None
        self._signed_in.clear()


def _login_hint(auto_tried: bool) -> str:
    if auto_tried:
        return ("统一认证自动登录失败(密码可能已改或出现验证码)。请运行 `vpnsci save-credentials` 更新密码, "
                "或运行 `vpnsci carsi-login -p wiley` 手动登录一次。")
    return ("学校统一认证票据已过期。运行一次 `vpnsci save-credentials` 保存账号密码后即可自动续期; "
            "或运行 `vpnsci carsi-login -p wiley` 手动登录。")


def _safe_title(page) -> str:
    try:
        return page.title()
    except Exception:  # 跳转中执行上下文被销毁
        return ""


def sso_step(page, site: dict, idp_host: str) -> str:
    """推进一步 SSO: 返回 done / login(需要人工输入密码) / pending。"""
    try:
        url = page.url
    except Exception:
        return "pending"
    host = (urlparse(url).hostname or "").lower()
    if host == idp_host:
        try:
            page.evaluate(CONSENT_JS)
        except Exception:
            pass
        return "pending"
    on_site = any(host == h or host.endswith("." + h) for h in site["hosts"])
    if on_site:
        in_flow = any(m in url.lower() for m in LOGIN_URL_MARKERS)
        return "pending" if in_flow or _is_challenge(_safe_title(page)) else "done"
    try:
        if page.locator("input[type=password]").count() > 0:
            return "login"
    except Exception:
        pass
    return "pending"


def interactive_sign_in(config: Config, key: str) -> bool:
    """有头窗口完成一次 CARSI 登录(唯一需要人工的步骤), 保存新的统一认证票据。"""
    from cloakbrowser import launch_persistent_context
    site = SITES[key]
    idp_host = urlparse(config.carsi_idp_entity_id).hostname or ""
    school_domain = idp_host.split(".", 1)[-1]  # idp.njupt.edu.cn → njupt.edu.cn
    ctx = launch_persistent_context(tempfile.mkdtemp(prefix="vpnsci-carsi-login-"),
                                    headless=False, humanize=True, args=BROWSER_ARGS)
    try:
        page = ctx.new_page()
        page.goto(_sso_start_url(site, config.carsi_idp_entity_id, "/"),
                  wait_until="domcontentloaded", timeout=NAV_TIMEOUT_MS)
        print("\n  请在弹出的浏览器窗口中完成学校统一认证登录(最长 5 分钟)…\n")
        deadline = time.time() + INTERACTIVE_TIMEOUT_S
        while time.time() < deadline:
            time.sleep(POLL_S)
            if sso_step(page, site, idp_host) == "done":
                n = merge_saved_cookies(config.cookie_path, ctx.cookies(), school_domain)
                logger.info("Saved %d SSO cookies for %s", n, school_domain)
                return True
        return False
    finally:
        ctx.close()
