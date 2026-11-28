"""易安联(Enlink)隧道: 取隧道规则、健康探测与路由判定。

隧道由 openenlink `connect` 子命令提供本地 SOCKS5/HTTP 代理, 出版商流量经此代理从学校 IP 出,
TLS 指纹是本地客户端自己的(不再是 WebVPN 反代的服务端指纹)。
进程监管见 tunnel_manager.py; 本模块只含无副作用(或可注入)的逻辑, 便于单测。
"""

import base64
import json
import logging
import time
from dataclasses import dataclass, field
from typing import Callable

import requests

logger = logging.getLogger(__name__)

DEFAULT_PROXY_URL = "socks5h://127.0.0.1:1088"
RULES_PATH = "/enlink/api/client/user/terminal/rules/{uid}"
RULES_TIMEOUT_S = 20
DEFAULT_GATEWAY_PORT = 443
# 探测用校内站点: 只经隧道可达且很快; www.cloudflare.com 经学校国际出口实测约一半超时, 不适合做存活判据
PROBE_URL = "https://i.njupt.edu.cn/"
PROBE_TIMEOUT_S = 10
PROBE_ATTEMPTS = 2
SERVER_ERROR = 500
HEALTH_TTL_S = 60
MAX_FIELD_BYTES = 255


class TunnelError(RuntimeError):
    """取隧道规则或启动隧道失败(消息不含任何凭据)。"""


@dataclass(frozen=True)
class TunnelRules:
    host: str
    port: int
    user: str
    dns: str = ""
    token: str = field(default="", repr=False)  # 机密: 不进 repr/日志


def parse_server(raw: str) -> list[tuple[str, int]]:
    """解析 "host:port||ip:port||443"; 纯端口项沿用上一个主机。"""
    out: list[tuple[str, int]] = []
    for part in (raw or "").split("||"):
        part = part.strip()
        if not part:
            continue
        host, sep, port_text = part.rpartition(":")
        if not sep:
            if part.isdigit() and out:
                out.append((out[-1][0], int(part)))
            continue
        port = int(port_text) if port_text.isdigit() and int(port_text) > 0 else DEFAULT_GATEWAY_PORT
        if host:
            out.append((host.strip("[]"), port))
    return out


def _gateway_dns(data: dict) -> str:
    """gateway_list[0].dns(键名大小写各版本不一); 网关握手下发的 127.0.0.1 不应答, 必须用它。"""
    gateways = data.get("gateway_list") or []
    if not gateways or not isinstance(gateways[0], dict):
        return ""
    gw = gateways[0]
    status = gw.get("internalDNSResolveStatus", gw.get("internalDnsResolveStatus"))
    return str(gw.get("dns") or "") if str(status).lower() == "true" else ""


def parse_rules(data: dict, user: str) -> TunnelRules:
    """从 terminal/rules 的 data 部分解析网关、DNS 与 token。"""
    if not isinstance(data, dict):
        raise TunnelError("terminal/rules 返回格式异常")
    if data.get("spa_status") is True:
        raise TunnelError("网关要求 SPA 敲门, 暂不支持")
    token = str(data.get("token") or "")
    if not token:
        raise TunnelError("terminal/rules 未返回 token(账号可能被其它会话占用)")
    if len(token.encode()) > MAX_FIELD_BYTES or not user:
        raise TunnelError("token 或用户名长度异常")
    gateways = data.get("gateway_list") or []
    raw = gateways[0].get("ip", "") if gateways and isinstance(gateways[0], dict) else ""
    servers = parse_server(raw) or parse_server(str(data.get("server") or ""))
    if not servers:
        raise TunnelError("terminal/rules 未给出网关地址")
    host, port = servers[0]
    return TunnelRules(host=host, port=port, user=user, dns=_gateway_dns(data), token=token)


def client_identity(session: requests.Session) -> tuple[str, str]:
    """门户 cookie clientInfo(base64 JSON) → (userId, username)。"""
    raw = session.cookies.get("clientInfo") or ""
    if not raw:
        raise TunnelError("门户会话缺少 clientInfo cookie")
    try:
        info = json.loads(base64.b64decode(raw + "=" * (-len(raw) % 4)))
    except (ValueError, TypeError) as e:
        raise TunnelError("clientInfo cookie 无法解析") from e
    uid, user = str(info.get("userId") or ""), str(info.get("username") or "")
    if not uid or not user:
        raise TunnelError("clientInfo 缺少 userId/username")
    return uid, user


def fetch_rules(auth, force_login: bool = False) -> TunnelRules:
    """用门户会话(钥匙环无头自动登录)取隧道规则; auth 为 WebVPNAuth。"""
    if auth.config.proxy_url:
        raise TunnelError("隧道模式要求 proxy_url 为空(门户登录不能被代理短路)")
    if not auth.login(force=force_login):
        raise TunnelError("门户登录失败(需要人工登录时请先运行 vpnsci login)")
    uid, user = client_identity(auth.session)
    base = auth.config.webvpn_base_url.rstrip("/")
    try:
        resp = auth.session.get(base + RULES_PATH.format(uid=uid), timeout=RULES_TIMEOUT_S,
                                headers={"Accept": "application/json"}, allow_redirects=False)
        body = resp.json()
    except (requests.RequestException, ValueError) as e:
        raise TunnelError(f"terminal/rules 请求失败: {type(e).__name__}") from e
    if str(body.get("code")) != "200":
        raise TunnelError(f"terminal/rules 返回 code={body.get('code')}")
    return parse_rules(body.get("data") or {}, user)


def browser_proxy(proxy_url: str) -> str:
    """Chromium/FlareSolverr 不认 socks5h; socks5 在 Chromium 中本就走代理端解析。"""
    return proxy_url.replace("socks5h://", "socks5://", 1)


def probe(proxy_url: str, timeout: float = PROBE_TIMEOUT_S) -> bool:
    """经代理请求校内页面; 任一次得到非 5xx 响应即视为隧道可用。"""
    proxies = {"http": proxy_url, "https": proxy_url}
    for _ in range(PROBE_ATTEMPTS):
        try:
            resp = requests.get(PROBE_URL, proxies=proxies, timeout=timeout, allow_redirects=False)
            if resp.status_code < SERVER_ERROR:
                return True
        except requests.RequestException as e:
            logger.debug("Tunnel probe failed: %s", type(e).__name__)
    return False


class HealthCache:
    """带 TTL 的健康结果缓存, 避免每次 fetch 都探测。"""

    def __init__(self, check: Callable[[str], bool] = probe,
                 clock: Callable[[], float] = time.monotonic, ttl: float = HEALTH_TTL_S):
        self._check, self._clock, self._ttl = check, clock, ttl
        self._result: tuple[str, bool, float] | None = None

    def healthy(self, proxy_url: str) -> bool:
        now = self._clock()
        if self._result and self._result[0] == proxy_url and now - self._result[2] < self._ttl:
            return self._result[1]
        ok = self._check(proxy_url)
        self._result = (proxy_url, ok, now)
        return ok

    def invalidate(self) -> None:
        self._result = None


def active_proxy(config, health: HealthCache) -> str:
    """隧道启用且健康时返回 requests 用的代理 URL, 否则返回空串(走原 WebVPN 路径)。"""
    if not getattr(config, "tunnel_enabled", False):
        return ""
    proxy_url = config.tunnel_proxy_url or DEFAULT_PROXY_URL
    if health.healthy(proxy_url):
        return proxy_url
    logger.warning("Tunnel enabled but unhealthy; falling back to WebVPN for this fetch.")
    return ""
