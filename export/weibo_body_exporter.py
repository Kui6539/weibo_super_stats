from __future__ import annotations

import re
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from export.context import ExportContext
from export.report_helpers import clean_report_text, select_ranked_posts_for_stats
from modules.text_cleaning import normalize_weibo_text
from modules.topic import build_report_title, normalize_super_topic_name

ISSUE_ONE_SATURDAY = datetime(2026, 4, 25)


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
    title = _normalize_report_title(config)
    if str(config.get("report_mode") or "weekly").strip().lower() == "activity":
        return title
    if str(config.get("report_mode") or "weekly").strip().lower() == "monthly":
        month_label = _monthly_label(config)
        return title if not month_label or month_label in title else f"{title} {month_label}"
    issue = normalize_weibo_text(str(config.get("issue") or config.get("week_issue") or ""))
    if not issue:
        issue = str(_calculate_weekly_issue(_parse_date(config.get("window_end")) or _parse_date(config.get("window_start"))))
    if issue:
        normalized = issue[1:-1].strip() if issue.startswith("第") and issue.endswith("期") else issue
        if f"第{normalized}期" not in title:
            title = f"{title} 第{normalized}期"
    return title


def _normalize_report_title(config: dict[str, Any]) -> str:
    explicit = normalize_weibo_text(str(config.get("image_report_title") or config.get("report_title") or ""))
    topic_name = normalize_super_topic_name(str(config.get("super_topic_name") or ""))

    if explicit:
        title_stem = re.sub(r"\s*(?:周报|月刊)(?:\s*第\d+期)?\s*$", "", explicit)
        title_topic = normalize_super_topic_name(title_stem)
        if title_topic:
            return build_report_title(title_topic, report_mode=config.get("report_mode") or "weekly")
        return explicit

    if topic_name:
        return build_report_title(topic_name, report_mode=config.get("report_mode") or "weekly")
    if config.get("report_mode") == "activity":
        return "Warma超话2026暑期活动统计"
    return "Warma超话月刊" if config.get("report_mode") == "monthly" else "Warma超话周报"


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


def _calculate_weekly_issue(reference: datetime | None = None) -> int:
    ref = reference or datetime.now()
    target_saturday = ref + timedelta(days=(5 - ref.weekday()) % 7)
    weeks = (target_saturday.date() - ISSUE_ONE_SATURDAY.date()).days // 7
    return max(1, weeks + 1)
