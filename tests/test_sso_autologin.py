"""统一认证自动登录: 钥匙环读写与表单填写(不触网, 不真正调用钥匙环)。"""

import subprocess

from vpnsci import sso_autologin
from vpnsci.sso_autologin import fill_cas_form, load_credentials, save_credentials


def test_no_secret_tool_returns_none(monkeypatch):
    monkeypatch.setattr(sso_autologin.shutil, "which", lambda name: None)
    assert None is load_credentials("南京邮电大学")


def test_empty_school_returns_none():
    assert None is load_credentials("")


def _fake_run(store):
    def run(cmd, input=None, capture_output=True, text=True, timeout=0):
        attrs = dict(zip(cmd[2::2], cmd[3::2])) if cmd[1] == "lookup" else {}
        if cmd[1] == "store":
            kind = cmd[cmd.index("kind") + 1]
            store[kind] = input
            return subprocess.CompletedProcess(cmd, 0, "", "")
        value = store.get(attrs.get("kind"))
        return subprocess.CompletedProcess(cmd, 0 if value else 1, value or "", "")
    return run


def test_save_then_load_roundtrip(monkeypatch):
    store = {}
    monkeypatch.setattr(sso_autologin.shutil, "which", lambda name: "/bin/secret-tool")
    monkeypatch.setattr(sso_autologin.subprocess, "run", _fake_run(store))
    assert True is save_credentials("南京邮电大学", "student01", "pw")
    assert ("student01", "pw") == load_credentials("南京邮电大学")


def test_missing_password_returns_none(monkeypatch):
    monkeypatch.setattr(sso_autologin.shutil, "which", lambda name: "/bin/secret-tool")
    monkeypatch.setattr(sso_autologin.subprocess, "run", _fake_run({"username": "u"}))
    assert None is load_credentials("南京邮电大学")


class _Loc:
    def __init__(self, page, sel):
        self.page, self.sel = page, sel

    @property
    def first(self):
        return self

    def count(self):
        return 1 if "password" in self.sel and self.page.has_form else 0

    def fill(self, v):
        self.page.filled.append(v)

    def click(self):
        self.page.clicked = True


class _Page:
    def __init__(self, has_form):
        self.has_form, self.filled, self.clicked = has_form, [], False

    def locator(self, sel):
        return _Loc(self, sel)


def test_fill_cas_form_submits():
    page = _Page(True)
    assert True is fill_cas_form(page, "u", "p")
    assert (["u", "p"], True) == (page.filled, page.clicked)


def test_fill_cas_form_without_form_does_nothing():
    page = _Page(False)
    assert False is fill_cas_form(page, "u", "p")
    assert ([], False) == (page.filled, page.clicked)
