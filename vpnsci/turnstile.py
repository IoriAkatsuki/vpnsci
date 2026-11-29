"""Cloudflare Turnstile 交互式复选框: 定位挑战 iframe 并用(拟人)鼠标点击。

2026-11-29 实测: ScienceDirect 文章页与 pdf.sciencedirectassets.com 都弹 Turnstile 复选框,
CloakBrowser 无头 + 学校出口(隧道)点一次即放行; 不点则一直停在验证页。
"""

import logging

logger = logging.getLogger(__name__)

CHALLENGE_FRAME_HOST = "challenges.cloudflare.com"
CHECKBOX_OFFSET_X = 28  # 复选框位于组件左侧, 距左边缘约 28px


def click_checkbox(page) -> bool:
    """点击页面上 Turnstile 组件的复选框; 未找到可见组件时返回 False。"""
    for frame in page.frames:
        if CHALLENGE_FRAME_HOST not in (frame.url or ""):
            continue
        try:  # 放行后 iframe 会被移除, 此时 frame_element 抛错
            box = frame.frame_element().bounding_box()
        except Exception as e:
            logger.debug("Turnstile frame unavailable: %s", e)
            continue
        if not box or box["width"] <= 0 or box["height"] <= 0:
            continue
        page.mouse.click(box["x"] + CHECKBOX_OFFSET_X, box["y"] + box["height"] / 2)
        logger.info("Clicked Turnstile checkbox")
        return True
    return False
