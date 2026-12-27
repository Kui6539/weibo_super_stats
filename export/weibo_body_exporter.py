from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from export.context import ExportContext
from export.report_helpers import clean_report_text, select_ranked_posts_for_stats
from modules.text_cleaning import normalize_weibo_text
from modules.topic import (
    calculate_weekly_issue, format_report_title_with_issue, publication_title, weekly_issue_from_config,
)


def export_weibo_body(ctx: ExportContext, output_path: Path | None = None) -> Path:
    target = output_path or ctx.run_dir / "weibo_body.txt"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(build_weibo_body_text(ctx), encoding="utf-8")
    return target


def build_weibo_body_text(ctx: ExportContext) -> str:
    config = ctx.config if isinstance(ctx.config, dict) else {}
    mode = str(config.get("report_mode") or "weekly").strip().lower()
    monthly = mode == "monthly"
    collection_limit = len(ctx.selected_posts) if mode == "activity" else 30 if monthly else 15
    title = _display_title(config)
    date_range = _date_range(config)
    leaderboards = config.get("leaderboards") if isinstance(config.get("leaderboards"), dict) else {}

    lines = [f"🌟 『{title}』 🌟"]
    if date_range:
        lines.extend(["", f"📅 {date_range}"])
    lines.extend(["", "💬 评论数量榜"])
    empty = "本期未收录评论者" if leaderboards.get("manually_selected") else "暂无评论数据"
    lines.extend(_leaderboard_lines(leaderboards.get("comment_count_top3"), mode="count", empty=empty))
    lines.extend(["", "🏆 评论质量榜"])
    lines.extend(_leaderboard_lines(leaderboards.get("comment_quality_top3"), mode="quality", empty=empty))
    lines.extend(["", f"🔝 Top{collection_limit} 原帖 👑"])
    lines.extend(_post_link_lines(select_ranked_posts_for_stats(ctx.selected_posts, limit=collection_limit)))
    return "\n".join(lines).strip() + "\n"


def _leaderboard_lines(rows: Any, mode: str, empty: str = "暂无评论数据") -> list[str]:
    items = [item for item in (rows or []) if isinstance(item, dict)]
    if not items:
        return [empty]
    result: list[str] = []
    for index, item in enumerate(items, start=1):
        rank = int(item.get("rank") or index)
        medal = _rank_medal(rank)
        user = _at_name(item.get("user_name") or "匿名用户")
        count = int(item.get("comment_count") or 0)
        hot = int(item.get("hot_top3_count") or 0)
        if mode == "quality":
            likes = int(item.get("comment_likes_total") or 0)
            result.append(f" {medal} {rank}. {user}")
            result.append(f" 评论{count}条 | 👍 获赞{likes} | 🔥 热评前三{hot}次")
        else:
            posts = int(item.get("commented_post_count") or 0)
            result.append(f" {medal} {rank}. {user}")
            result.append(f" 评论{count}条 | 📝 覆盖{posts}帖 | 🔥 热评前三{hot}次")
    return result


def _post_link_lines(posts: list[dict[str, Any]]) -> list[str]:
    lines: list[str] = []
    for index, post in enumerate(posts, start=1):
        author = _at_name(post.get("user_name") or "未知作者")
        url = normalize_weibo_text(str(post.get("post_url") or ""))
        if url:
            lines.append(f" {index}. {author} 原帖链接：{url}")
        else:
            lines.append(f" {index}. {author} 原帖链接：缺失")
    return lines or ["暂无入选帖子"]


def _display_title(config: dict[str, Any]) -> str:
    title = publication_title(config, image_title=True)
    mode = str(config.get("report_mode") or "weekly").strip().lower()
    if mode == "monthly":
        month_label = _monthly_label(config)
        return title if not month_label or month_label in title else f"{title} {month_label}"
    if mode != "weekly":
        return title
    issue = weekly_issue_from_config(config) or calculate_weekly_issue(
        _parse_date(config.get("window_end")) or _parse_date(config.get("window_start"))
    )
    return format_report_title_with_issue(title, issue)


def _date_range(config: dict[str, Any]) -> str:
    start = _parse_date(config.get("window_start"))
    end = _parse_date(config.get("window_end"))
    if not start or not end:
        return ""
    display_end = end - timedelta(days=1) if config.get("report_mode") in {"monthly", "activity"} else end
    return f"{start.strftime('%Y.%m.%d')} - {display_end.strftime('%Y.%m.%d')}"


def _monthly_label(config: dict[str, Any]) -> str:
    month = str(config.get("report_month") or "").strip()
    try:
        parsed = datetime.strptime(month, "%Y-%m")
    except ValueError:
        parsed = _parse_date(config.get("window_start"))
    return f"{parsed.year}年{parsed.month}月" if parsed else ""


def _at_name(value: Any) -> str:
    name = clean_report_text(str(value or ""), post_body=False).replace("@", "")
    name = normalize_weibo_text(name) or "匿名用户"
    return f"@{name}"


def _rank_medal(rank: int) -> str:
    return {1: "🥇", 2: "🥈", 3: "🥉"}.get(rank, "▫️")


def _parse_date(value: Any) -> datetime | None:
    text = str(value or "").strip()
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%dT%H:%M"):
        try:
            return datetime.strptime(text, fmt)
        except ValueError:
            continue
    return None
