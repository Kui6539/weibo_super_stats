"""Activity-wide commenter statistics; no weekly candidate/top-three limits."""
from __future__ import annotations

import math
from datetime import datetime
from email.utils import parsedate_to_datetime

from modules.activity_rules import ACTIVITY_START, ACTIVITY_END


def comment_in_window(value) -> bool | None:
    raw = str(value or "")
    try:
        dt = datetime.fromisoformat(raw)
    except ValueError:
        try:
            dt = parsedate_to_datetime(raw)
        except (TypeError, ValueError):
            return None
    # Activity times are Beijing local time, as are the Weibo API timestamps.
    if dt.tzinfo is not None:
        from datetime import timezone, timedelta
        dt = dt.astimezone(timezone(timedelta(hours=8))).replace(tzinfo=None)
    return ACTIVITY_START <= dt < ACTIVITY_END


def build_activity_comment_leaderboards(posts: list[dict]) -> dict:
    users: dict[str, dict] = {}
    seen: set[str] = set()
    for post in posts:
        for comment in post.get("all_comments_data") or []:
            uid = str(comment.get("user_id") or "")
            key = str(comment.get("comment_id") or "") or "|".join(
                str(comment.get(k) or "") for k in ("user_id", "created_at", "root_id", "text")
            )
            identity = f"{post.get('post_id')}:{key}"
            if identity in seen or not uid:
                continue
            seen.add(identity)
            row = users.setdefault(uid, dict(user_id=uid, user_name=comment.get("user_name") or uid,
                comment_count=0, own_post_comment_count=0, other_post_comment_count=0,
                in_window_comment_count=0, outside_window_comment_count=0, unknown_time_count=0,
                comment_likes_total=0, liked_comment_count=0, historical_only_count=0,
                root_comment_count=0, reply_count=0, _posts=set(), _other_posts=set()))
            row["user_name"] = comment.get("user_name") or row["user_name"]
            row["comment_count"] += 1
            own = uid == str(post.get("author_id") or "")
            row["own_post_comment_count" if own else "other_post_comment_count"] += 1
            row["reply_count" if comment.get("is_reply") else "root_comment_count"] += 1
            when = comment_in_window(comment.get("created_at"))
            row["in_window_comment_count" if when is True else "outside_window_comment_count" if when is False else "unknown_time_count"] += 1
            likes = max(0, int(comment.get("like_counts") or 0))
            row["comment_likes_total"] += likes
            row["liked_comment_count"] += likes > 0
            row["historical_only_count"] += comment.get("current_capture") is False
            row["_posts"].add(str(post.get("post_id")))
            if not own:
                row["_other_posts"].add(str(post.get("post_id")))
    all_stats = list(users.values())
    for row in all_stats:
        row["commented_post_count"] = len(row.pop("_posts"))
        row["other_post_count"] = len(row.pop("_other_posts"))
        row["like_rate"] = round(row["comment_likes_total"] / max(1, row["comment_count"]), 4)
        # A transparent review aid: likes per comment with a five-comment
        # shrinkage term, not the old report's frequency of entering top 3.
        row["quality_score"] = round(math.log1p(row["comment_likes_total"] / (row["comment_count"] + 5)) *
                                     min(1, row["commented_post_count"] / 3), 4)
    count_rows = sorted(all_stats, key=lambda r: (-r["comment_count"], -r["commented_post_count"], r["user_id"]))
    quality_rows = sorted(all_stats, key=lambda r: (-r["quality_score"], -r["comment_likes_total"], r["user_id"]))
    for i, row in enumerate(count_rows, 1):
        row["count_rank"] = i
    for i, row in enumerate(quality_rows, 1):
        row["quality_rank"] = i
    return {"all_stats": count_rows, "comment_count_top3": count_rows[:3],
            "comment_quality_top3": quality_rows[:3], "scope_post_count": len(posts),
            "scope": "窗口内全部超话帖 + 未进入超话的参赛帖；按评论ID去重，保留作者回复和历史实抓评论，另列时间窗内评论数"}
