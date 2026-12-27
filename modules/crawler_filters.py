from __future__ import annotations

import re
from typing import Any


def should_exclude_post(post: dict, _config: dict | None = None) -> tuple[bool, str]:
    # A mixed post can still contribute its original pictures to a long image.
    # Do not confuse a video cover/link thumbnail with a standalone picture.
    pictures = post.get("standalone_image_count")
    if pictures is None:
        pictures = post.get("image_count") or bool(post.get("original_image_urls"))
    if _is_video_post(post) and not pictures:
        return True, "视频帖"
    content = _clean_text(str(post.get("content") or ""))
    if _is_summary_post(content):
        if re.search(r"导航|索引", content, flags=re.I):
            return True, "导航帖"
        return True, "汇总帖"
    return False, ""


def _is_video_post(post: dict) -> bool:
    if bool(post.get("has_video")):
        return True
    text = _clean_text(str(post.get("content") or "")).lower()
    post_url = _clean_text(str(post.get("post_url") or "")).lower()
    hit_keyword = any(k in text for k in ("视频", "vid", "播放量"))
    has_video_link = any(k in text or k in post_url for k in ("video.weibo.com", "weibo.com/tv", "/tv/"))
    return hit_keyword and has_video_link


def _is_summary_post(content: str) -> bool:
    raw = _clean_text(content)
    if not raw:
        return False
    # Only explicit roundup/navigation titles, not ordinary words inside an
    # original work (e.g. a comic collection or an external article link).
    patterns = [
        r"^(?:【|\[)?(?:warma超话|沃玛超话|超话)?\s*(?:第[\d一二三四五六七八九十]+期\s*)?(?:二创精选|本周精选|周报)(?:\b|[\s】\]：:第内容汇总]|$)",
        r"^(?:【|\[)?(?:作品|超话|活动)?(?:导航|索引)(?:[\s】\]：:索引导航]|$)",
        r"^(?:【|\[)?(?:本周|本月|超话)(?:作品|内容|二创)?(?:汇总|合集)",
    ]
    return any(re.search(pattern, raw, flags=re.I) for pattern in patterns)


def _clean_text(value: Any) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()
