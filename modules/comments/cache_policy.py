"""One acceptance policy for task, shared and historical comment records."""

from datetime import datetime, timedelta

COMMENT_CACHE_SCHEMA_VERSION = 4


def _count(value):
    try:
        return max(0, int(value or 0))
    except (TypeError, ValueError):
        return 0


def reusable(data, expected_total_comments: int, post_id: str, log) -> bool:
    if not isinstance(data, dict):
        return False
    required = {"author_replies", "top_comments", "all_comments"}
    if not required.issubset(data):
        log(f"评论缓存无效，重新请求：{post_id}")
        return False
    if _count(data.get("schema_version")) < COMMENT_CACHE_SCHEMA_VERSION:
        log(f"评论缓存版本过旧，重新请求：{post_id}")
        return False
    for key in ("top_comments", "all_comments"):
        comments = data[key]
        if not isinstance(comments, list) or any(not isinstance(item, dict) for item in comments):
            log(f"评论缓存无效，重新请求：{post_id}")
            return False
    if data.get("status") != "complete" or data.get("unresolved_comment_count"):
        return False
    try:
        age = datetime.now() - datetime.fromisoformat(data["fetched_at"])
        if not timedelta(0) <= age < timedelta(hours=12):
            return False
    except (KeyError, TypeError, ValueError):
        return False
    cached_declared = _count(data.get("declared_total"))
    if expected_total_comments != cached_declared:
        log(f"评论数已变化，重新请求：{post_id}（缓存 {cached_declared}，当前 {expected_total_comments}）")
        return False
    if len(data["all_comments"]) < expected_total_comments:
        log(f"评论缓存条数不足，重新请求：{post_id}")
        return False
    return True
