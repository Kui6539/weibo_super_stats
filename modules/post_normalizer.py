from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from modules.text_cleaning import remove_weibo_private_chars


DEFAULT_POST_FIELDS: dict[str, Any] = {
    "post_id": "",
    "user_name": "",
    "publish_time": "",
    "content": "",
    "post_url": "",
    "likes": 0,
    "comments": 0,
    "reposts": 0,
    "score": 0.0,
    "score_detail": {},
    "original_image_urls": "",
    "image_local_paths": "",
}


def ensure_post_fields(post: dict[str, Any]) -> dict[str, Any]:
    normalized = dict(DEFAULT_POST_FIELDS)
    normalized.update(dict(post or {}))
    for key in ("likes", "comments", "reposts"):
        normalized[key] = _to_int(normalized.get(key))
    normalized["score"] = _to_float(normalized.get("score"))
    normalized["score_detail"] = dict(normalized.get("score_detail") or {})
    return normalized


def normalize_post_dict(post: dict[str, Any]) -> dict[str, Any]:
    normalized = ensure_post_fields(post)
    content = remove_weibo_private_chars(str(normalized.get("content") or ""))
    normalized["content"] = re.sub(r"\s+", " ", content).strip()
    normalized["user_name"] = str(normalized.get("user_name") or "").strip()
    normalized["post_url"] = str(normalized.get("post_url") or "").strip()
    return normalized


def post_identity_keys(post: dict[str, Any]) -> set[str]:
    """Return stable keys used to identify the same Weibo post across APIs."""
    if not isinstance(post, dict):
        return set()
    keys: set[str] = set()
    for field in ("post_id", "mid", "idstr", "id"):
        _add_identity_key(keys, "id", post.get(field))
    for field in ("mblogid", "mblog_id"):
        _add_identity_key(keys, "mblogid", post.get(field))

    post_url = str(post.get("post_url") or "").strip()
    if post_url:
        url_key = re.sub(r"[?#].*$", "", post_url).rstrip("/")
        _add_identity_key(keys, "url", url_key)
        match = re.search(r"weibo\.com/(?:u/)?(\d+)/([^/?#]+)", post_url, flags=re.I)
        if match:
            token = match.group(2)
            if token.isdigit():
                _add_identity_key(keys, "id", token)
            else:
                _add_identity_key(keys, "mblogid", token)
        detail_match = re.search(r"weibo\.com/detail/(\d+)", post_url, flags=re.I)
        if detail_match:
            _add_identity_key(keys, "id", detail_match.group(1))

    if not keys:
        fingerprint = _content_fingerprint(post)
        if fingerprint:
            keys.add(f"fingerprint:{fingerprint}")
    return keys


def post_identity(post: dict[str, Any]) -> str:
    keys = post_identity_keys(post)
    return sorted(keys)[0] if keys else ""


def deduplicate_posts(posts: list[dict[str, Any]]) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    seen: set[str] = set()
    for post in posts:
        keys = post_identity_keys(post)
        if keys and keys.intersection(seen):
            continue
        seen.update(keys)
        result.append(post)
    return result


def serialize_post_for_frontend(post: dict[str, Any], index: int = 0) -> dict[str, Any]:
    normalized = normalize_post_dict(post)
    content = str(normalized.get("content") or "")
    image_paths = [path for path in _split_multi(normalized.get("image_local_paths")) if Path(path).exists()]
    image_count = len(_split_multi(normalized.get("original_image_urls"))) or len(image_paths)
    return {
        "index": index,
        "rank": index + 1,
        "user_name": normalized["user_name"] or "未知作者",
        "publish_time": normalized["publish_time"],
        "content": _compact(content, 420),
        "content_excerpt": _compact(content, 160),
        "content_full": content,
        "score": round(float(normalized["score"]), 2),
        "score_detail": dict(normalized.get("score_detail") or {}),
        "likes": normalized["likes"],
        "comments": normalized["comments"],
        "reposts": normalized["reposts"],
        "post_url": normalized["post_url"],
        "image_count": image_count,
        "image_preview_paths": image_paths[:3],
    }


def _split_multi(value: Any) -> list[str]:
    if isinstance(value, list):
        parts = [str(item).strip() for item in value]
    else:
        parts = [part.strip() for part in re.split(r"\s*\|\s*|\n+", str(value or ""))]
    return [part for part in parts if part]


def _compact(value: str, max_chars: int) -> str:
    text = re.sub(r"\s+", " ", str(value or "")).strip()
    return text[:max_chars] + "..." if len(text) > max_chars else text


def _add_identity_key(keys: set[str], prefix: str, value: Any) -> None:
    text = str(value or "").strip()
    if not text:
        return
    text = re.sub(r"\s+", "", text).strip("/")
    if text:
        # Weibo base62 IDs (and the URL paths containing them) are case-sensitive.
        keys.add(f"{prefix}:{text}")


def _content_fingerprint(post: dict[str, Any]) -> str:
    author = re.sub(r"\s+", "", str(post.get("user_name") or "")).lower()
    publish = re.sub(r"\s+", " ", str(post.get("publish_time") or "")).strip().lower()
    content = re.sub(r"\s+", " ", str(post.get("content") or "")).strip().lower()
    if not (author and publish and content):
        return ""
    if len(content) < 16:
        return ""
    return f"{author}|{publish}|{content[:160]}"


def _to_int(value: Any) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def _to_float(value: Any) -> float:
    try:
        return float(value or 0)
    except (TypeError, ValueError):
        return 0.0
