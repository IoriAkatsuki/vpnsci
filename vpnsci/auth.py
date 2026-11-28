"""WebVPN proxy authentication management using CloakBrowser."""

import binascii
import json
import logging
import os
import time
from pathlib import Path
from urllib.parse import urlparse

import requests
from Crypto.Cipher import AES

try:
    from cloakbrowser import launch
    _HAS_CLOAKBROWSER = True
except ImportError:
    launch = None  # type: ignore[assignment]
    _HAS_CLOAKBROWSER = False

from .browser_args import BROWSER_ARGS
from .config import Config
from .sso_autologin import fill_cas_form, has_password_form, load_credentials

logger = logging.getLogger(__name__)

# URL used to test if proxy session is valid
TEST_URL = "https://www.nature.com"

AUTO_LOGIN_TIMEOUT_S = 60
AUTO_LOGIN_POLL_S = 2
AUTO_LOGIN_COOLDOWN_S = 15 * 60  # 失败后冷却, 防止一次 fetch 内多处 login() 反复提交密码导致锁号

# Default WebVPN encryption key (same for both AES key and IV)
WEBVPN_DEFAULT_KEY = b"wrdvpnisthebest!"


def _pkcs7_pad(data: bytes, block_size: int = 16) -> bytes:
    """Pad bytes to a multiple of block_size using PKCS#7 (matches Web Crypto)."""
    pad_len = block_size - (len(data) % block_size)
    return data + bytes([pad_len]) * pad_len


class WebVPNAuth:
    """Manages WebVPN authentication and URL conversion.

    Supports Chinese university WebVPN systems (e.g. Tsinghua, ZJU).
    Two URL-conversion modes:
    - "webvpn" (default): wrdvpn/deepin style, AES-CFB with IV prepended.
    - "enlink": Sangfor EnLink style (e.g. NJUPT), AES-CBC + PKCS7, fixed IV.
    """

    def __init__(
        self,
        config: Config | None = None,
        key: bytes | None = None,
        iv: bytes | None = None,
        mode: str = "webvpn",
        interactive: bool = True,
    ):
        self.config = config or Config()
        # interactive=False(如 MCP 后台): 只用无头浏览器复用会话, 需要人工登录时置 needs_login 而非弹窗等待
        self.interactive = interactive
        self.needs_login = False
        self._auto_login_failed_at = 0.0
        self.config.ensure_dirs()
        self._encrypt_key = key or WEBVPN_DEFAULT_KEY
        self._encrypt_iv = iv or self._encrypt_key
        self._mode = mode
        self._session: requests.Session | None = None
        self._browser = None
        self._context = None
        self._page = None
        self._webvpn_base = self.config.webvpn_base_url.rstrip("/")

    @property
    def browser_context(self):
        """Get the live CloakBrowser context (if browser session is active)."""
        return self._context

    @property
    def browser_page(self):
        """Get the live CloakBrowser page (the one with the active WebVPN session)."""
        return self._page

    @property
    def session(self) -> requests.Session:
        """Get an authenticated requests session."""
        if self._session is None:
            self._session = requests.Session()
            self._session.headers.update({
                "User-Agent": (
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) "
                    "Chrome/120.0.0.0 Safari/537.36"
                )
            })
            # Auto-detect proxy and disable SSL verification if behind a proxy
            if os.environ.get("HTTP_PROXY") or os.environ.get("HTTPS_PROXY") or \
               os.environ.get("http_proxy") or os.environ.get("https_proxy"):
                self._session.verify = False
            # Configure SOCKS5 proxy if set (for EasyConnect)
            if self.config.proxy_url:
                self._session.proxies = {
                    "http": self.config.proxy_url,
                    "https": self.config.proxy_url,
                }
                logger.info("Using proxy: %s", self.config.proxy_url)
        return self._session

    def convert_url(self, url: str) -> str:
        """Convert a regular URL to a WebVPN URL.

        Dispatches to the encryption scheme for the configured mode:
        - "webvpn": AES-CFB on hostname, IV prepended (wrdvpn/deepin).
        - "enlink": AES-CBC + PKCS7 on host:port, fixed IV (Sangfor EnLink).
        """
        parsed = urlparse(url)
        if not parsed.hostname:
            return url
        if self._mode == "enlink":
            return self._convert_url_enlink(parsed)
        return self._convert_url_webvpn(parsed)

    def _convert_url_webvpn(self, parsed) -> str:
        """Build a wrdvpn-style WebVPN URL (AES-CFB, IV prepended to ciphertext).

        Output: {webvpn_base}/{scheme}[-{port}]/{hex(IV)+hex(enc_host)}{path}?{query}
        """
        scheme = parsed.scheme.lower()
        cipher = AES.new(self._encrypt_key, AES.MODE_CFB, self._encrypt_iv, segment_size=128)
        encrypted = cipher.encrypt(parsed.hostname.encode("utf-8"))
        encrypted_hex = (
            binascii.hexlify(self._encrypt_iv).decode()
            + binascii.hexlify(encrypted).decode()
        )
        scheme_part = f"{scheme}-{parsed.port}" if parsed.port else scheme
        result = f"{self._webvpn_base}/{scheme_part}/{encrypted_hex}{parsed.path}"
        if parsed.query:
            result += f"?{parsed.query}"
        return result

    def _convert_url_enlink(self, parsed) -> str:
        """Build a Sangfor EnLink WebVPN URL (AES-CBC + PKCS7, fixed IV).

        Encrypts host (incl. non-standard port) and inserts the literal
        "webvpn" prefix. Mirrors the NJUPT extension's buildVpnUrl().
        Output: {webvpn_base}/{scheme}/webvpn{hex(enc_host)}{path}?{query}
        """
        scheme = parsed.scheme.lower()
        host = parsed.hostname
        if parsed.port:
            host = f"{host}:{parsed.port}"
        cipher = AES.new(self._encrypt_key, AES.MODE_CBC, self._encrypt_iv)
        encrypted = cipher.encrypt(_pkcs7_pad(host.encode("utf-8")))
        encrypted_hex = binascii.hexlify(encrypted).decode()
        result = f"{self._webvpn_base}/{scheme}/webvpn{encrypted_hex}{parsed.path}"
        if parsed.query:
            result += f"?{parsed.query}"
        return result

    def login(self, force: bool = False) -> bool:
        """Ensure we have a valid session.

        For EasyConnect with proxy_url (e.g. zju-connect): no login needed,
        the SOCKS5 proxy handles authentication at the network level.

        For WebVPN or EasyConnect without proxy: opens browser for CAS login.

        Args:
            force: If True, ignore saved cookies and force re-login.

        Returns:
            True if authentication succeeded.
        """
        # EasyConnect with SOCKS5 proxy: skip login, proxy handles auth
        if self.config.proxy_url:
            logger.info("Proxy mode: skipping login (proxy handles auth).")
            return True
        self.needs_login = False

        if not force and self._try_load_cookies():
            logger.info("Loaded saved cookies - session is valid.")
            return True

        logger.info("No valid session found. Opening browser for login...")
        return self._browser_login()

    def _try_load_cookies(self) -> bool:
        """Try to load cookies from file and validate them."""
        cookie_path = Path(self.config.cookie_path)
        if not cookie_path.exists():
            return False

        try:
            cookies = json.loads(cookie_path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError) as e:
            logger.warning("Failed to read cookies: %s", e)
            return False

        # Filter out expired cookies
        now = time.time()
        valid_cookies = [
            c for c in cookies
            if self._is_cookie_valid(c, now)
        ]

        if not valid_cookies:
            logger.info("All saved cookies have expired.")
            return False

        # Load cookies into session
        for cookie in valid_cookies:
            self.session.cookies.set(
                cookie["name"],
                cookie["value"],
                domain=cookie.get("domain", ""),
                path=cookie.get("path", "/"),
            )

        # Validate by making a test request
        return self._validate_session()

    @staticmethod
    def _is_cookie_valid(cookie: dict, now: float | None = None) -> bool:
        """Check if a cookie is not expired. expires=0 means session cookie (always valid)."""
        expires = cookie.get("expires", 0)
        if not expires or expires == 0:
            return True
        if now is None:
            now = time.time()
        return expires > now

    def _validate_session(self) -> bool:
        """Check if the current session can access content through the gateway."""
        # For EasyConnect, try fetching through the gateway directly
        # For WebVPN, convert URL first
        if self.config.proxy_url:
            # EasyConnect: no URL conversion needed, proxy handles routing
            test_url = TEST_URL
        else:
            test_url = self.convert_url(TEST_URL)
        try:
            resp = self.session.get(test_url, timeout=15, allow_redirects=True)
            # If redirected to CAS login page, session is expired
            if "cas" in resp.url.lower() or "login" in resp.url.lower():
                logger.info("Session expired - redirected to login page.")
                return False
            if resp.status_code == 200:
                return True
        except requests.RequestException as e:
            logger.warning("Session validation failed: %s", e)
        return False

    def _browser_login(self) -> bool:
        """Open CloakBrowser for manual login via WebVPN or EasyConnect portal.

        Uses a persistent browser context so the session survives across runs.
        After the first login, subsequent runs reuse the existing browser profile
        with WebVPN session intact — no re-login needed.
        """
        if not _HAS_CLOAKBROWSER:
            logger.error("cloakbrowser not installed. Run: pip install cloakbrowser")
            return False

        try:
            if not self._reuse_live_context():
                # Use persistent context to keep WebVPN session alive across runs
                from cloakbrowser import launch_persistent_context
                profile_dir = self.config.chrome_profile_dir
                Path(profile_dir).mkdir(parents=True, exist_ok=True)
                self._context = launch_persistent_context(
                    user_data_dir=profile_dir,
                    headless=not self.interactive, humanize=True,
                    args=BROWSER_ARGS,
                )
                self._browser = None  # persistent context manages its own browser
            self._inject_saved_cookies()
            self._page = self._context.new_page()
        except Exception as e:
            logger.error("Failed to start CloakBrowser: %s", e)
            return False

        # Test if persistent context has a valid session by navigating to WebVPN base
        # (just having cookies is not enough — WebVPN sessions are tied to TLS state)
        # Use networkidle to wait for all CAS redirects to complete
        self._page.goto(self._webvpn_base, wait_until="networkidle", timeout=30000)
        current_url = self._page.url
        logger.info("Session test: navigated to WebVPN base, landed on %s", current_url[:80])

        # Check if we're on CAS/IdP (session invalid) or on the gateway (session valid)
        parsed = urlparse(current_url)
        url_host = (parsed.hostname or "").lower()
        on_login_page = (
            "cas" in current_url.lower()
            or "login" in current_url.lower()
            or "/oauth/" in current_url.lower()
            or "/sso/" in current_url.lower()
            or "/wayf" in current_url.lower()
            or "/shibboleth" in current_url.lower()
        )
        is_idp = "id.tsinghua" in url_host or "idp." in url_host or "auth." in url_host

        if not on_login_page and not is_idp:
            logger.info("Persistent context has valid session! URL=%s", current_url[:60])
            self._save_browser_cookies()
            return True

        # Session invalid — 先用钥匙环中的账号密码无头自动登录
        if self._auto_login():
            return True
        if not self.interactive:
            logger.info("WebVPN session expired; non-interactive mode, not opening a login window.")
            self._close_browser()
            self.needs_login = True
            return False

        # Navigate to WebVPN base for login prompt
        self._page.goto(self._webvpn_base, wait_until="domcontentloaded")

        print("\n" + "=" * 60)
        print(f"  Please log in at {self._webvpn_base}")
        print("  in the browser window that just opened.")
        print("  The tool will detect when login is complete.")
        print("=" * 60 + "\n")

        # Poll until login succeeds
        max_wait = 600  # 10 minutes
        poll_interval = 3
        elapsed = 0
        last_url = ""

        while elapsed < max_wait:
            time.sleep(poll_interval)
            elapsed += poll_interval

            try:
                # Check if user closed the browser
                if not self._context.pages:
                    logger.info("Browser closed by user.")
                    self._browser = None
                    self._context = None
                    self._page = None
                    return False

                current_url = self._page.url

                if current_url != last_url:
                    logger.info("Browser URL: %s", current_url)
                    last_url = current_url

                # Detect login completion (mode-aware: wrdvpn / EnLink / generic)
                cookies = self._context.cookies()
                if self._check_login_success(current_url, cookies):
                    self._save_browser_cookies()
                    print("\n  Login successful! Cookies saved. Browser kept alive for PDF download.\n")
                    return True

            except Exception:
                logger.warning("Browser connection lost.")
                self._browser = None
                self._context = None
                self._page = None
                return False

        print("\n  Login timed out after 10 minutes.\n")
        self._close_browser()
        return False

    def _inject_saved_cookies(self):
        """把 cookies.json 中未过期的 cookie 注入浏览器上下文。

        持久化 profile 不保留会话 cookie(expires=0), 不注入则每次浏览器下载都要重新登录。
        """
        try:
            cookies = json.loads(Path(self.config.cookie_path).read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return
        now = time.time()
        usable = []
        for c in cookies:
            if not self._is_cookie_valid(c, now):
                continue
            c = dict(c)
            if not c.get("expires"):
                c.pop("expires", None)  # 会话 cookie: playwright 不接受 expires=0
            usable.append(c)
        if not usable:
            return
        try:
            self._context.add_cookies(usable)
            logger.info("Injected %d saved cookies into browser context", len(usable))
        except Exception as e:
            logger.warning("Failed to inject saved cookies: %s", e)

    def _reuse_live_context(self) -> bool:
        """已有存活的浏览器上下文则复用: 同线程重复启动 sync Playwright 会报 "Sync API inside the asyncio loop"。"""
        if self._context is None:
            return False
        try:
            self._context.pages  # 已关闭的上下文会抛异常
        except Exception:
            self._context = self._page = None
            return False
        if self._page is not None:
            try:
                self._page.close()
            except Exception:
                pass
        logger.info("Reusing live browser context")
        return True

    def _auto_login(self) -> bool:
        """用钥匙环账号密码自动登录统一认证(只试一次); 成功则保存 cookie。"""
        if time.time() - self._auto_login_failed_at < AUTO_LOGIN_COOLDOWN_S:
            logger.info("Auto-login failed recently; skipping (cooldown)")
            return False
        creds = load_credentials(self.config.school)
        if not creds:
            return False
        page = self._page
        page.goto(self._webvpn_base, wait_until="domcontentloaded")
        deadline = time.time() + AUTO_LOGIN_TIMEOUT_S
        submitted = False
        last = ""
        while time.time() < deadline:
            time.sleep(AUTO_LOGIN_POLL_S)
            if page.url != last:
                last = page.url
                logger.info("auto-login at: %s", last[:100])
            try:
                sso_btn = page.locator("button.sso:visible")  # EnLink 登录页的 "sso登录"
                if not submitted and sso_btn.count() and not has_password_form(page):
                    sso_btn.first.click()
                    continue
                if not submitted and fill_cas_form(page, *creds):
                    submitted = True
                    continue
                # 统一认证仍有效时点 sso 会直接进门户, 不一定经过表单
                if self._check_login_success(page.url, self._context.cookies()):
                    self._save_browser_cookies()
                    logger.info("WebVPN auto-login succeeded")
                    return True
            except Exception as e:  # 跳转中执行上下文被销毁等
                logger.debug("auto-login poll: %s", type(e).__name__)
        logger.warning("WebVPN auto-login did not complete (submitted=%s, last=%s)", submitted, page.url[:80])
        self._auto_login_failed_at = time.time()
        return False

    def _check_login_success(self, current_url: str, cookies: list[dict]) -> bool:
        """Return True if the browser has completed login for the current mode.

        Three detection cases:
        1. wrdvpn WebVPN: wengine_vpn_ticket cookie + on a *.webvpn.* host.
        2. EnLink (Sangfor, e.g. NJUPT): ENSSESSIONID cookie + back on gateway.
        3. Generic: URL left the CAS/SSO login flow and reached the gateway.
        """
        url_lower = current_url.lower()
        url_host = (urlparse(current_url).hostname or "").lower()

        # Case 1: wrdvpn session cookie + on the webvpn gateway
        has_webvpn_ticket = any(
            "webvpn" in c.get("domain", "").lower()
            and c.get("name", "").startswith("wengine_vpn_ticket")
            for c in cookies
        )
        if has_webvpn_ticket and "webvpn" in url_host:
            logger.info("Login confirmed (wrdvpn ticket). URL=%s", current_url[:60])
            return True

        # 仍在登录流程中：EnLink 登录页(/enlink/sso/login)本身就在网关域名下，
        # 且未认证时已下发 ENSSESSIONID/GUESTSESSIONID，必须先排除，否则误判成功
        on_login_page = any(
            marker in url_lower
            for marker in ("/login", "cas", "/oauth/", "/sso/", "/wayf", "/shibboleth")
        )
        if on_login_page:
            return False

        # Case 2: EnLink session cookie + back on the configured gateway
        if self._mode == "enlink":
            has_enlink_session = any(
                c.get("name", "") in ("ENSSESSIONID", "GUESTSESSIONID")
                for c in cookies
            )
            if has_enlink_session and self._webvpn_base in current_url:
                logger.info("Login confirmed (EnLink session). URL=%s", current_url[:60])
                return True

        # Case 3: left the login flow and reached the gateway
        is_gateway = (
            self._webvpn_base in current_url
            or "otrust" in url_lower
            or "/portal/" in url_lower
        )
        if is_gateway:
            logger.info("Login detected via URL. URL=%s", current_url[:60])
            return True
        return False

    def _save_browser_cookies(self):
        """Save cookies from CloakBrowser to file and load into requests session."""
        if not self._context:
            return

        cookies = self._context.cookies()
        # Normalize expires values: -1 (session) → 0
        for c in cookies:
            if c.get("expires", 0) < 0:
                c["expires"] = 0
        cookie_path = Path(self.config.cookie_path)
        cookie_path.write_text(
            json.dumps(cookies, indent=2, ensure_ascii=False), encoding="utf-8"
        )
        logger.info("Saved %d cookies to %s", len(cookies), cookie_path)

        # Also load into requests session
        for cookie in cookies:
            self.session.cookies.set(
                cookie["name"],
                cookie["value"],
                domain=cookie.get("domain", ""),
                path=cookie.get("path", "/"),
            )

    def _close_browser(self):
        """Close the CloakBrowser."""
        if self._context:
            try:
                self._context.close()
            except Exception:
                pass
        if self._browser:
            try:
                self._browser.close()
            except Exception:
                pass
        self._browser = None
        self._context = None
        self._page = None

    def fetch(self, url: str, **kwargs) -> requests.Response:
        """Fetch a URL through the WebVPN, EasyConnect, or proxy session.

        Routing priority:
        1. SOCKS5 proxy (if proxy_url configured) — direct fetch
        2. EasyConnect gateway (if school_type is easyconnect) — fetch via gateway
        3. WebVPN — convert URL and fetch via WebVPN
        """
        kwargs.setdefault("timeout", 30)
        kwargs.setdefault("allow_redirects", True)

        # If SOCKS5 proxy is configured (e.g. zju-connect), use it directly
        if self.config.proxy_url:
            return self.session.get(url, **kwargs)

        # WebVPN mode: convert URL
        if self._webvpn_base in url:
            proxied = url
        else:
            proxied = self.convert_url(url)

        return self.session.get(proxied, **kwargs)

    def close(self):
        """Clean up resources."""
        self._close_browser()
        if self._session:
            self._session.close()
            self._session = None


class EZProxyAuth:
    """Manages EZproxy authentication and URL proxying.

    EZproxy works by prepending a proxy URL prefix to the target URL.
    Example: http://eproxy.lib.hku.hk/login?url=https://www.nature.com/...
    """

    def __init__(
        self,
        config: Config | None = None,
        proxy_base: str = "",
    ):
        self.config = config or Config()
        self.config.ensure_dirs()
        self._proxy_base = proxy_base or self.config.ezproxy_base_url
        self._session: requests.Session | None = None
        self._browser = None
        self._context = None
        self._page = None

    @property
    def browser_context(self):
        """Get the live CloakBrowser context (if browser session is active)."""
        return self._context

    @property
    def session(self) -> requests.Session:
        if self._session is None:
            self._session = requests.Session()
            self._session.headers.update({
                "User-Agent": (
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) "
                    "Chrome/120.0.0.0 Safari/537.36"
                )
            })
        return self._session

    def login(self, force: bool = False) -> bool:
        """Ensure we have a valid EZproxy session."""
        if not force and self._try_load_cookies():
            logger.info("Loaded saved EZproxy cookies.")
            return True

        logger.info("No valid EZproxy session. Opening browser for login...")
        return self._browser_login()

    def _try_load_cookies(self) -> bool:
        """Try to load cookies from file and validate them."""
        cookie_path = Path(self.config.cookie_path)
        if not cookie_path.exists():
            return False

        try:
            cookies = json.loads(cookie_path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError) as e:
            logger.warning("Failed to read cookies: %s", e)
            return False

        for cookie in cookies:
            self.session.cookies.set(
                cookie["name"],
                cookie["value"],
                domain=cookie.get("domain", ""),
                path=cookie.get("path", "/"),
            )

        return self._validate_session()

    def _validate_session(self) -> bool:
        """Check if the current EZproxy session is still valid."""
        try:
            resp = self.session.get(self._proxy_base + TEST_URL, timeout=15, allow_redirects=True)
            if "login" in resp.url.lower() or "cas" in resp.url.lower():
                return False
            return resp.status_code == 200
        except requests.RequestException:
            return False

    def _browser_login(self) -> bool:
        """Open CloakBrowser for manual EZproxy login."""
        if not _HAS_CLOAKBROWSER:
            logger.error("cloakbrowser not installed. Run: pip install cloakbrowser")
            return False

        try:
            self._browser = launch(
                headless=False, humanize=True,
                args=BROWSER_ARGS,
            )
            self._context = self._browser.new_context()
            self._page = self._context.new_page()
        except Exception as e:
            logger.error("Failed to start CloakBrowser: %s", e)
            return False

        self._page.goto(self._proxy_base + TEST_URL, wait_until="domcontentloaded")

        print("\n" + "=" * 60)
        print(f"  Please log in at the EZproxy page.")
        print("  The tool will detect when login is complete.")
        print("=" * 60 + "\n")

        max_wait = 600
        poll_interval = 3
        elapsed = 0
        last_url = ""

        while elapsed < max_wait:
            time.sleep(poll_interval)
            elapsed += poll_interval

            try:
                # Check if user closed the browser
                if not self._context.pages:
                    logger.info("Browser closed by user.")
                    self._browser = None
                    self._context = None
                    self._page = None
                    return False

                current_url = self._page.url

                if current_url != last_url:
                    logger.info("Browser URL: %s", current_url)
                    last_url = current_url

                # Detection: left login page and on a publisher page
                on_login = "login" in current_url.lower() or "cas" in current_url.lower()
                if not on_login and self._proxy_base not in current_url:
                    logger.info("EZproxy login detected! URL: %s", current_url)
                    self._save_browser_cookies()
                    print("\n  Login successful! Cookies saved. Browser kept alive for PDF download.\n")
                    return True

            except Exception:
                logger.warning("Browser connection lost.")
                self._browser = None
                self._context = None
                self._page = None
                return False

        print("\n  Login timed out after 10 minutes.\n")
        self._close_browser()
        return False

    def _save_browser_cookies(self):
        """Save cookies from CloakBrowser to file."""
        if not self._context:
            return
        cookies = self._context.cookies()
        cookie_path = Path(self.config.cookie_path)
        cookie_path.write_text(
            json.dumps(cookies, indent=2, ensure_ascii=False), encoding="utf-8"
        )
        logger.info("Saved %d cookies to %s", len(cookies), cookie_path)

        for cookie in cookies:
            self.session.cookies.set(
                cookie["name"],
                cookie["value"],
                domain=cookie.get("domain", ""),
                path=cookie.get("path", "/"),
            )

    def _close_browser(self):
        if self._browser:
            try:
                self._browser.close()
            except Exception:
                pass
            self._browser = None
            self._context = None
            self._page = None

    def get_proxied_url(self, url: str) -> str:
        """Wrap a URL with the EZproxy prefix."""
        # Don't double-proxy
        if self._proxy_base and self._proxy_base.rstrip("/").split("//")[-1].split("/")[0] in url:
            return url
        return self._proxy_base + url

    def fetch(self, url: str, **kwargs) -> requests.Response:
        """Fetch a URL through the EZproxy."""
        kwargs.setdefault("timeout", 30)
        kwargs.setdefault("allow_redirects", True)
        proxied = self.get_proxied_url(url)
        return self.session.get(proxied, **kwargs)

    def close(self):
        self._close_browser()
        if self._session:
            self._session.close()
            self._session = None
