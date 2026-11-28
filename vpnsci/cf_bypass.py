"""直连请求撞 Cloudflare 挑战时, 用 FlareSolverr 过挑战后把 cookie/UA 交给 requests 重试。

前提: FlareSolverr 与本进程同一出口 IP(cf_clearance 绑定 IP+UA): 服务以 host 网络运行,
且其 Chromium 禁用 QUIC(否则 HTTP/3 绕过透明代理, 出口跳变)。2026-11-27 实测 ACS/RSC/Wiley/T&F 均可交接。
"""

import logging
import time
from urllib.parse import urlparse

import requests

from .flaresolverr import FlareSolverrClient
from .http_utils import request_with_retry
from .tunnel import browser_proxy

logger = logging.getLogger(__name__)

CLEARANCE_TTL_S = 20 * 60  # cf_clearance 通常 30 分钟, 留余量
CHALLENGE_STATUS = (403, 503)
CHALLENGE_MARKERS = ("cf_chl", "challenge-platform", "Just a moment", "cf-browser-verification")


def looks_like_cf_challenge(resp: requests.Response) -> bool:
    """响应是否为 Cloudflare 挑战页。"""
    if resp.status_code not in CHALLENGE_STATUS:
        return False
    head = resp.text[:20000] if "html" in resp.headers.get("content-type", "") else ""
    return any(m in head for m in CHALLENGE_MARKERS)


class CFBypass:
    """带 FlareSolverr 兜底的 GET; 按主机缓存 clearance。"""

    def __init__(self, flaresolverr_url: str):
        self._client = FlareSolverrClient(flaresolverr_url)
        self._sessions: dict[str, tuple[requests.Session, float]] = {}
        self._proxy = ""  # 隧道模式下的 requests 代理(socks5h://...); 空串=直连

    def set_proxy(self, proxy_url: str) -> None:
        """切换出口; cf_clearance 绑定出口 IP, 出口变化时丢弃已缓存的会话。"""
        if proxy_url != self._proxy:
            self._sessions.clear()
            self._proxy = proxy_url

    def _proxies(self) -> dict | None:
        return {"http": self._proxy, "https": self._proxy} if self._proxy else None

    def get(self, url: str, landing_url: str = "", **kwargs) -> requests.Response:
        """GET url; 若被 CF 挑战且站点接受交接, 用 FlareSolverr 解 landing_url(默认 url) 后重试。"""
        host = (urlparse(url).hostname or "").lower()
        cached = self._cached_session(host)
        if cached is not None:
            resp = cached.get(url, **kwargs)
            if not looks_like_cf_challenge(resp):
                return resp
            self._sessions.pop(host, None)
        else:
            resp = request_with_retry("GET", url, proxies=self._proxies(), **kwargs)
            if not looks_like_cf_challenge(resp):
                return resp

        session = self._solve(host, landing_url or url)
        if session is None:
            return resp
        retried = session.get(url, **kwargs)
        logger.info("Retried %s after FlareSolverr: HTTP %d", url[:80], retried.status_code)
        return retried

    def _cached_session(self, host: str) -> requests.Session | None:
        entry = self._sessions.get(host)
        if entry and time.time() - entry[1] < CLEARANCE_TTL_S:
            return entry[0]
        return None

    def _solve(self, host: str, landing_url: str) -> requests.Session | None:
        if not self._client.is_available():
            logger.warning("CF challenge on %s but FlareSolverr is not running", host)
            return None
        logger.info("Solving CF challenge via FlareSolverr: %s", landing_url[:80])
        sol = self._client.solve(landing_url, proxy=browser_proxy(self._proxy))
        if not sol or not sol["user_agent"]:
            return None
        session = requests.Session()
        if self._proxy:
            session.proxies = self._proxies()
        session.headers["User-Agent"] = sol["user_agent"]
        session.headers["Referer"] = landing_url
        for c in sol["cookies"]:
            session.cookies.set(c["name"], c["value"], domain=c.get("domain", ""), path=c.get("path", "/"))
        self._sessions[host] = (session, time.time())
        return session
