"""隧道监管: 取 token → 启动 openenlink connect → 健康检查 → 失效时带退避重启。

token 只经子进程 stdin 传递(不进 argv/日志/文件)。同一账号可能只允许一个客户端会话,
所以失败重启有退避(≥60s, 封顶 10 分钟), 只有稳定运行过的隧道断开后才快速重连一次。
"""

import ctypes
import logging
import shlex
import signal
import subprocess
import threading
import time
from dataclasses import dataclass, field
from typing import Callable
from urllib.parse import urlparse

from . import tunnel
from .tunnel import TunnelError, TunnelRules

logger = logging.getLogger(__name__)

DEFAULT_LISTEN_PORT = 1088
STABLE_S = 60  # 存活超过此时长视为稳定, 断开后快速重连
QUICK_RESTART_S = 5
MIN_BACKOFF_S = 60
MAX_BACKOFF_S = 600
START_TIMEOUT_S = 45
START_POLL_S = 2
HEALTH_INTERVAL_S = 30
HEALTH_FAILS = 3  # 连续探测失败次数达到此值即重启
TERM_TIMEOUT_S = 10
REJECT_MARKER = "rejected authentication"
CHILD_LOG_LEVEL = "warn"
PR_SET_PDEATHSIG = 1


def next_delay(prev_delay: float, lived_s: float) -> float:
    """下一次重启前的等待秒数。"""
    if lived_s >= STABLE_S:
        return QUICK_RESTART_S
    return min(max(prev_delay * 2, MIN_BACKOFF_S), MAX_BACKOFF_S)


def listen_port(proxy_url: str) -> int:
    return urlparse(proxy_url or tunnel.DEFAULT_PROXY_URL).port or DEFAULT_LISTEN_PORT


def build_command(config, rules: TunnelRules) -> list[str]:
    """openenlink connect 命令行(不含 token)。"""
    prefix = shlex.split(config.tunnel_command or "")
    if not prefix:
        raise TunnelError("未配置 tunnel_command(openenlink 启动命令)")
    cmd = prefix + ["connect", "--gateway", f"{rules.host}:{rules.port}", "--user", rules.user,
                    "--port", str(listen_port(config.tunnel_proxy_url)),
                    "--log-level", CHILD_LOG_LEVEL]
    return cmd + (["--dns", rules.dns] if rules.dns else [])


def _die_with_parent() -> None:
    """Linux: 监管进程被强杀时子进程随之收到 SIGTERM, 避免孤儿进程占住代理端口。"""
    try:
        libc = ctypes.CDLL("libc.so.6", use_errno=True)
        libc.prctl(PR_SET_PDEATHSIG, signal.SIGTERM)
    except OSError:
        pass


def spawn_child(cmd: list[str], token: str) -> subprocess.Popen:
    """启动子进程并经 stdin 交付 token 后关闭 stdin。"""
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, text=True, preexec_fn=_die_with_parent)
    try:
        proc.stdin.write(token)
        proc.stdin.close()
    except OSError:  # 子进程启动即退出; 由监管循环按 "died" 处理
        logger.warning("openenlink exited before receiving the token")
    return proc


@dataclass
class Deps:
    """可注入的副作用, 单测用假实现替换。"""
    spawn: Callable[[list[str], str], subprocess.Popen] = spawn_child
    probe: Callable[[str], bool] = tunnel.probe
    clock: Callable[[], float] = time.monotonic
    on_state: Callable[[dict], None] = field(default=lambda state: None)


class Supervisor:
    """单个隧道子进程的生命周期管理; run() 阻塞直到 stop 被置位。"""

    def __init__(self, config, rules_source: Callable[[bool], TunnelRules], deps: Deps | None = None):
        self._config = config
        self._rules_source = rules_source
        self._deps = deps or Deps()
        self._stop = threading.Event()
        self._rejected = False
        self.restarts = 0

    def stop(self) -> None:
        self._stop.set()

    def run(self) -> None:
        delay, force = 0.0, False
        while not self._stop.is_set():
            started = self._deps.clock()
            outcome = self._cycle(force)
            if self._stop.is_set():
                break
            force = outcome == "rejected"  # token 被拒: 下次强制重新登录拿新 token
            delay = next_delay(delay, self._deps.clock() - started)
            self.restarts += 1
            logger.warning("Tunnel %s; restarting in %.0fs", outcome, delay)
            self._report("backoff", outcome)
            self._stop.wait(delay)
        self._report("stopped", "")

    def _cycle(self, force: bool) -> str:
        try:
            rules = self._rules_source(force)
            proc = self._deps.spawn(build_command(self._config, rules), rules.token)
        except (TunnelError, OSError) as e:
            logger.error("Tunnel start failed: %s", e)
            return "start_failed"
        self._rejected = False
        threading.Thread(target=self._pump, args=(proc,), daemon=True).start()
        try:
            return self._watch(proc)
        finally:
            _terminate(proc)

    def _pump(self, proc) -> None:
        """转发子进程输出到日志, 并识别握手被拒(token 失效)。"""
        for line in proc.stdout or ():
            line = line.rstrip()
            if REJECT_MARKER in line.lower():
                self._rejected = True
            logger.info("openenlink: %s", line)

    def _exit_outcome(self, proc) -> str | None:
        if proc.poll() is None:
            return None
        time.sleep(0.2)  # 让输出转发线程读完最后几行
        return "rejected" if self._rejected else "died"

    def _watch(self, proc) -> str:
        proxy_url = self._config.tunnel_proxy_url or tunnel.DEFAULT_PROXY_URL
        deadline = self._deps.clock() + START_TIMEOUT_S
        while not self._deps.probe(proxy_url):
            if self._stop.wait(START_POLL_S):
                return "stopped"
            outcome = self._exit_outcome(proc)
            if outcome:
                return outcome
            if self._deps.clock() > deadline:
                return "start_timeout"
        self._report("up", "")
        fails = 0
        while not self._stop.wait(HEALTH_INTERVAL_S):
            outcome = self._exit_outcome(proc)
            if outcome:
                return outcome
            fails = 0 if self._deps.probe(proxy_url) else fails + 1
            if fails >= HEALTH_FAILS:
                return "unhealthy"
        return "stopped"

    def _report(self, state: str, detail: str) -> None:
        self._deps.on_state({"state": state, "detail": detail, "restarts": self.restarts,
                             "since": time.time()})


def _terminate(proc) -> None:
    if proc.poll() is not None:
        return
    proc.terminate()
    try:
        proc.wait(timeout=TERM_TIMEOUT_S)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()
