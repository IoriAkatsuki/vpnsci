"""隧道服务: 单实例锁、状态文件、后台启动/停止(供 `vpnsci tunnel ...` 与 systemd 用户单元)。"""

import fcntl
import json
import logging
import os
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

from . import tunnel
from .config import DEFAULT_BASE_DIR, Config
from .tunnel_manager import Supervisor, Deps

logger = logging.getLogger(__name__)

LOCK_FILE = DEFAULT_BASE_DIR / "tunnel.lock"
STATE_FILE = DEFAULT_BASE_DIR / "tunnel-state.json"
LOG_FILE = DEFAULT_BASE_DIR / "tunnel.log"
UNIT_NAME = "vpnsci-tunnel.service"
UNIT_FILE = Path.home() / ".config/systemd/user" / UNIT_NAME
LOG_MAX_BYTES = 2_000_000
STOP_TIMEOUT_S = 20
STOP_POLL_S = 0.5
SYSTEMCTL_TIMEOUT_S = 30


def _write_state(state: dict) -> None:
    state = {**state, "pid": os.getpid()}
    tmp = STATE_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
    tmp.replace(STATE_FILE)


def read_state() -> dict:
    try:
        return json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _try_lock():
    """拿到单实例锁返回文件对象; 已被其它监管进程持有时返回 None。"""
    LOCK_FILE.parent.mkdir(parents=True, exist_ok=True)
    fh = open(LOCK_FILE, "a+")
    try:
        fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        fh.close()
        return None
    return fh


def is_running() -> bool:
    fh = _try_lock()
    if fh is None:
        return True
    fh.close()
    return False


def _setup_file_logging() -> None:
    if LOG_FILE.exists() and LOG_FILE.stat().st_size > LOG_MAX_BYTES:
        LOG_FILE.replace(LOG_FILE.with_suffix(".log.1"))
    handler = logging.FileHandler(LOG_FILE, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    root = logging.getLogger()
    root.addHandler(handler)
    root.setLevel(logging.INFO)


def _rules_source(config: Config):
    """复用同一个门户 auth 对象取 token(钥匙环无头自动登录, 不弹窗)。"""
    from .fetcher import PaperFetcher
    auth = PaperFetcher(config, interactive=False).auth

    def source(force: bool):
        try:
            return tunnel.fetch_rules(auth, force_login=force)
        finally:
            auth.close()  # 释放强制登录时启动的浏览器; 下次从 cookie 文件恢复会话
    return source


def run_forever(config: Config) -> int:
    """前台运行监管循环; 返回进程退出码。"""
    lock = _try_lock()
    if lock is None:
        print("Tunnel supervisor already running.", file=sys.stderr)
        return 1
    _setup_file_logging()
    sup = Supervisor(config, _rules_source(config), Deps(on_state=_write_state))
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: sup.stop())
    try:
        sup.run()
    finally:
        _write_state({"state": "stopped", "detail": "", "restarts": sup.restarts, "since": time.time()})
        lock.close()
    return 0


def _systemctl(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["systemctl", "--user", *args], capture_output=True, text=True,
                          timeout=SYSTEMCTL_TIMEOUT_S)


def _use_systemd() -> bool:
    return UNIT_FILE.exists() and shutil.which("systemctl") is not None


def start() -> str:
    """后台启动监管进程(有用户单元则交给 systemd)。"""
    if is_running():
        return "already running"
    if _use_systemd():
        res = _systemctl("start", UNIT_NAME)
        return "started (systemd)" if res.returncode == 0 else f"systemctl failed: {res.stderr.strip()}"
    launcher = Path(sys.executable).with_name("vpnsci")
    cmd = [str(launcher), "tunnel", "run"] if launcher.exists() else [sys.executable, "-m", "vpnsci.cli", "tunnel", "run"]
    subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL, start_new_session=True)
    return "started (detached)"


def stop() -> str:
    """停止监管进程(它会先停掉 openenlink 子进程)。"""
    if _use_systemd() and _systemctl("is-active", "--quiet", UNIT_NAME).returncode == 0:
        res = _systemctl("stop", UNIT_NAME)
        return "stopped (systemd)" if res.returncode == 0 else f"systemctl failed: {res.stderr.strip()}"
    pid = read_state().get("pid")
    if not is_running() or not pid:
        return "not running"
    os.kill(int(pid), signal.SIGTERM)
    deadline = time.monotonic() + STOP_TIMEOUT_S
    while is_running() and time.monotonic() < deadline:
        time.sleep(STOP_POLL_S)
    return "stopped" if not is_running() else "stop timed out"


def status(config: Config) -> dict:
    proxy_url = config.tunnel_proxy_url or tunnel.DEFAULT_PROXY_URL
    return {"enabled": config.tunnel_enabled, "supervisor_running": is_running(),
            **{k: v for k, v in read_state().items() if k in ("state", "detail", "restarts", "pid")},
            "proxy": proxy_url, "healthy": tunnel.probe(proxy_url)}
