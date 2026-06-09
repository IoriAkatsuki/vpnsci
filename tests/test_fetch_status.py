"""失败回报 status 字段 — 确保无法下载时给出可操作原因(blocked/metadata_only)。

参照本会话实测: Wiley/ACS 经南邮 EnLink 反代会撞 Cloudflare challenge,
fetcher 应识别并回报 status="blocked" + 中文原因, 而非静默返回空 Paper。
"""

from vpnsci.fetcher import PaperFetcher
from vpnsci.models import Paper


def test_challenge_html_detected():
    """Cloudflare challenge 页(请稍候/cf_chl)应被识别。"""
    html = ('<html><head><title>请稍候…</title></head>'
            '<body>cf_chl_opt challenge-platform checking your browser</body></html>')
    assert PaperFetcher._looks_like_challenge(html) is True


def test_real_article_not_challenge():
    """真实文章页(大 + 无 challenge 信号)不应被误判。"""
    html = '<html><head><title>Metaheuristic Neural Network</title></head><body>' \
           + 'A' * 50000 + '</body></html>'
    assert PaperFetcher._looks_like_challenge(html) is False


def test_empty_and_oversized_not_challenge():
    """空页/超大页(>80KB)直接判非 challenge(challenge 页通常很小)。"""
    assert PaperFetcher._looks_like_challenge("") is False
    assert PaperFetcher._looks_like_challenge("X" * 90000) is False


def test_blocked_status_serialized_and_rendered():
    """blocked 状态应能序列化, 且 markdown 输出含中文原因。"""
    p = Paper(doi="10.1002/x", title="T", status="blocked",
              status_reason="出版商 Cloudflare 验证页")
    import json
    assert json.loads(p.to_json())["status"] == "blocked"
    assert "无法获取正文原因" in p.to_markdown()


def test_default_status_ok():
    """正常 Paper 默认 status=ok, 不污染成功路径输出。"""
    p = Paper(doi="10.1/x", full_text="正文" * 300)
    assert p.status == "ok"
    assert "Status" not in p.to_markdown()  # ok 状态不渲染 status 行
