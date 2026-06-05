"""EnLink (Sangfor) WebVPN URL conversion — golden-vector regression tests.

参照向量来自南邮浏览器扩展 bg.js 的 buildVpnUrl()（AES-CBC + PKCS7,
key=iv="CASB2021EnLink!!", host="www.nature.com" -> 已实测 hex）。
"""

from vpnsci.auth import WebVPNAuth
from vpnsci.config import Config

ENLINK_KEY = b"CASB2021EnLink!!"
NJUPT_BASE = "https://vpn.njupt.edu.cn:8443"


def _enlink_auth() -> WebVPNAuth:
    cfg = Config(webvpn_base_url=NJUPT_BASE)
    return WebVPNAuth(cfg, key=ENLINK_KEY, iv=ENLINK_KEY, mode="enlink")


def test_enlink_known_host_vector():
    """www.nature.com 的密文 hex 必须等于插件实测值。"""
    auth = _enlink_auth()
    url = auth.convert_url("https://www.nature.com/articles/s41586")
    expected = (
        f"{NJUPT_BASE}/https/webvpn"
        "84ee005d9b172a71ad96bfe0ef79dd65"
        "/articles/s41586"
    )
    assert expected == url


def test_enlink_prefix_and_scheme():
    """EnLink 必须用字面量 'webvpn' 前缀,且 scheme 段不带端口。"""
    auth = _enlink_auth()
    url = auth.convert_url("https://example.org/x")
    assert url.startswith(f"{NJUPT_BASE}/https/webvpn")
    # 不应出现 wrdvpn 的 scheme-port 形式
    assert "/https-443/" not in url


def test_enlink_no_iv_prefix():
    """EnLink 不前置 IV;密文长度应是 16 字节块的整数倍(hex 为 32 的倍数)。"""
    auth = _enlink_auth()
    url = auth.convert_url("https://www.nature.com/")
    hex_part = url.split("/webvpn", 1)[1].split("/")[0]
    assert 0 == len(hex_part) % 32  # CBC 按块,无 32-hex 的 IV 头


def test_enlink_query_preserved():
    auth = _enlink_auth()
    url = auth.convert_url("https://a.com/p?x=1&y=2")
    assert url.endswith("?x=1&y=2")


def test_webvpn_mode_unchanged():
    """回归:默认 webvpn 模式仍走 CFB + IV 前置,行为不变。"""
    cfg = Config(webvpn_base_url="https://webvpn.example.edu.cn")
    auth = WebVPNAuth(cfg)  # 默认 mode=webvpn, 默认 key
    url = auth.convert_url("https://www.nature.com/x")
    # CFB: IV(32 hex) 前置 + 字面量 scheme(无 webvpn 前缀)
    assert "/https/" in url
    assert "/https/webvpn" not in url
    hex_part = url.split("/https/", 1)[1].split("/")[0]
    assert 32 < len(hex_part)  # 含 32-hex IV 头 + 密文
