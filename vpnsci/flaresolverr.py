"""FlareSolverr client for bypassing Cloudflare protection."""

import logging

import requests

logger = logging.getLogger(__name__)

DEFAULT_URL = "http://127.0.0.1:8191/v1"


class FlareSolverrClient:
    """HTTP client that uses FlareSolverr to bypass Cloudflare challenges.

    FlareSolverr must be running as a separate service (Docker or standalone).
    See: https://github.com/FlareSolverr/FlareSolverr
    """

    def __init__(self, base_url: str = DEFAULT_URL):
        self.base_url = base_url.rstrip("/")

    def is_available(self) -> bool:
        """Check if FlareSolverr is running."""
        # /v1 只接受 POST(GET 返回 405), 健康检查要打服务根路径
        root = self.base_url.rsplit("/v1", 1)[0] or self.base_url
        try:
            resp = requests.get(root, timeout=3)
            return resp.status_code == 200
        except requests.RequestException:
            return False

    def solve(self, url: str, cookies: list[dict] | None = None,
              max_timeout_ms: int = 90000, proxy: str = "") -> dict | None:
        """过 Cloudflare 挑战并返回 {html, status, url, cookies, user_agent}; 失败返回 None。

        cookies/user_agent 可交给 requests 复用(需同一出口 IP, 部分站点如 Wiley 不接受)。
        """
        payload = {"cmd": "request.get", "url": url, "maxTimeout": max_timeout_ms}
        if cookies:
            payload["cookies"] = [{"name": c["name"], "value": c["value"]} for c in cookies]
        if proxy:  # 隧道模式: FlareSolverr 的 Chromium 也经隧道出口
            payload["proxy"] = {"url": proxy}
        try:
            resp = requests.post(self.base_url, json=payload, timeout=max_timeout_ms / 1000 + 30)
            resp.raise_for_status()
            data = resp.json()
        except (requests.RequestException, ValueError) as e:
            logger.warning("FlareSolverr solve failed: %s", e)
            return None
        if data.get("status") != "ok":
            logger.warning("FlareSolverr could not solve %s: %s", url, data.get("message", ""))
            return None
        sol = data.get("solution") or {}
        return {
            "html": sol.get("response", ""),
            "status": sol.get("status", 0),
            "url": sol.get("url", url),
            "cookies": sol.get("cookies", []),
            "user_agent": sol.get("userAgent", ""),
        }

    def get(self, url: str, wait_seconds: int = 8) -> str | None:
        """Fetch a URL through FlareSolverr, returning HTML content.

        Uses fast-path retry: first tries with wait_seconds=0, then retries
        with the full wait if a challenge is detected.

        Args:
            url: The URL to fetch.
            wait_seconds: Seconds to wait for Cloudflare challenge resolution.

        Returns:
            HTML string if successful, None if failed.
        """
        # Fast path: no wait
        html = self._request(url, wait_seconds=0)
        if html and len(html) > 1000:
            return html

        # Challenge detected or content too short, retry with wait
        logger.info("FlareSolverr fast path failed, retrying with %ds wait...", wait_seconds)
        return self._request(url, wait_seconds=wait_seconds)

    def _request(self, url: str, wait_seconds: int = 8) -> str | None:
        """Make a single FlareSolverr request."""
        payload = {
            "cmd": "request.get",
            "url": url,
            "waitInSeconds": wait_seconds,
            "disableMedia": True,
        }
        try:
            resp = requests.post(
                self.base_url,
                json=payload,
                timeout=wait_seconds + 30,
            )
            resp.raise_for_status()
            data = resp.json()

            if data.get("status") != "ok":
                logger.warning("FlareSolverr returned status: %s", data.get("status"))
                return None

            solution = data.get("solution", {})
            status_code = solution.get("status", 0)
            html = solution.get("response", "")

            if status_code == 200 and html:
                return html

            logger.warning("FlareSolverr solution status: %d", status_code)
            return None

        except requests.RequestException as e:
            logger.warning("FlareSolverr request failed: %s", e)
            return None
        except (KeyError, ValueError) as e:
            logger.warning("FlareSolverr response parse error: %s", e)
            return None
