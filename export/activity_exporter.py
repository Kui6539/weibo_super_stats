from __future__ import annotations

import csv
import json
from pathlib import Path
from html import escape
from typing import Any, Iterable

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from core.cache import sanitize_for_cache
from modules.text_cleaning import clean_post_text
from modules.activity_rules import (
    ACTIVITY_END,
    ACTIVITY_NAME,
    ACTIVITY_START,
    ACTIVITY_TAGS,
    ACTIVITY_TIME_MODELS,
)
from modules.activity_stats import build_activity_comment_leaderboards, comment_in_window


POST_COLUMNS: list[tuple[str, str]] = [
    ("activity_rank", "分区综合排名"),
    ("official_rank", "分区公告分排名"),
    ("author_composite_rank", "分区作者综合排名"),
    ("author_official_rank", "分区作者公告分排名"),
    ("score_status", "评分核验状态"),
    ("score_missing_comment_upper_bound", "缺失评论全部有效时公告分上界"),
    ("user_name", "作者昵称"),
    ("author_id", "作者UID"),
    ("super_topic_level", "超话等级"),
    ("super_topic_level_status", "等级获取状态"),
    ("super_topic_level_source", "等级数据来源"),
    ("super_topic_level_fetched_at", "等级抓取时间"),
    ("publish_time", "发布时间"),
    ("activity_zone", "参赛分区"),
    ("activity_tags_text", "命中活动标签"),
    ("crawl_sources_text", "抓取来源"),
    ("post_id", "帖子ID"),
    ("post_url", "帖子链接"),
    ("likes", "点赞数"),
    ("comments", "评论总数"),
    ("non_author_comments", "非楼主评论数"),
    ("non_author_comments_captured", "已确认非楼主评论数"),
    ("unresolved_comment_count", "接口未解析评论数"),
    ("author_replies", "楼主有效回复数"),
    ("reposts", "转发数"),
    ("likes_component", "点赞得分(×0.3)"),
    ("non_author_comment_component", "非楼主评论得分(×0.5)"),
    ("author_reply_component", "楼主回复得分(×0.2)"),
    ("repost_component", "转发得分(×0.1)"),
    ("official_score", "公告公式原始分"),
    ("conservative_factor", "保守时间系数"),
    ("conservative_score", "保守模型分"),
    ("balanced_factor", "均衡时间系数"),
    ("balanced_score", "均衡模型分"),
    ("generous_factor", "宽松时间系数"),
    ("generous_score", "宽松模型分"),
    ("activity_score", "综合活动分"),
    ("activity_age_days", "数据采集时帖龄(天)"),
    ("score_observed_at", "评分数据采集时间"),
    ("activity_time_status", "时间系数状态"),
    ("author_entry_count", "该作者参赛帖数"),
    ("author_official_best_text", "作者公告分最高项"),
    ("author_composite_best_text", "作者综合分最高项"),
    ("captured_comment_count", "已抓评论数"),
    ("comment_coverage", "评论抓取覆盖率"),
    ("comment_status", "评论抓取状态"),
    ("comment_errors", "评论接口问题"),
    ("missing_reply_roots", "楼中楼未返回数量（根评论ID对应缺口）"),
    ("image_count", "图片数"),
    ("ai_image_signal_text", "微博AI图片信号"),
    ("content", "帖子正文"),
    ("original_image_urls", "原图链接"),
    ("image_local_paths", "图片本地路径"),
    ("manual_ai", "人工复核：AI作图"),
    ("manual_cheating", "人工复核：刷量/水军"),
    ("manual_disqualify", "人工复核：取消资格"),
    ("manual_newcomer", "人工复核：最佳新人候选"),
    ("manual_meme", "人工复核：最佳脑洞候选"),
    ("manual_topic", "人工复核：最佳话题候选"),
    ("manual_special", "人工复核：特别/隐藏奖项"),
    ("manual_notes", "人工复核备注"),
]

COMMENT_COLUMNS: list[tuple[str, str]] = [
    ("post_activity_rank", "帖子综合排名"),
    ("post_id", "帖子ID"),
    ("post_author", "帖主"),
    ("post_url", "帖子链接"),
    ("activity_zone", "参赛分区（空为普通超话帖）"),
    ("comment_id", "评论ID"),
    ("root_id", "根评论ID"),
    ("is_reply_text", "是否楼中楼"),
    ("reply_to_comment_id", "回复目标评论ID"),
    ("is_author_text", "是否帖主评论"),
    ("in_window_text", "评论是否在活动时间内"),
    ("current_capture", "本次接口可见"),
    ("user_name", "评论者昵称"),
    ("user_id", "评论者UID"),
    ("created_at", "评论时间"),
    ("like_counts", "评论点赞"),
    ("text", "评论内容"),
    ("image_urls", "评论图片"),
    ("image_local_paths", "评论图片本地路径"),
    ("manual_invalid", "人工复核：无意义/刷评"),
    ("manual_notes", "人工复核备注"),
]

COMMENTER_COLUMNS: list[tuple[str, str]] = [
    ("count_rank", "评论数排名"),
    ("quality_rank", "评论质量排名"),
    ("user_name", "评论者昵称"),
    ("user_id", "评论者UID"),
    ("comment_count", "实抓评论总数"),
    ("own_post_comment_count", "自己帖子下评论数"),
    ("other_post_comment_count", "他人帖子下评论数"),
    ("in_window_comment_count", "活动时间内评论数"),
    ("outside_window_comment_count", "活动时间外评论数"),
    ("unknown_time_count", "评论时间未知数"),
    ("historical_only_count", "仅历史抓取可见数"),
    ("commented_post_count", "参与帖子数"),
    ("comment_likes_total", "评论获赞总数"),
    ("liked_comment_count", "获赞评论条数"),
    ("like_rate", "平均获赞"),
    ("quality_score", "评论质量参考分"),
    ("manual_invalid", "人工复核：无意义/刷评"),
    ("manual_best", "人工复核：最佳评论员候选"),
    ("manual_notes", "人工复核备注"),
]


def export_activity_package(
    posts: Iterable[dict[str, Any]],
    run_dir: Path,
    *,
    leaderboards: dict[str, Any] | None = None,
    warnings: list[str] | None = None,
    comment_posts: Iterable[dict[str, Any]] | None = None,
    audit: dict[str, Any] | None = None,
    review_candidates: Iterable[dict[str, Any]] | None = None,
) -> dict[str, Path]:
    rows = sorted(list(posts), key=lambda row: (str(row.get("activity_zone") or ""), int(row.get("activity_rank") or 10**9)))
    scope_rows = list(comment_posts) if comment_posts is not None else rows
    review_rows = list(review_candidates or [])
    leaderboards = leaderboards or build_activity_comment_leaderboards(scope_rows)
    post_rows = [_activity_post_row(post) for post in rows]
    comment_rows = _activity_comment_rows(scope_rows)

    workbook_path = run_dir / "activity_review.xlsx"
    posts_csv = run_dir / "activity_posts.csv"
    fanwork_csv = run_dir / "activity_fanwork_posts.csv"
    nonfanwork_csv = run_dir / "activity_nonfanwork_posts.csv"
    commenter_csv = run_dir / "activity_commenter_counts.csv"
    comments_csv = run_dir / "activity_comments.csv"
    data_json = run_dir / "activity_data.json"

    _write_csv(posts_csv, post_rows, POST_COLUMNS)
    _write_csv(fanwork_csv, [row for row in post_rows if row.get("activity_zone") == "二创区"], POST_COLUMNS)
    _write_csv(nonfanwork_csv, [row for row in post_rows if row.get("activity_zone") == "非二创区"], POST_COLUMNS)
    _write_csv(commenter_csv, list(leaderboards.get("all_stats") or []), COMMENTER_COLUMNS)
    _write_csv(comments_csv, comment_rows, COMMENT_COLUMNS)
    _write_workbook(
        workbook_path,
        post_rows,
        comment_rows,
        leaderboards=leaderboards or {},
        warnings=list(warnings or []),
        scope_rows=scope_rows, audit=audit or {}, review_rows=review_rows,
    )
    data_json.write_text(
        json.dumps(
            sanitize_for_cache(
                {
                    "schema_version": 2,
                    "activity": ACTIVITY_NAME,
                    "window_start": ACTIVITY_START.strftime("%Y-%m-%d %H:%M:%S"),
                    "window_end": ACTIVITY_END.strftime("%Y-%m-%d %H:%M:%S"),
                    "tags": list(ACTIVITY_TAGS),
                    "time_models": ACTIVITY_TIME_MODELS,
                    "posts": rows,
                    "comment_scope_posts": scope_rows,
                    "review_candidates": review_rows,
                    "audit": audit or {},
                    "comment_leaderboards": leaderboards or {},
                    "warnings": list(warnings or []),
                }
            ),
            ensure_ascii=False,
            indent=2,
            default=str,
        )
        + "\n",
        encoding="utf-8",
    )
    html_path = run_dir / "activity_review.html"
    _write_review_html(html_path, rows, scope_rows, leaderboards, audit or {}, review_rows, list(warnings or []))
    audit_path = run_dir / "activity_audit.json"
    audit_path.write_text(json.dumps(sanitize_for_cache(audit or {}), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    scope_csv = run_dir / "activity_comment_scope.csv"
    _write_csv(scope_csv, scope_rows, SCOPE_COLUMNS)
    return {
        "activity_review": workbook_path,
        "activity_posts_csv": posts_csv,
        "activity_fanwork_csv": fanwork_csv,
        "activity_nonfanwork_csv": nonfanwork_csv,
        "activity_commenter_csv": commenter_csv,
        "activity_comments_csv": comments_csv,
        "activity_data_json": data_json,
        "activity_html": html_path,
        "activity_audit": audit_path,
        "activity_scope_csv": scope_csv,
    }


def _activity_post_row(post: dict[str, Any]) -> dict[str, Any]:
    factors = post.get("activity_time_factors") if isinstance(post.get("activity_time_factors"), dict) else {}
    scores = post.get("activity_model_scores") if isinstance(post.get("activity_model_scores"), dict) else {}
    captured = len([item for item in list(post.get("all_comments_data") or []) if isinstance(item, dict)])
    declared = max(0, _int(post.get("comments")))
    coverage = min(1.0, captured / declared) if declared else 1.0
    return {
        **post,
        "content": clean_post_text(post.get("raw_content") or post.get("content")),
        "activity_tags_text": " | ".join(str(item) for item in list(post.get("activity_tags") or [])),
        "crawl_sources_text": " | ".join(str(item) for item in list(post.get("crawl_sources") or [])),
        "likes_component": round(_int(post.get("likes")) * 0.3, 4),
        "non_author_comment_component": round(_int(post.get("non_author_comments")) * 0.5, 4),
        "author_reply_component": round(_int(post.get("author_replies")) * 0.2, 4),
        "repost_component": round(_int(post.get("reposts")) * 0.1, 4),
        "conservative_factor": factors.get("conservative", ""),
        "conservative_score": scores.get("conservative", ""),
        "balanced_factor": factors.get("balanced", ""),
        "balanced_score": scores.get("balanced", ""),
        "generous_factor": factors.get("generous", ""),
        "generous_score": scores.get("generous", ""),
        "author_official_best_text": "是" if post.get("author_official_best") else "否",
        "author_composite_best_text": "是" if post.get("author_composite_best") else "否",
        "captured_comment_count": captured,
        "comment_coverage": post.get("comment_coverage", round(coverage, 4)),
        "ai_image_signal_text": "有（仍需人工确认）" if post.get("ai_image_signal") else "未发现（仍需人工确认）",
        "manual_ai": "",
        "manual_cheating": "",
        "manual_disqualify": "",
        "manual_newcomer": "",
        "manual_meme": "",
        "manual_topic": "",
        "manual_special": "",
        "manual_notes": "",
    }


def _activity_comment_rows(posts: list[dict[str, Any]]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    seen: set[str] = set()
    for post in posts:
        for comment in list(post.get("all_comments_data") or []):
            if not isinstance(comment, dict):
                continue
            identity = str(comment.get("comment_id") or "").strip() or "|".join(
                str(comment.get(key) or "") for key in ("user_id", "created_at", "text", "root_id")
            )
            key = f"{post.get('post_id')}|{identity}"
            if key in seen:
                continue
            seen.add(key)
            rows.append(
                {
                    "post_activity_rank": post.get("activity_rank", ""),
                    "post_id": post.get("post_id", ""),
                    "post_author": post.get("user_name", ""),
                    "post_url": post.get("post_url", ""),
                    "activity_zone": post.get("activity_zone", ""),
                    "comment_id": comment.get("comment_id", ""),
                    "root_id": comment.get("root_id", ""),
                    "is_reply_text": "是" if comment.get("is_reply") else "否",
                    "reply_to_comment_id": comment.get("reply_to_comment_id", ""),
                    "is_author_text": "是" if str(comment.get("user_id") or "") == str(post.get("author_id") or "-") else "否",
                    "in_window_text": {True: "是", False: "否", None: "未知"}[comment_in_window(comment.get("created_at"))],
                    "current_capture": comment.get("current_capture", "未知"),
                    "user_name": comment.get("user_name", ""),
                    "user_id": comment.get("user_id", ""),
                    "created_at": comment.get("created_at", ""),
                    "like_counts": _int(comment.get("like_counts")),
                    "text": comment.get("text", ""),
                    "image_urls": comment.get("image_urls", ""),
                    "image_local_paths": comment.get("image_local_paths", ""),
                    "manual_invalid": "",
                    "manual_notes": "",
                }
            )
    return rows


def _write_csv(path: Path, rows: list[dict[str, Any]], columns: list[tuple[str, str]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    headers = [label for _, label in columns]
    with path.open("w", newline="", encoding="utf-8-sig") as handle:
        writer = csv.DictWriter(handle, fieldnames=headers)
        writer.writeheader()
        for row in rows:
            writer.writerow({label: _csv_cell(row.get(key)) for key, label in columns})


def _write_workbook(
    path: Path,
    post_rows: list[dict[str, Any]],
    comment_rows: list[dict[str, Any]],
    *,
    leaderboards: dict[str, Any],
    warnings: list[str],
    scope_rows: list[dict], audit: dict, review_rows: list[dict],
) -> None:
    workbook = Workbook()
    overview = workbook.active
    overview.title = "活动总览"
    _write_overview(overview, post_rows, leaderboards, audit, review_rows,
                    scope_post_count=len(scope_rows), captured_comment_count=len(comment_rows))

    for zone in ("二创区", "非二创区"):
        zone_rows = [r for r in post_rows if r.get("activity_zone") == zone]
        _fill_table(workbook.create_sheet(zone + "作品"), zone_rows, POST_COLUMNS, hyperlink_key="post_url")
        author_rows = [r for r in zone_rows if r.get("author_composite_best_text") == "是"]
        author_rows.sort(key=lambda row: float(row.get("activity_score") or 0), reverse=True)
        _fill_table(workbook.create_sheet(zone + "作者榜"), author_rows, POST_COLUMNS, hyperlink_key="post_url")

    commenter_sheet = workbook.create_sheet("评论数量榜")
    commenter_rows = [
        {**row, "manual_invalid": "", "manual_best": "", "manual_notes": ""}
        for row in leaderboards.get("all_stats") or []
    ]
    _fill_table(commenter_sheet, commenter_rows, COMMENTER_COLUMNS)
    _fill_table(workbook.create_sheet("参赛帖复核"), post_rows, POST_COLUMNS, hyperlink_key="post_url")

    comments_sheet = workbook.create_sheet("全部评论")
    _fill_table(comments_sheet, comment_rows, COMMENT_COLUMNS, hyperlink_key="post_url")
    _fill_table(workbook.create_sheet("评论覆盖核对"), scope_rows, SCOPE_COLUMNS, hyperlink_key="post_url")
    _fill_table(workbook.create_sheet("资格待复核"), [*review_rows, *[r for r in post_rows if r.get("activity_zone_status") != "confirmed"]],
                [("eligibility_review", "待核验原因"), *POST_COLUMNS], hyperlink_key="post_url")
    _fill_table(workbook.create_sheet("抓取来源核对"), list(audit.get("sources") or []),
                [(k, v) for k, v in (("source", "来源"), ("tag", "标签"), ("start", "开始"), ("end", "结束"),
                 ("order", "排序方式"), ("author_id", "作者ID"), ("pages", "页数"), ("post_count", "帖子数"), ("status", "状态"), ("reason", "说明"))])

    rules_sheet = workbook.create_sheet("规则与口径")
    rule_rows = _rule_rows(post_rows, comment_rows, warnings)
    rules_sheet.append(["项目", "说明"])
    for key, value in rule_rows:
        rules_sheet.append([key, value])
    _style_sheet(rules_sheet, wide_columns={1: 28, 2: 115})

    path.parent.mkdir(parents=True, exist_ok=True)
    workbook.save(path)


def _write_overview(sheet, post_rows, leaderboards, audit, review_rows, *, scope_post_count, captured_comment_count) -> None:
    """A short reading order; the complete evidence remains in the detail tabs."""
    sheet.sheet_view.showGridLines = False
    sheet.sheet_properties.tabColor = "244463"
    sheet.column_dimensions["A"].width = 18
    sheet.column_dimensions["B"].width = 25
    sheet.column_dimensions["C"].width = 22
    sheet.column_dimensions["D"].width = 20
    sheet.column_dimensions["E"].width = 18
    sheet.column_dimensions["F"].width = 25
    sheet.column_dimensions["G"].width = 4
    sheet.column_dimensions["H"].width = 46
    sheet["A2"] = "2026 暑期活动总览"
    sheet["A2"].font = Font(name="Arial", size=15, bold=True, color="244463")
    sheet["A3"] = f"{ACTIVITY_START:%Y-%m-%d %H:%M} 至 {ACTIVITY_END:%Y-%m-%d %H:%M}（北京时间，结束时刻不含）"
    sheet["A3"].font = Font(name="Arial", size=10, italic=True, color="637586")
    coverage = audit.get("coverage") or {}
    count_rows = list(leaderboards.get("all_stats") or [])
    metrics = [
        ("二创区作品", sum(row.get("activity_zone") == "二创区" for row in post_rows)),
        ("非二创区作品", sum(row.get("activity_zone") == "非二创区" for row in post_rows)),
        ("评论范围帖子", scope_post_count),
        ("实抓评论", captured_comment_count),
        ("评论者", len(count_rows)),
        ("评论待补抓帖", _int(coverage.get("partial_comment_posts"))),
    ]
    for index, (label, value) in enumerate(metrics):
        col = (index % 3) * 2 + 1
        row = 5 + index // 3
        label_cell = sheet.cell(row, col, label)
        if col > 1:
            label_cell.alignment = Alignment(vertical="center", indent=1)
        cell = sheet.cell(row, col + 1, value)
        cell.font = Font(name="Arial", size=11, bold=True, color="244463")
        cell.number_format = "#,##0"

    def band(row, title):
        for col in range(1, 7):
            cell = sheet.cell(row, col)
            cell.fill = PatternFill("solid", fgColor="244463")
            cell.font = Font(name="Arial", size=10, bold=True, color="FFFFFF")
        sheet.cell(row, 1, title)
        sheet.row_dimensions[row].height = 23

    def header(row, labels):
        for col, label in enumerate(labels, 1):
            cell = sheet.cell(row, col, label)
            cell.fill = PatternFill("solid", fgColor="E8EEF4")
            cell.font = Font(name="Arial", size=10, bold=True, color="244463")
            cell.alignment = Alignment(horizontal="center", vertical="center")
        sheet.row_dimensions[row].height = 22

    next_row = 9
    for zone in ("二创区", "非二创区"):
        zone_rows = sorted(
            (row for row in post_rows if row.get("activity_zone") == zone),
            key=lambda row: _int(row.get("activity_rank") or 10**9),
        )
        band(next_row, f"{zone}作品榜（{len(zone_rows)} 条，完整名单见“{zone}作品”）")
        header(next_row + 1, ["分区名次", "作者", "公告分", "综合分", "超话等级", "核验状态"])
        for offset, item in enumerate(zone_rows[:10], 2):
            row = next_row + offset
            values = [item.get("activity_rank"), item.get("user_name"), item.get("official_score"),
                      item.get("activity_score"), item.get("super_topic_level") or "未知",
                      {"provisional": "待核验", "verified_counts": "计数已核对"}.get(item.get("score_status"), item.get("score_status") or "")]
            for col, value in enumerate(values, 1):
                sheet.cell(row, col, value)
            sheet.cell(row, 5).alignment = Alignment(horizontal="center", vertical="center")
            sheet.cell(row, 6).alignment = Alignment(vertical="center", indent=1)
            sheet.cell(row, 2).hyperlink = f"#'{zone}作品'!A{offset}"
            sheet.cell(row, 2).font = Font(name="Arial", color="176BA0", underline="single")
            for col in (3, 4):
                sheet.cell(row, col).number_format = "#,##0.00"
        if not zone_rows:
            sheet.cell(next_row + 2, 1, "本次未发现可确认的该分区作品")
        next_row += max(3, min(10, len(zone_rows)) + 3)

    band(next_row, f"评论数量榜（{len(count_rows)} 位，完整名单见“评论数量榜”）")
    sheet.cell(next_row, 8, "范围：窗口内发布的超话帖及未进入超话的参赛帖；计入这些帖下所有实抓评论。")
    header(next_row + 1, ["名次", "评论者", "实抓评论", "自己帖", "他人帖", "活动时间内"])
    for offset, item in enumerate(count_rows[:20], 2):
        row = next_row + offset
        for col, value in enumerate((item.get("count_rank"), item.get("user_name"), item.get("comment_count"),
                                     item.get("own_post_comment_count"), item.get("other_post_comment_count"),
                                     item.get("in_window_comment_count")), 1):
            sheet.cell(row, col, value)
        sheet.cell(row, 2).hyperlink = f"#'评论数量榜'!A{offset}"
        sheet.cell(row, 2).font = Font(name="Arial", color="176BA0", underline="single")
    if not count_rows:
        sheet.cell(next_row + 2, 1, "本次没有可归属到 UID 的实抓评论")
    next_row += max(3, min(20, len(count_rows)) + 3)

    band(next_row, "评论质量参考（人工评审，不自动授奖）")
    header(next_row + 1, ["质量名次", "评论者", "参考分", "实抓评论", "评论获赞", "参与帖数"])
    for offset, item in enumerate(sorted(count_rows, key=lambda row: _int(row.get("quality_rank") or 10**9))[:10], 2):
        row = next_row + offset
        for col, value in enumerate((item.get("quality_rank"), item.get("user_name"), item.get("quality_score"),
                                     item.get("comment_count"), item.get("comment_likes_total"),
                                     item.get("commented_post_count")), 1):
            sheet.cell(row, col, value)
        sheet.cell(row, 3).number_format = "0.0000"
    next_row += max(3, min(10, len(count_rows)) + 3)

    band(next_row, "数据覆盖与人工复核")
    for offset, (label, value) in enumerate([
        ("未确认完整的评论帖子", _int(coverage.get("partial_comment_posts"))),
        ("评论接口数量缺口", _int(coverage.get("missing_comment_count"))),
        ("参赛作品计分待核验", _int(coverage.get("provisional_score_count"))),
        ("资格待复核帖子", len(review_rows)),
        ("等级未知参赛帖子", _int(coverage.get("unknown_level_post_count"))),
        ("未完成来源记录", _int(coverage.get("incomplete_sources"))),
    ], 1):
        sheet.cell(next_row + offset, 1, label)
        sheet.cell(next_row + offset, 2, value)
    sheet.cell(next_row + 1, 8, "排名是已抓数据的暂定结果。缺口、资格、等级和质量奖项需人工核验。")
    sheet.cell(next_row + 2, 8, "细节见“评论覆盖核对”“资格待复核”“抓取来源核对”“规则与口径”。")
    for row in sheet.iter_rows():
        for cell in row:
            if cell.value is not None and cell.font.name != "Arial":
                cell.font = Font(name="Arial", size=10, color="273542")
            if cell.value is not None and cell.alignment.vertical is None:
                cell.alignment = Alignment(horizontal=cell.alignment.horizontal, vertical="center",
                                           wrap_text=False, indent=cell.alignment.indent)
    sheet.print_options.horizontalCentered = True
    sheet.sheet_properties.pageSetUpPr.fitToPage = True
    sheet.page_setup.fitToWidth = 1
    sheet.page_setup.fitToHeight = 0


def _fill_table(
    sheet,
    rows: list[dict[str, Any]],
    columns: list[tuple[str, str]],
    hyperlink_key: str = "",
) -> None:
    sheet.append([label for _, label in columns])
    link_column = next((index for index, (key, _) in enumerate(columns, start=1) if key == hyperlink_key), 0)
    for row in rows:
        sheet.append([_cell(row.get(key)) for key, _ in columns])
        for cell in sheet[sheet.max_row]:
            if isinstance(cell.value, str):
                cell.data_type = "s"
        if link_column:
            cell = sheet.cell(sheet.max_row, link_column)
            if cell.value:
                cell.hyperlink = str(cell.value)
                cell.style = "Hyperlink"
    widths: dict[int, float] = {}
    for index, (_, label) in enumerate(columns, start=1):
        if label in {"帖子正文", "原图链接", "图片本地路径", "评论内容", "评论图片", "人工复核备注"}:
            widths[index] = 55
        elif "来源" in label or "状态" in label or "标签" in label:
            widths[index] = 28
        elif "链接" in label:
            widths[index] = 42
        else:
            widths[index] = max(12, min(22, len(label) * 2 + 2))
    _style_sheet(sheet, wide_columns=widths)


def _style_sheet(sheet, *, wide_columns: dict[int, float]) -> None:
    sheet.sheet_view.showGridLines = False
    sheet.freeze_panes = "A2"
    sheet.auto_filter.ref = sheet.dimensions
    sheet.row_dimensions[1].height = 30
    header_fill = PatternFill("solid", fgColor="244463")
    for cell in sheet[1]:
        cell.font = Font(name="Arial", size=10, bold=True, color="FFFFFF")
        cell.fill = header_fill
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
    for index, width in wide_columns.items():
        sheet.column_dimensions[get_column_letter(index)].width = width
    for row in sheet.iter_rows(min_row=2):
        for cell in row:
            cell.alignment = Alignment(vertical="top", wrap_text=True)


def _rule_rows(post_rows: list[dict[str, Any]], comment_rows: list[dict[str, Any]], warnings: list[str]) -> list[tuple[str, str]]:
    model_text = "；".join(
        f"{name}: τ={model['tau_days']}天, shape={model['shape']}, 上限={model['cap']}, 综合权重={model['weight']}"
        for name, model in ACTIVITY_TIME_MODELS.items()
    )
    unknown_levels = len({row.get("author_id") for row in post_rows if row.get("super_topic_level_status") != "fetched"})
    return [
        ("活动", ACTIVITY_NAME),
        ("活动时间", f"{ACTIVITY_START:%Y-%m-%d %H:%M}（含）至 {ACTIVITY_END:%Y-%m-%d %H:%M}（不含）"),
        ("活动标签", "；".join(f"#{tag}#" for tag in ACTIVITY_TAGS)),
        ("公告原始分", "点赞×0.3 + 非楼主评论×0.5 + 楼主有效回复×0.2 + 转发×0.1"),
        ("评论计数口径", "评论按ID去重；楼主连续回复计一轮，被对方回复后可开启下一轮，每根评论最多3轮。未抓到的评论不冒充实测计分，单列缺口和分数上界。"),
        ("综合活动分", "保留公告原始分，同时用三条非线性成熟曲线估算临近截止帖的短观察期；三模型按25%/50%/25%加权。"),
        ("时间模型参数", model_text),
        ("同作者多帖", "二创区/非二创区独立排序，同作者在每个分区各取最高分；作者榜按综合分最高帖，公告分最高帖另外标记。双标签帖待人工确认分区。"),
        ("评论员范围", "活动时间窗口内全部超话帖，并入未进入超话的参赛帖。数量榜保留所有实抓评论（含帖主回复），另列自己/他人帖、窗口内/外数量；质量分仅作评审参考，不自动授奖。"),
        ("评论质量参考", "ln(1+评论总获赞/(评论条数+5)) × min(1,参与帖子数/3)。请结合全文判断认真程度、金句与刷评。"),
        ("时间口径", "互动数据是抓取时快照，非截止日历史快照；时间补偿按真实采集时帖龄，不能给已成熟的新近活动帖重复补偿。等级同样只代表抓取时可见等级。"),
        ("抓取来源", "超话最新流 + 超话推荐流 + 两个标签的微博原帖搜索 + 本地帖子归档，按帖子ID合并。"),
        ("AI与刷量", "微博AI图片信号只作提示，不自动定罪；AI作图、刷量、水军等必须人工复核后决定是否取消资格。"),
        ("超话等级", f"从超话卡片 topic_<超话ID>_lvN 提取；仍有 {unknown_levels} 位作者需人工核验，未知不能自动视为新人。"),
        ("参赛帖总数", str(len(post_rows))),
        ("已抓评论总数", str(len(comment_rows))),
        ("抓取警告", "\n".join(warnings) if warnings else "无"),
    ]


def _cell(value: Any) -> Any:
    if value is None:
        return ""
    if isinstance(value, (int, float, bool, str)):
        return value
    if isinstance(value, (list, tuple, set)):
        return " | ".join(str(item) for item in value)
    return json.dumps(value, ensure_ascii=False, default=str)


def _int(value: Any) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


SCOPE_COLUMNS = [("post_id", "帖子ID"), ("user_name", "帖主"), ("publish_time", "发布时间"),
    ("post_url", "帖子链接"), ("activity_zone", "参赛分区"), ("comments", "接口显示评论数"),
    ("current_comment_count", "本次可见评论数"), ("unresolved_comment_count", "评论缺口"),
    ("comment_coverage", "本次覆盖率"), ("comment_status", "完成状态"),
    ("comment_errors", "错误原因"), ("comment_fetched_at", "评论采集时间")]


def _csv_cell(value):
    value = _cell(value)
    if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@")):
        return "'" + value
    return value


def _write_review_html(path, posts, scope_posts, leaderboards, audit, review, warnings):
    """Portable offline review: no remote scripts, text is always escaped."""
    def e(value):
        return escape(str(value if value is not None else ""), quote=True)

    def status(value):
        return e({"complete": "数量核对通过", "partial": "待补抓", "blocked": "登录受限",
                  "provisional": "暂定分数，需复核", "verified_counts": "计分数据已核对"}.get(value, value))

    def local_images(value, alt):
        images = []
        for raw in str(value or "").split("|"):
            image = Path(raw.strip())
            if raw.strip() and image.is_file():
                try:
                    relative = image.resolve().relative_to(path.parent.resolve()).as_posix()
                except ValueError:
                    continue
                images.append(f'<a href="{e(relative)}"><img loading="lazy" src="{e(relative)}" alt="{e(alt)}"></a>')
        return ''.join(images)

    def comments_html(post):
        return "".join(f'<li><b>{e(c.get("user_name"))}</b> · {e(c.get("created_at"))} · 赞 {e(c.get("like_counts", 0))}'
                       f'{" · 历史记录，本次不可见" if c.get("current_capture") is False else ""}'
                       f'<p>{e(c.get("text"))}</p><div class="images">{local_images(c.get("image_local_paths"), "评论图片")}</div></li>'
                       for c in post.get("all_comments_data") or [])

    cards_by_zone = {"二创区": [], "非二创区": [], "资格待复核": []}
    for post in [*posts, *review]:
        pid = str(post.get("post_id") or "")
        zone = post.get("activity_zone") if post.get("activity_zone") in ("二创区", "非二创区") else "资格待复核"
        images = local_images(post.get("image_local_paths"), "帖子原图")
        url = str(post.get("post_url") or "")
        link = f'<a href="{e(url)}" target="_blank" rel="noreferrer">打开原帖</a>' if url.startswith(("https://weibo.com/", "https://m.weibo.cn/")) else ""
        cards_by_zone[zone].append(f'''<article id="post-{e(pid)}" data-zone="{e(zone)}" data-id="{e(pid)}">
<h3>{e(post.get('activity_zone') or '资格待复核')} · #{e(post.get('activity_rank', ''))} · {e(post.get('user_name'))}</h3>
<p>{e(post.get('publish_time'))} · {link} · 超话等级 {e(post.get('super_topic_level') or '未知')}</p>
<p>公告分 {e(post.get('official_score'))} · 综合分 {e(post.get('activity_score'))} · 状态 {status(post.get('score_status') or post.get('eligibility_review'))}</p>
<p>本次可见 {e(post.get('current_comment_count', len(post.get('all_comments_data') or [])))}/{e(post.get('comments', 0))} · 含历史实抓 {len(post.get('all_comments_data') or [])} · {status(post.get('comment_status'))}</p>
<div class="body">{e(post.get('content'))}</div><div class="images">{images}</div>
<details><summary>查看全部 {len(post.get('all_comments_data') or [])} 条评论</summary><ul>{comments_html(post)}</ul></details>
<label>人工复核：资格、新人、AI/刷量、脑洞、话题、特别奖及备注<textarea data-note="{e(pid)}" rows="3"></textarea></label></article>''')
    count_stats = list(leaderboards.get("all_stats") or [])
    commenter_rows = "".join(f'<tr data-count="{e(r.get("count_rank"))}" data-quality="{e(r.get("quality_rank"))}"><td>{e(r.get("count_rank"))}</td><td>{e(r.get("user_name"))}<br><small>{e(r.get("user_id"))}</small></td><td>{e(r.get("comment_count"))}</td>'
        f'<td>{e(r.get("own_post_comment_count"))}</td><td>{e(r.get("other_post_comment_count"))}</td><td>{e(r.get("in_window_comment_count"))}</td><td>{e(r.get("commented_post_count"))}</td>'
        f'<td>{e(r.get("comment_likes_total"))}</td><td>{e(r.get("quality_rank"))}</td><td>{e(r.get("quality_score"))}</td>'
        f'<td><textarea rows="2" aria-label="{e(r.get("user_name"))} 评论员复核备注" data-note="commenter:{e(r.get("user_id"))}"></textarea></td></tr>'
        for r in count_stats)
    zone_sections = []
    for zone, anchor in (("二创区", "fanwork"), ("非二创区", "nonfanwork")):
        zone_posts = sorted((p for p in posts if p.get("activity_zone") == zone),
                            key=lambda p: _int(p.get("activity_rank") or 10**9))
        rows = "".join(f'<tr><td>{e(p.get("activity_rank"))}</td><td><a href="#post-{e(p.get("post_id"))}">{e(p.get("user_name"))}</a></td>'
                       f'<td>{e(p.get("publish_time"))}</td><td>{e(p.get("official_score"))}</td><td>{e(p.get("activity_score"))}</td>'
                       f'<td>{e(p.get("super_topic_level") or "未知")}</td><td>{status(p.get("score_status"))}</td></tr>'
                       for p in zone_posts)
        if not rows:
            rows = '<tr><td colspan="7">本次未发现可确认作品</td></tr>'
        author_posts = sorted((p for p in zone_posts if p.get("author_composite_best")),
                              key=lambda p: _int(p.get("author_composite_rank") or 10**9))
        author_rows = "".join(
            f'<tr><td>{e(p.get("author_composite_rank"))}</td><td><a href="#post-{e(p.get("post_id"))}">{e(p.get("user_name"))}</a></td>'
            f'<td>{e(p.get("activity_score"))}</td><td>{e(p.get("official_score"))}</td>'
            f'<td>{e(p.get("author_entry_count"))}</td><td>{e(p.get("super_topic_level") or "未知")}</td></tr>'
            for p in author_posts
        ) or '<tr><td colspan="6">本次没有已计算的作者排名</td></tr>'
        zone_sections.append(f'<section id="{anchor}"><h2>{zone}作品榜 <small>{len(zone_posts)} 条</small></h2>'
            f'<p>本区单独排名；点作者可查看原帖、图片、全部实抓评论及人工复核栏。</p>'
            f'<div class="table-wrap"><table><thead><tr><th>区内名次</th><th>作者 / 详情</th><th>发布时间</th>'
            f'<th>公告分</th><th>综合分</th><th>超话等级</th><th>核验状态</th></tr></thead><tbody>{rows}</tbody></table></div>'
            f'<details><summary>{zone}作者榜（每位作者本区只取综合分最高帖，{len(author_posts)} 位）</summary>'
            f'<div class="table-wrap"><table><thead><tr><th>作者名次</th><th>作者 / 最高分帖子</th><th>综合分</th>'
            f'<th>公告分</th><th>参赛帖数</th><th>超话等级</th></tr></thead><tbody>{author_rows}</tbody></table></div></details></section>')
    entry_ids = {str(p.get("post_id") or "") for p in posts}
    scope_comments = "".join(f'<details class="scope-post"><summary>{e(p.get("user_name"))} · {e(p.get("publish_time"))} · {e(p.get("post_id"))} · '
        f'本次 {e(p.get("current_comment_count",len(p.get("all_comments_data") or [])))}/{e(p.get("comments",0))} · {status(p.get("comment_status"))}</summary>'
        f'<p class="body">{e(clean_post_text(p.get("raw_content") or p.get("content")))}</p><ul>{comments_html(p)}</ul></details>'
        for p in scope_posts if str(p.get("post_id") or "") not in entry_ids)
    coverage = audit.get("coverage") or {}
    header = f'''<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>2026 暑期活动总览与复核</title><style>
:root{{color-scheme:light}}*{{box-sizing:border-box}}html{{scroll-behavior:smooth;scroll-padding-top:76px}}
body{{font:15px/1.6 system-ui,"Microsoft YaHei",sans-serif;margin:0;background:#f3f6f9;color:#243140}}
main{{max-width:1260px;margin:auto;padding:26px 22px 60px}}h1{{font-size:28px;margin:0 0 6px}}h2{{font-size:21px;margin:0 0 10px}}h3{{margin:0 0 10px}}
p{{margin:8px 0 14px}}nav{{position:sticky;top:0;z-index:10;background:#244463;color:#fff;padding:12px 22px;display:flex;gap:18px;flex-wrap:wrap;box-shadow:0 3px 12px #20364b22}}
nav a{{color:#fff;text-decoration:none}}nav a:hover{{text-decoration:underline}}a{{color:#176c9f}}section,article{{background:white;padding:22px;margin:18px 0;border:1px solid #dce4eb;border-radius:10px;box-shadow:0 2px 9px #24314008}}
.lead{{color:#536476}}.metrics{{display:grid;grid-template-columns:repeat(auto-fit,minmax(170px,1fr));gap:10px;margin:18px 0}}.metric{{background:#fff;border:1px solid #dce4eb;border-radius:9px;padding:12px 16px}}.metric strong{{display:block;font-size:23px;color:#244463}}
.metric span{{color:#5a6d7d}}.alert{{background:#fff8e9;border:1px solid #e6ce91;padding:13px 16px;border-radius:8px;color:#744e1f;white-space:pre-wrap}}
.body,li p{{white-space:pre-wrap;overflow-wrap:anywhere}}.images{{display:flex;gap:10px;flex-wrap:wrap}}img{{max-width:220px;max-height:280px;object-fit:contain}}
textarea{{width:98%;font:inherit}}input,button,select{{font:inherit;padding:7px}}.controls{{display:flex;gap:10px;flex-wrap:wrap;align-items:center;margin:12px 0}}.controls input{{min-width:250px}}
.table-wrap{{overflow-x:auto}}table{{border-collapse:collapse;width:100%;font-variant-numeric:tabular-nums}}th,td{{padding:8px 10px;border-bottom:1px solid #e2e9ef;text-align:left;vertical-align:top}}th{{background:#eaf0f5;color:#244463;white-space:nowrap}}tbody tr:nth-child(even){{background:#fafcfd}}td textarea{{min-width:140px}}small{{color:#687786}}details{{padding:8px 0}}.scope-post{{border-bottom:1px solid #e2e9ef}}.subhead{{margin:28px 0 8px;color:#244463}}[hidden]{{display:none!important}}
</style><nav><a href="#overview">总览</a><a href="#fanwork">二创区作品榜</a><a href="#nonfanwork">非二创区作品榜</a><a href="#commenters">评论数量榜</a><a href="#entries">作品人工复核</a><a href="#scope">全部评论底稿</a></nav><main>
<header id="overview"><h1>2026 暑期活动总览与复核</h1><p class="lead">{ACTIVITY_START:%Y-%m-%d %H:%M} 至 {ACTIVITY_END:%Y-%m-%d %H:%M}（北京时间，结束时刻不含）。作品两区独立排名，评论员单独统计。</p></header>
<div class="metrics"><div class="metric"><strong>{sum(p.get('activity_zone') == '二创区' for p in posts)}</strong><span>二创区作品</span></div>
<div class="metric"><strong>{sum(p.get('activity_zone') == '非二创区' for p in posts)}</strong><span>非二创区作品</span></div>
<div class="metric"><strong>{len(scope_posts)}</strong><span>评论统计范围帖子</span></div>
<div class="metric"><strong>{sum(len(p.get('all_comments_data') or []) for p in scope_posts)}</strong><span>实抓评论</span></div>
<div class="metric"><strong>{len(count_stats)}</strong><span>可归属评论者</span></div>
<div class="metric"><strong>{e(coverage.get('partial_comment_posts','未知'))}</strong><span>评论待补抓帖子</span></div></div>
<p class="lead">排名依据已抓到的互动快照；未抓到的评论不计作实测成绩。评论数量榜覆盖窗口内发布的全部超话帖，以及未进入超话的参赛帖。</p>
{f'<div class="alert"><b>采集与复核提醒</b><br>{e(chr(10).join(warnings))}</div>' if warnings else ''}
{''.join(zone_sections)}
<section id="commenters"><h2>评论数量榜 <small>{len(count_stats)} 位</small></h2>
<p>按这些帖子下<strong>全部实抓评论</strong>排序，包含帖主回复与截止后新增评论；活动时间内评论数另列。质量参考分可切换查看，但不自动决定“最佳评论员”。</p>
<div class="controls"><input id="commenter-query" placeholder="查评论者昵称或 UID"><select id="commenter-order" aria-label="评论员排序"><option value="count">按评论数量排名</option><option value="quality">按质量参考排名</option></select></div>
<div class="table-wrap"><table><thead><tr><th>数量名次</th><th>评论者</th><th>实抓总数</th><th>自己帖</th><th>他人帖</th><th>活动时间内</th><th>参与帖数</th><th>获赞</th><th>质量名次</th><th>质量参考分</th><th>人工复核</th></tr></thead><tbody>{commenter_rows}</tbody></table></div></section>
<section id="coverage"><h2>数据覆盖与资格复核</h2><div class="table-wrap"><table><tbody>
<tr><th>评论待补抓帖子</th><td>{e(coverage.get('partial_comment_posts','未知'))}</td><th>评论接口数量缺口</th><td>{e(coverage.get('missing_comment_count','未知'))}</td></tr>
<tr><th>参赛作品计分待核验</th><td>{e(coverage.get('provisional_score_count','未知'))}</td><th>资格待复核帖子</th><td>{len(review)}</td></tr>
<tr><th>等级未知参赛帖子</th><td>{e(coverage.get('unknown_level_post_count','未知'))}</td><th>未完成来源记录</th><td>{e(coverage.get('incomplete_sources','未知'))}</td></tr>
</tbody></table></div><p>新人奖需结合等级与发帖历史人工确认；AI图片信号、刷评嫌疑、最佳脑洞及其他特别奖也不自动判定。逐帖缺口与来源见 XLSX“评论覆盖核对”“抓取来源核对”。</p></section>
<section id="entries"><h2>全部参赛作品与人工复核</h2><div class="controls"><select id="zone"><option value="">全部作品</option><option>二创区</option><option>非二创区</option><option>资格待复核</option></select>
<input id="query" placeholder="查作者、帖子或正文"><button id="save">导出复核备注 JSON</button><label>导入备注 <input id="import" type="file" accept="application/json"></label></div>
<h3 class="subhead">二创区</h3>{''.join(cards_by_zone['二创区'])}<h3 class="subhead">非二创区</h3>{''.join(cards_by_zone['非二创区'])}
<h3 class="subhead">资格待复核</h3>{''.join(cards_by_zone['资格待复核']) or '<p>本次没有单独的资格待复核帖子。</p>'}</section>
<section id="scope"><h2>全部评论底稿</h2><p>这里列出普通超话帖的实抓评论；参赛帖评论已放在对应作品详情。完整逐条表见 XLSX“全部评论”或 activity_comments.csv。</p>
<input id="scope-query" placeholder="查帖子、评论作者或评论全文">{scope_comments}</section>
<p id="note-status">备注暂存在本浏览器；请导出 JSON 备份。重新生成报告不会自动合并旧备注。</p></main>'''
    script = '''<script>
const key='activity-review:'+location.pathname;let notes={};try{notes=JSON.parse(localStorage.getItem(key)||'{}')}catch(e){}
function restore(){document.querySelectorAll('[data-note]').forEach(x=>x.value=notes[x.dataset.note]||'')};restore();
document.querySelectorAll('[data-note]').forEach(x=>x.addEventListener('input',()=>{notes[x.dataset.note]=x.value;try{localStorage.setItem(key,JSON.stringify(notes))}catch(e){document.querySelector('#note-status').textContent='浏览器禁止本地存储，请导出 JSON 保存备注。'}}));
function filter(){const z=document.querySelector('#zone').value,q=document.querySelector('#query').value.toLowerCase();document.querySelectorAll('article').forEach(x=>x.hidden=(z&&x.dataset.zone!==z)||!x.textContent.toLowerCase().includes(q))}
document.querySelector('#zone').onchange=filter;document.querySelector('#query').oninput=filter;
document.querySelector('#scope-query').oninput=e=>{const q=e.target.value.toLowerCase();document.querySelectorAll('.scope-post').forEach(x=>x.hidden=!x.textContent.toLowerCase().includes(q))};
document.querySelector('#commenter-query').oninput=e=>{const q=e.target.value.toLowerCase();document.querySelectorAll('#commenters tbody tr').forEach(x=>x.hidden=!x.textContent.toLowerCase().includes(q))};
document.querySelector('#commenter-order').onchange=e=>{const body=document.querySelector('#commenters tbody');[...body.rows].sort((a,b)=>Number(a.dataset[e.target.value])-Number(b.dataset[e.target.value])).forEach(x=>body.appendChild(x))};
document.querySelector('#save').onclick=()=>{const a=document.createElement('a'),u=URL.createObjectURL(new Blob([JSON.stringify({schema_version:1,notes},null,2)],{type:'application/json'}));a.href=u;a.download='activity_review_notes.json';a.click();setTimeout(()=>URL.revokeObjectURL(u),1000)};
document.querySelector('#import').onchange=async e=>{try{const d=JSON.parse(await e.target.files[0].text());if(!d.notes||typeof d.notes!=='object')throw Error();notes={...notes,...d.notes};restore();localStorage.setItem(key,JSON.stringify(notes))}catch(err){alert('备注文件无效或浏览器不允许本地保存')}};
</script></html>'''
    path.write_text(header + script, encoding="utf-8")
