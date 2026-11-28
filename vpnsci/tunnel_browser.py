"""隧道模式下的无头 CloakBrowser: 经本地隧道代理直连出版商(不做 WebVPN URL 转换)。

独立 profile, 与 WebVPN 登录用的 chrome-profile 互不污染; 只在调用线程中创建与使用
(MCP 的单线程执行器满足 sync Playwright 的线程约束)。
"""

import logging
from pathlib import Path

from .browser_args import BROWSER_ARGS
from .config import Config
from .tunnel import browser_proxy

logger = logging.getLogger(__name__)

PROFILE_DIRNAME = "tunnel-profile"


class TunnelBrowser:
    """懒启动并复用一个经隧道代理的持久化浏览器上下文。"""

    def __init__(self, config: Config):
        self._config = config
        self._ctx = None
        self._proxy = ""

    def context(self, proxy_url: str):
        """返回经 proxy_url 的上下文; 代理变化或上下文失效时重建。"""
        if self._ctx is not None and self._proxy != proxy_url:
            self.close()
        if self._ctx is None:
            from cloakbrowser import launch_persistent_context
            profile = Path(self._config.cache_dir).parent / PROFILE_DIRNAME
            profile.mkdir(parents=True, exist_ok=True)
            self._ctx = launch_persistent_context(
                str(profile), headless=True, humanize=True,
                proxy=browser_proxy(proxy_url), args=BROWSER_ARGS)
            self._proxy = proxy_url
        return self._ctx

    def close(self) -> None:
        if self._ctx is None:
            return
        try:
            self._ctx.close()
        except Exception as e:  # 浏览器已崩溃时关闭也会抛错, 忽略即可
            logger.debug("Tunnel browser close failed: %s", e)
        self._ctx = None
        self._proxy = ""
