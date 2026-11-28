"""学校统一认证(CAS)无头自动登录。

账号密码存于系统钥匙环(libsecret, 经 secret-tool), 不写入任何明文文件或日志。
WebVPN 会话/统一认证票据过期时自动填表登录, 免去人工; 每次登录流程只尝试一次,
失败(密码错误/出现验证码)即回报 needs_login, 避免反复尝试导致账号被锁。
"""

import logging
import shutil
import subprocess

logger = logging.getLogger(__name__)

SECRET_TOOL = "secret-tool"
SERVICE = "vpnsci"
SECRET_TOOL_TIMEOUT_S = 15
USERNAME_SELECTOR = "input[name=username]:visible, input[type=text]:visible"
PASSWORD_SELECTOR = "input[type=password]:visible"
SUBMIT_SELECTOR = "button:has-text('登录'):visible, input[type=submit]:visible, button[type=submit]:visible"


def _secret_cmd(args: list[str], stdin: str | None = None) -> str | None:
    if not shutil.which(SECRET_TOOL):
        return None
    try:
        r = subprocess.run([SECRET_TOOL, *args], input=stdin, capture_output=True,
                           text=True, timeout=SECRET_TOOL_TIMEOUT_S)
    except (OSError, subprocess.TimeoutExpired) as e:
        logger.warning("secret-tool failed: %s", type(e).__name__)
        return None
    return r.stdout if r.returncode == 0 else None


def _attrs(school: str, kind: str) -> list[str]:
    return ["service", SERVICE, "school", school, "kind", kind]


def save_credentials(school: str, username: str, password: str) -> bool:
    """存入钥匙环; 成功返回 True。"""
    for kind, value in (("username", username), ("password", password)):
        out = _secret_cmd(["store", f"--label=vpnsci {school} {kind}", *_attrs(school, kind)], stdin=value)
        if out is None:
            return False
    return True


def load_credentials(school: str) -> tuple[str, str] | None:
    """从钥匙环读取 (username, password); 未保存或钥匙环不可用时返回 None。"""
    if not school:
        return None
    user = _secret_cmd(["lookup", *_attrs(school, "username")])
    pw = _secret_cmd(["lookup", *_attrs(school, "password")])
    if not user or not pw:
        return None
    return user.rstrip("\n"), pw.rstrip("\n")


def has_password_form(page) -> bool:
    try:
        return page.locator(PASSWORD_SELECTOR).count() > 0
    except Exception:
        return False


def fill_cas_form(page, username: str, password: str) -> bool:
    """填写当前页的统一认证表单并提交; 页面上没有表单时返回 False。"""
    if not has_password_form(page):
        return False
    try:
        page.locator(USERNAME_SELECTOR).first.fill(username)
        page.locator(PASSWORD_SELECTOR).first.fill(password)
        page.locator(SUBMIT_SELECTOR).first.click()
    except Exception as e:
        logger.warning("CAS auto-login form fill failed: %s", type(e).__name__)
        return False
    logger.info("Submitted CAS login form for stored user")
    return True
