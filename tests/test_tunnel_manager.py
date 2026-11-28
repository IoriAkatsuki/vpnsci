"""隧道监管: 退避、命令行、重启与 token 失效处理(假进程, 不触网)。"""

import threading

import pytest

from vpnsci import tunnel_manager as tm
from vpnsci.config import Config
from vpnsci.tunnel import TunnelError, TunnelRules

FAKE_TOKEN = "00000000-1111-2222-3333-444444444444"
RULES = TunnelRules(host="gw.example", port=8443, user="B1", dns="10.10.240.10", token=FAKE_TOKEN)
CONFIG = Config(tunnel_enabled=True, tunnel_command="node /x/cli.ts")


@pytest.mark.parametrize("prev,lived,expected", [
    (0, 0, tm.MIN_BACKOFF_S), (tm.MIN_BACKOFF_S, 1, 2 * tm.MIN_BACKOFF_S),
    (tm.MAX_BACKOFF_S, 1, tm.MAX_BACKOFF_S), (tm.MAX_BACKOFF_S, tm.STABLE_S, tm.QUICK_RESTART_S),
    (tm.QUICK_RESTART_S, 1, tm.MIN_BACKOFF_S)])
def test_next_delay(prev, lived, expected):
    assert expected == tm.next_delay(prev, lived)


def test_build_command_has_no_token():
    cmd = tm.build_command(CONFIG, RULES)
    assert ["node", "/x/cli.ts", "connect", "--gateway", "gw.example:8443", "--user", "B1"] == cmd[:7]
    assert ["--dns", "10.10.240.10"] == cmd[-2:]
    assert "1088" == cmd[cmd.index("--port") + 1]
    assert all(FAKE_TOKEN not in part for part in cmd)


def test_build_command_requires_tunnel_command():
    with pytest.raises(TunnelError):
        tm.build_command(Config(), RULES)


def test_listen_port():
    assert 1088 == tm.listen_port("")
    assert 2000 == tm.listen_port("socks5h://127.0.0.1:2000")


class _Proc:
    """可控的假子进程: exit_after 次 poll 后退出, 输出 lines。"""

    def __init__(self, lines=(), exit_after=None):
        self.stdout = iter(lines)
        self._polls, self._exit_after, self.code = 0, exit_after, None

    def poll(self):
        self._polls += 1
        if self.code is None and self._exit_after is not None and self._polls > self._exit_after:
            self.code = 1
        return self.code

    def terminate(self):
        self.code = -15

    def wait(self, timeout=None):
        return self.code

    def kill(self):
        self.code = -9


@pytest.fixture(autouse=True)
def fast_timers(monkeypatch, request):
    if request.node.name.startswith("test_next_delay"):
        return  # 退避表用真实常量校验
    for name, value in [("START_POLL_S", 0.001), ("HEALTH_INTERVAL_S", 0.001),
                        ("MIN_BACKOFF_S", 0.001), ("MAX_BACKOFF_S", 0.002),
                        ("QUICK_RESTART_S", 0.001), ("START_TIMEOUT_S", 0.05)]:
        monkeypatch.setattr(tm, name, value)
    monkeypatch.setattr(tm.time, "sleep", lambda s: None)


def _run(procs, probe, rules_source=None, cycles=2):
    """跑到第 cycles 次取规则时停止; 返回 (取规则时的 force 列表, spawn 收到的 token 列表)。"""
    forces, tokens, states = [], [], []
    sup = None

    def source(force):
        forces.append(force)
        if len(forces) > cycles:
            sup.stop()
            raise TunnelError("stop")
        return rules_source(force) if rules_source else RULES

    def spawn(cmd, token):
        tokens.append(token)
        return procs.pop(0)

    sup = tm.Supervisor(CONFIG, source, tm.Deps(spawn=spawn, probe=probe, on_state=states.append))
    t = threading.Thread(target=sup.run)
    t.start()
    t.join(timeout=10)
    assert not t.is_alive()
    return forces, tokens, states


def test_dead_process_is_restarted_with_fresh_rules():
    forces, tokens, states = _run([_Proc(exit_after=3), _Proc(exit_after=3)], probe=lambda p: True)
    assert [False, False, False] == forces
    assert [FAKE_TOKEN, FAKE_TOKEN] == tokens
    assert "up" in [s["state"] for s in states]
    assert "stopped" == states[-1]["state"]


def test_rejected_token_forces_relogin():
    lines = ["Gateway rejected authentication: 0001\n"]
    forces, _, states = _run([_Proc(lines, exit_after=0), _Proc(exit_after=0)], probe=lambda p: False)
    assert [False, True, False] == forces
    assert "rejected" == [s for s in states if s["state"] == "backoff"][0]["detail"]


def test_unhealthy_tunnel_is_restarted():
    calls = []

    def probe(p):
        calls.append(p)
        return len(calls) == 1  # 启动时健康, 之后一直失败

    _, _, states = _run([_Proc()], probe=probe, cycles=1)
    assert "unhealthy" == [s for s in states if s["state"] == "backoff"][0]["detail"]


def test_unhealthy_process_gets_terminated():
    proc = _Proc()
    probes = iter([True, False, False, False])
    _run([proc], probe=lambda p: next(probes, False), cycles=1)
    assert -15 == proc.code


def test_start_failure_backs_off_without_spawning():
    def bad(force):
        raise TunnelError("portal down")
    forces, tokens, _ = _run([], probe=lambda p: True, rules_source=bad)
    assert [] == tokens
    assert 3 == len(forces)


def test_start_timeout_when_never_healthy():
    proc = _Proc()
    _, _, states = _run([proc], probe=lambda p: False, cycles=1)
    assert "start_timeout" == [s for s in states if s["state"] == "backoff"][0]["detail"]
    assert -15 == proc.code
