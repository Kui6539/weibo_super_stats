"""Human-reviewed leaderboard membership, independent of post selection."""
from __future__ import annotations

from copy import deepcopy

from .ranking import build_comment_leaderboards

BOARD_KEYS = ("comment_count_top3", "comment_quality_top3")


def commenter_key(row):
    uid = str(row.get("user_id") or "").strip()
    return "id:" + uid if uid else "name:" + " ".join(str(row.get("user_name") or "匿名用户").split())


def build_comment_review(posts, *, boards=None):
    posts = list(posts)
    if boards is None:
        boards = build_comment_leaderboards(posts, top_n=None)
    samples = {}
    for post in posts:
        for row in post.get("all_comments_data") or []:
            key = commenter_key(row)
            text = str(row.get("text") or "（图片评论）")
            bucket = samples.setdefault(key, [])
            if len(bucket) < 3 and not any(s["text"] == text[:500] for s in bucket):
                bucket.append(dict(text=text[:500], post_url=str(post.get("post_url") or ""),
                                   like_counts=int(row.get("like_counts") or 0)))
    candidates = {}
    for name in BOARD_KEYS:
        candidates[name] = [dict(row, key=commenter_key(row), samples=samples.get(commenter_key(row), []),
                                profile_url=("https://weibo.com/u/" + str(row["user_id"]))
                                if str(row.get("user_id") or "").isdigit() else "")
                            for row in boards[name]]
    return candidates


def validate_comment_selection(candidates, selection):
    if not isinstance(selection, dict) or set(selection) != set(BOARD_KEYS):
        raise ValueError("请核对评论数量榜和评论质量榜，分别选择最多3位评论者（允许空缺）。")
    clean = {}
    for name in BOARD_KEYS:
        keys = selection[name]
        allowed = {row["key"] for row in candidates.get(name, [])}
        if not isinstance(keys, list) or len(keys) > 3 or any(not isinstance(k, str) for k in keys):
            raise ValueError("每个评论榜最多选择3位评论者。")
        if len(set(keys)) != len(keys) or any(k not in allowed for k in keys):
            raise ValueError("评论榜包含重复或不在本期候选中的评论者，请重新选择。")
        clean[name] = list(keys)
    return clean


def apply_comment_selection(boards, selection):
    if selection is None:
        return boards
    pool = {commenter_key(row): row for row in boards.get("all_stats") or []}
    # Old cache formats may only contain ranked rows.
    for name in BOARD_KEYS:
        for row in boards.get(name) or []:
            pool.setdefault(commenter_key(row), row)
    candidates = {name: [dict(row, key=key) for key, row in pool.items()] for name in BOARD_KEYS}
    chosen = validate_comment_selection(candidates, selection)
    result = deepcopy(boards)
    for name, keys in chosen.items():
        result[name] = [dict(pool[key], rank=rank) for rank, key in enumerate(keys, 1)]
    result["manually_selected"] = True
    return result
