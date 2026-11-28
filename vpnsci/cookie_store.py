"""cookie 文件(~/.vpnsci/cookies.json)与浏览器上下文之间的读写。"""

import json
import logging
import time
from pathlib import Path

logger = logging.getLogger(__name__)


def inject_saved_cookies(ctx, cookie_path: str) -> None:
    """注入 WebVPN 登录时保存的 cookie(含统一认证 tgc), 用于免密 SSO。"""
    try:
        cookies = json.loads(Path(cookie_path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return
    now = time.time()
    usable = []
    for c in cookies:
        expires = c.get("expires") or 0
        if expires and expires < now:
            continue
        c = {k: v for k, v in c.items() if k != "expires" or v}
        usable.append(c)
    if usable:
        try:
            ctx.add_cookies(usable)
        except Exception as e:
            logger.warning("Failed to inject saved cookies: %s", e)


def merge_saved_cookies(cookie_path: str, fresh: list[dict], domain_suffix: str) -> int:
    """把 fresh 中属于 domain_suffix 的 cookie 合并进 cookie 文件(同名同域覆盖)。"""
    path = Path(cookie_path)
    try:
        saved = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        saved = []
    picked = [dict(c, expires=max(c.get("expires", 0), 0)) for c in fresh
              if c.get("domain", "").lstrip(".").endswith(domain_suffix)]
    keys = {(c["name"], c.get("domain"), c.get("path")) for c in picked}
    merged = [c for c in saved if (c["name"], c.get("domain"), c.get("path")) not in keys] + picked
    path.write_text(json.dumps(merged, indent=2, ensure_ascii=False), encoding="utf-8")
    return len(picked)
