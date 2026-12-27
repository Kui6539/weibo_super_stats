from __future__ import annotations

import re
from collections.abc import Iterable
from email.utils import parsedate_to_datetime
from typing import Any

from modules.images.media_policy import media_fields
from modules.post_normalizer import post_identity_keys
from modules.text_cleaning import clean_topic_tags, normalize_weibo_text, strip_html_text
from modules.weibo_url import build_weibo_url

CHAOHUA_API_URL = "https://weibo.com/ajax_proxy/chaohua/page"
CHAOHUA_LATEST_FLOW_SUFFIX = "_-_feed"
CHAOHUA_RECOMMEND_FLOW_SUFFIX = "_-_recommend"


def initial_chaohua_params(topic_id: str, flow: str = "feed") -> dict[str, str]:
    return {"flowId": chaohua_flow_id(topic_id, flow)}


def latest_chaohua_flow_id(topic_id: str) -> str:
    """返回超话“最新”频道的 flowId，避免裸 ID 默认落到热门推荐流。"""
    raw = str(topic_id or "").strip()
    return f"{raw}{CHAOHUA_LATEST_FLOW_SUFFIX}" if raw else ""


def recommend_chaohua_flow_id(topic_id: str) -> str:
    raw = str(topic_id or "").strip()
    return f"{raw}{CHAOHUA_RECOMMEND_FLOW_SUFFIX}" if raw else ""


def chaohua_flow_id(topic_id: str, flow: str = "feed") -> str:
    return recommend_chaohua_flow_id(topic_id) if str(flow).strip().lower() == "recommend" else latest_chaohua_flow_id(topic_id)


def next_chaohua_params(topic_id: str, payload: dict[str, Any], flow: str = "feed") -> dict[str, Any] | None:
    params = ((payload.get("moreInfo") or {}).get("params") or {}) if isinstance(payload, dict) else {}
    if not isinstance(params, dict) or not params:
        return None
    # moreInfo.params 不包含频道 ID；翻页时必须继续显式传入“最新”频道，
    # 否则微博会重新回到默认的热门推荐流。
    out: dict[str, Any] = {"flowId": chaohua_flow_id(topic_id, flow)}
    for key, value in params.items():
        if str(key) != "flowId" and value is not None:
            out[str(key)] = value
    return out


def is_latest_chaohua_flow(payload: dict[str, Any]) -> bool:
    if not isinstance(payload, dict):
        return False
    page_data = payload.get("pageData")
    if isinstance(page_data, dict):
        flow_id = str(page_data.get("flowId") or "").strip()
        if flow_id.endswith(CHAOHUA_LATEST_FLOW_SUFFIX):
            return True
    params = ((payload.get("moreInfo") or {}).get("params") or {})
    if isinstance(params, dict):
        page_common_ext = str(params.get("page_common_ext") or "")
        if re.search(r"(?:^|\|)page:feed=\d+(?:\||$)", page_common_ext):
            return True
    return False


def extract_chaohua_topic_name(payload: dict[str, Any]) -> str:
    if not isinstance(payload, dict):
        return ""
    header_data = ((payload.get("header") or {}).get("data") or {})
    if not isinstance(header_data, dict):
        return ""
    for key in ("nick", "page_nav_title", "page_title"):
        value = normalize_weibo_text(str(header_data.get(key) or ""))
        if value:
            return value
    return ""


def parse_chaohua_posts_from_json(payload: dict[str, Any]) -> list[dict[str, Any]]:
    posts: list[dict[str, Any]] = []
    seen: set[str] = set()
    for status in iter_chaohua_statuses(payload):
        post = parse_chaohua_status(status)
        keys = post_identity_keys(post)
        if not keys or keys.intersection(seen):
            continue
        seen.update(keys)
        posts.append(post)
    return posts


def iter_chaohua_statuses(payload: dict[str, Any]) -> Iterable[dict[str, Any]]:
    if not isinstance(payload, dict):
        return
    yield from _walk_items(payload.get("items"))


def parse_chaohua_status(status: dict[str, Any]) -> dict[str, Any]:
    post_id = str(status.get("mid") or status.get("idstr") or status.get("id") or "").strip()
    user = status.get("user") if isinstance(status.get("user"), dict) else {}
    author_id = str(user.get("idstr") or user.get("id") or status.get("user_id") or "").strip()
    user_name = normalize_weibo_text(str(user.get("screen_name") or ""))
    mblog_id = str(status.get("mblogid") or "").strip()
    content_html = str(status.get("text_raw") or status.get("longTextContent_raw") or status.get("text") or "")
    raw_content = strip_html_text(content_html, preserve_newlines=True)
    content = clean_topic_tags(raw_content, preserve_newlines=True)
    reposts = _parse_count(status.get("reposts_count"))
    comments = _parse_count(status.get("comments_count"))
    likes = _parse_count(status.get("attitudes_count"))
    super_topic_level, level_source = _extract_context_topic_level(status)

    return {
        **media_fields(status),
        "post_id": post_id,
        "mblogid": mblog_id,
        "author_id": author_id,
        "user_name": user_name,
        "publish_time": _format_created_at(status.get("created_at")),
        "post_url": build_weibo_url(mblog_id or post_id, author_id),
        "downloaded_image_count": 0,
        "image_local_paths": "",
        "content": content,
        "raw_content": raw_content,
        "is_long_text": bool(status.get("isLongText")),
        "text_length": _parse_count(status.get("textLength")),
        "has_video": _has_video(status),
        "standalone_image_count": _standalone_image_count(status),
        "reposts": reposts,
        "comments": comments,
        "likes": likes,
        "non_author_comments": 0,
        "author_replies": 0,
        "topic_comment_factor": 1.0,
        "score": 0.0,
        "top_comment_1": "",
        "top_comment_2": "",
        "top_comment_3": "",
        "top_comment_count": 0,
        "engagement_total": reposts + comments + likes,
        "crawl_sources": ["super_topic"],
        "super_topic_level": super_topic_level if super_topic_level is not None else "",
        "super_topic_level_source": level_source,
        "ai_image_signal": _has_ai_image_signal(status),
    }


def _extract_context_topic_level(status: dict[str, Any]) -> tuple[int | None, str]:
    candidates: list[tuple[str, str]] = []
    user = status.get("user") if isinstance(status.get("user"), dict) else {}
    for path, value in (
        ("status.cardid", status.get("cardid")),
        ("status.pic_bg_new", status.get("pic_bg_new")),
        ("user.cardid", user.get("cardid")),
    ):
        candidates.append((path, str(value or "")))
    for path, value in candidates:
        match = re.search(r"topic_(100808[0-9a-f]+)_lv(\d+)", value, flags=re.I)
        if match:
            return int(match.group(2)), f"weibo:{path}"
    return None, ""


def _has_ai_image_signal(status: dict[str, Any]) -> bool:
    for annotation in list(status.get("annotations") or []):
        if not isinstance(annotation, dict):
            continue
        raw = str(annotation.get("super_exparams") or "")
        if re.search(r'"(?:ai_tip|is_ai|ai_type)"\s*:\s*[1-9]', raw):
            return True
    for info in (status.get("pic_infos") or {}).values() if isinstance(status.get("pic_infos"), dict) else []:
        if isinstance(info, dict) and any(str(info.get(key) or "") not in {"", "0", "false", "False"} for key in ("ai_tip", "is_ai", "ai_type")):
            return True
    return False


def _walk_items(items: Any) -> Iterable[dict[str, Any]]:
    if not isinstance(items, list):
        return
    for item in items:
        if not isinstance(item, dict):
            continue
        data = item.get("data")
        if item.get("category") == "feed" and isinstance(data, dict):
            yield data
        children = item.get("items")
        if isinstance(children, list):
            yield from _walk_items(children)
        if isinstance(data, dict) and isinstance(data.get("items"), list):
            yield from _walk_items(data.get("items"))


def _format_created_at(value: Any) -> str:
    raw = str(value or "").strip()
    if not raw:
        return ""
    if re.match(r"\d{4}[-/]\d{1,2}[-/]\d{1,2}", raw):
        return normalize_weibo_text(raw)
    try:
        dt = parsedate_to_datetime(raw)
    except (TypeError, ValueError, IndexError, OverflowError):
        return normalize_weibo_text(raw)
    return dt.strftime("%Y-%m-%d %H:%M")


def _parse_count(value: Any) -> int:
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, int):
        return max(0, value)
    if isinstance(value, float):
        return max(0, int(value))
    raw = normalize_weibo_text(str(value or "")).replace(",", "")
    if not raw:
        return 0
    if match := re.search(r"(\d+(?:\.\d+)?)\s*(?:\u4ebf|e)", raw, flags=re.I):
        return int(float(match.group(1)) * 100000000)
    if match := re.search(r"(\d+(?:\.\d+)?)\s*(?:\u4e07|w)", raw, flags=re.I):
        return int(float(match.group(1)) * 10000)
    if match := re.search(r"\d+", raw):
        return int(match.group(0))
    return 0


def _has_video(status: dict[str, Any]) -> bool:
    page_info = status.get("page_info")
    if isinstance(page_info, dict):
        page_type = str(page_info.get("type") or page_info.get("object_type") or "").lower()
        if "video" in page_type:
            return True
        media = page_info.get("media_info") or {}
        if isinstance(media, dict) and any(media.get(k) for k in ("stream_url", "stream_url_hd", "mp4_sd_url", "mp4_hd_url")):
            return True
    mix = status.get("mix_media_info") or {}
    if isinstance(mix, dict) and any(str(item.get("type") or "").lower() in {"video", "2"}
                                   for item in mix.get("items", []) if isinstance(item, dict)):
        return True
    if isinstance(status.get("page_info"), str) and "video" in status["page_info"].lower():
        return True
    return False


def _standalone_image_count(status: dict[str, Any]) -> int:
    """Count attached pictures, excluding video cover and external link images."""
    direct = status.get("pic_ids") or status.get("pic_infos") or status.get("pics") or []
    count = len(direct) if isinstance(direct, (list, dict)) else 0
    mix = status.get("mix_media_info") or {}
    if isinstance(mix, dict):
        count = max(count, sum(str(item.get("type") or "").lower() in {"pic", "image", "1"}
                               for item in mix.get("items", []) if isinstance(item, dict)))
    return count
