from __future__ import annotations

import re
from contextlib import suppress
from copy import deepcopy
from pathlib import Path
from typing import Any

from core.run_guard import reserve_runs
from core.cache import CacheStore, read_manifest, sanitize_for_cache
from core.errors import ReexportCacheMissingError, ReexportError
from export.context import ExportContext
from export.activity_exporter import export_activity_package
from export.docx_exporter import export_weekly_report_sum_docx
from export.image_report import export_image_report
from export.manifest import build_manifest, finish_report, manifest_to_result as _manifest_to_result
from export.scheduler import generate_reports
from core.formats import normalize_export_types as _normalize_export_types, DEFAULT_EXPORT_TYPES as DEFAULT_EXPORT_TYPES
from export.summary_exporter import analyze_active_period, build_summary
from modules.comments.ranking import build_comment_leaderboards
from modules.comments.selection import apply_comment_selection
from modules.activity_rules import ACTIVITY_REPORT_MODE
from modules.topic import build_report_title
from modules.text_cleaning import clean_post_text
from modules.images.media_policy import sanitize_still_media, filter_image_manifest


def reexport_from_cache(
    run_dir: Path,
    selected_post_ids: list[str] | None = None,
    export_types: list[str] | None = None,
) -> dict[str, Any]:
    with reserve_runs(run_dir):
        return _reexport_from_cache(run_dir, selected_post_ids, export_types)


def _reexport_from_cache(
    run_dir: Path, selected_post_ids: list[str] | None, export_types: list[str] | None
) -> dict[str, Any]:
    store = CacheStore(run_dir)
    ok, missing = store.has_required_for_reexport()
    if not ok:
        raise ReexportCacheMissingError(
            "缓存文件不完整，无法重新生成报告",
            f"缺少：{', '.join(missing)}。请重新执行一次完整任务，或选择包含完整 cache 的运行目录。",
        )

    run_config = store.read_stage("run_config") or {}
    posts_all = store.read_stage("posts_scored")
    if not posts_all:
        posts_all = store.read_stage("posts_hydrated")
    if not isinstance(posts_all, list) or (not posts_all and run_config.get("report_mode") != ACTIVITY_REPORT_MODE):
        raise ReexportError("帖子缓存为空，无法重新生成报告", "请重新执行一次完整任务。")

    if str(run_config.get("report_mode") or "") == ACTIVITY_REPORT_MODE:
        return _reexport_activity(run_dir, store, posts_all, run_config)
    selected_posts = _resolve_selected_posts(store, posts_all, selected_post_ids)
    community_stats = store.read_stage("community_stats") or {}
    images_manifest = store.read_stage("images_manifest") or {}
    images_manifest = filter_image_manifest(selected_posts, images_manifest)
    selected_posts = _restore_image_paths_from_manifest(run_dir, selected_posts, images_manifest)
    for post in selected_posts:
        post["content"] = clean_post_text(post.get("content"), post.get("raw_content"))
        sanitize_still_media(post)
    warnings = []
    warnings.extend(list(community_stats.get("warnings") or [])) if isinstance(community_stats, dict) else None
    warnings.extend(_collect_missing_image_warnings(run_dir, selected_posts))

    export_set = _normalize_export_types(export_types)
    summary = build_summary(selected_posts)
    all_posts_summary = build_summary(posts_all)
    leaderboards = build_comment_leaderboards(posts_all, top_n=3)
    saved_selection = store.read_stage("comment_selection")
    if isinstance(saved_selection, dict) and "selected" in saved_selection:
        original_boards = community_stats.get("leaderboards") or leaderboards
        leaderboards = apply_comment_selection(original_boards, saved_selection["selected"])
    active_period = (
        community_stats.get("active_period")
        if isinstance(community_stats, dict) and isinstance(community_stats.get("active_period"), dict)
        else analyze_active_period(posts_all)
    )
    report_title = _report_title_from_config(run_config)
    export_config = dict(run_config) if isinstance(run_config, dict) else {}
    export_config["report_title"] = report_title

    ctx = ExportContext(
        run_dir=run_dir,
        selected_posts=selected_posts,
        all_posts=posts_all,
        config=export_config | {"leaderboards": leaderboards},
        stats=summary,
        images_manifest=images_manifest if isinstance(images_manifest, dict) else None,
        warnings=warnings,
        failed_images=list((images_manifest or {}).get("failed", [])) if isinstance(images_manifest, dict) else [],
        reexport=True,
    )

    try:
        previous = read_manifest(run_dir, {}) or {}
        files = generate_reports(ctx, export_set, active_period=active_period, all_summary=all_posts_summary,
                                 previous=previous, combined=export_weekly_report_sum_docx,
                                 render=export_image_report)
        if "docx" in export_set:
            _remove_superseded_docx(run_dir, set(files["docx"] + [files["docx_sum"]]), warnings)
        _remove_legacy_report_files(run_dir)
    except PermissionError as err:
        raise ReexportError("文件写入失败", "请关闭正在打开的 Word/Excel 文件后重试。") from err
    except OSError as err:
        raise ReexportError("文件写入失败", "请确认导出目录可写，并关闭正在打开的导出文件后重试。") from err

    manifest = build_manifest(
        ctx,
        files,
        warnings=[],
        failed_images=len((images_manifest or {}).get("failed", [])) if isinstance(images_manifest, dict) else 0,
        previous=previous,
        status="reexported",
    )
    store.write_stage("run_config", export_config)
    store.write_stage("selected_posts", selected_posts)
    store.write_stage("images_manifest", images_manifest)
    _, archive = finish_report(run_dir, manifest)
    return {
        "message": "重新生成完成",
        "manifest": sanitize_for_cache(manifest),
        "result": {**_manifest_to_result(run_dir, manifest), "zip_path": str(archive or "")},
    }


def _reexport_activity(run_dir: Path, store: CacheStore, posts: list[dict], config: dict) -> dict:
    from modules.activity_rules import apply_activity_scores
    from modules.activity_stats import build_activity_comment_leaderboards
    from modules.activity_pipeline import ActivityPipeline
    from datetime import datetime

    community = store.read_stage("community_stats") or {}
    warnings = list(community.get("warnings") or [])
    scope = store.read_stage("activity_comment_posts")
    if not isinstance(scope, list):
        scope = posts
        warnings.append("旧版缓存仅含参赛帖评论，无法离线补回全超话评论；请运行新版活动抓取补全。")
    images = store.read_stage("images_manifest") or {}
    # Restore all entries, regardless of any report-oriented selected IDs.
    posts = _restore_image_paths_from_manifest(run_dir, posts, images)
    scope = _restore_image_paths_from_manifest(run_dir, scope, images)
    for post in posts:
        if int(config.get("activity_pipeline_version") or 0) < 2:
            comments = post.get("all_comments_data") or []
            from modules.activity_comments import author_reply_rounds
            post["non_author_comments"] = sum(bool(c.get("user_id")) and str(c.get("user_id")) != str(post.get("author_id")) for c in comments)
            post["author_replies"] = author_reply_rounds(comments, str(post.get("author_id") or ""))
            post["comment_status"] = "legacy_needs_refresh"
            ActivityPipeline.score(post)
    observed = next((p.get("score_observed_at") for p in posts if p.get("score_observed_at")), config.get("created_at"))
    try:
        when = datetime.fromisoformat(str(observed))
    except ValueError:
        when = datetime.now()
    apply_activity_scores(posts, reference_time=when)
    boards = build_activity_comment_leaderboards(scope)
    audit = store.read_stage("activity_audit") or {"coverage": {"status": "legacy_needs_refresh"}, "sources": []}
    review = store.read_stage("activity_review_candidates") or []
    files = export_activity_package(posts, run_dir, comment_posts=scope, audit=audit,
                                    review_candidates=review, leaderboards=boards, warnings=warnings)
    files["images"] = run_dir / "images"
    ctx = ExportContext(run_dir=run_dir, selected_posts=posts, all_posts=posts, config=config,
                        stats={"total_posts": len(posts)}, warnings=warnings, images_manifest=images, reexport=True)
    manifest = build_manifest(ctx, files, previous=read_manifest(run_dir, {}) or {}, status="reexported")
    manifest["activity_coverage"] = audit.get("coverage") or {}
    store.write_stage("posts_scored", posts)
    store.write_stage("selected_posts", posts)
    _, archive = finish_report(run_dir, manifest)
    return {"message": "活动复核包已重新生成（离线重生成不会补抓缺失数据）", "manifest": manifest,
            "result": {"run_dir": str(run_dir), "report_mode": "activity", "total_posts": len(posts),
                       **{k: str(v) for k, v in files.items()}, "warnings": manifest["warnings"], "manifest": manifest,
                       "zip_path": str(archive or ""),
                       "activity_coverage": audit.get("coverage") or {}}}


def _resolve_selected_posts(
    store: CacheStore,
    posts_all: list[dict],
    selected_post_ids: list[str] | None,
) -> list[dict]:
    if selected_post_ids is None:
        selected = store.read_stage("selected_posts")
        if not isinstance(selected, list) or not selected:
            raise ReexportError("缺少人工选择缓存，无法重新生成报告", "请重新完成一次人工筛选或重新执行任务。")
        return selected
    wanted = {str(post_id) for post_id in selected_post_ids if str(post_id).strip()}
    by_id = {str(post.get("post_id") or ""): post for post in posts_all}
    selected = [by_id[str(post_id)] for post_id in selected_post_ids if str(post_id) in by_id]
    missing = wanted - set(by_id)
    if missing:
        raise ReexportError("选择的帖子不在评分缓存中", f"缺少 post_id：{', '.join(sorted(missing))}。请检查缓存文件。")
    if not selected:
        raise ReexportError("没有可重新生成的入选帖子", "请至少选择一条缓存中的帖子。")
    return selected


def _report_title_from_config(config: Any) -> str:
    if not isinstance(config, dict):
        return build_report_title()
    explicit_title = str(config.get("report_title") or "").strip()
    if explicit_title:
        return explicit_title
    return build_report_title(
        config.get("super_topic_name"),
        config.get("super_topic"),
        config.get("report_mode") or "weekly",
    )


def _restore_image_paths_from_manifest(
    run_dir: Path,
    posts: list[dict],
    images_manifest: Any,
) -> list[dict]:
    if not isinstance(images_manifest, dict):
        return deepcopy(posts)

    success_rows = [row for row in list(images_manifest.get("success") or []) if isinstance(row, dict)]
    if not success_rows:
        return deepcopy(posts)

    rows_by_post: dict[str, dict[str, list[dict]]] = {}
    for row in success_rows:
        post_id = str(row.get("post_id") or "")
        image_type = str(row.get("type") or "")
        local_path = str(row.get("local_path") or "").strip()
        if not post_id or not image_type or not local_path:
            continue
        rows_by_post.setdefault(post_id, {}).setdefault(image_type, []).append(row)

    restored = deepcopy(posts)
    for post in restored:
        if not isinstance(post, dict):
            continue
        post_id = str(post.get("post_id") or "")
        grouped = rows_by_post.get(post_id) or {}
        post_rows = list(grouped.get("post_image") or [])
        comment_rows = list(grouped.get("comment_image") or [])

        post_paths = [_manifest_local_path(run_dir, row) for row in post_rows]
        if post_paths:
            post["image_local_paths"] = " | ".join(post_paths)
            post["downloaded_image_count"] = len(post_paths)
            # Preserve the URL/file association across quality upgrades and
            # folder moves; positional guesses can drop or misassign old files.
            post["image_download_results"] = [
                row for row in post.get("image_download_results") or [] if row.get("type") != "post_image"
            ] + [dict(row, ok=True, local_path=_manifest_local_path(run_dir, row)) for row in post_rows] + [
                dict(row, ok=False) for row in images_manifest.get("failed") or []
                if str(row.get("post_id") or "") == post_id and row.get("type") == "post_image"
            ]

        comment_paths_all: list[str] = []
        comment_key = "all_comments_data" if post.get("download_all_comment_images") else "top_comments_data"
        comments = list(post.get(comment_key) or [])
        if comments and comment_rows:
            rows_by_url: dict[str, list[dict]] = {}
            for row in comment_rows:
                rows_by_url.setdefault(str(row.get("url") or ""), []).append(row)
            sequential_rows = list(comment_rows)

            for comment in comments:
                if not isinstance(comment, dict):
                    continue
                urls = _split_paths(comment.get("image_urls"))
                if urls:
                    comment["image_urls"] = " | ".join(urls)
                local_paths: list[str] = []
                for url in urls:
                    matched_row = _pop_manifest_row(rows_by_url, sequential_rows, url)
                    if matched_row:
                        local_paths.append(_manifest_local_path(run_dir, matched_row))
                if not local_paths and comment.get("image_local_paths"):
                    local_paths = _split_paths(comment.get("image_local_paths"))
                if local_paths:
                    comment["image_local_paths"] = " | ".join(local_paths)
                    comment_paths_all.extend(local_paths)

            post[comment_key] = comments

        if comment_paths_all:
            post["comment_image_local_paths"] = " | ".join(comment_paths_all)
            post["downloaded_comment_image_count"] = len(comment_paths_all)

        all_paths = post_paths + comment_paths_all
        if all_paths:
            post["image_local_paths_all"] = " | ".join(all_paths)

    return restored


def _manifest_local_path(run_dir: Path, row: dict) -> str:
    text = str(row.get("local_path") or "").strip()
    path = Path(text)
    if path.is_absolute():
        return str(path)
    return str((run_dir / path).resolve())


def _pop_manifest_row(
    rows_by_url: dict[str, list[dict]],
    sequential_rows: list[dict],
    url: str,
) -> dict | None:
    bucket = rows_by_url.get(str(url or ""))
    if bucket:
        row = bucket.pop(0)
        with suppress(ValueError):
            sequential_rows.remove(row)
        return row
    if sequential_rows:
        return sequential_rows.pop(0)
    return None


def _remove_superseded_docx(run_dir: Path, current: set[Path], warnings: list[str]) -> None:
    for path in run_dir.glob("weekly_report*.docx"):
        if path not in current and _is_generated_report_docx(path.name):
            try:
                path.unlink(missing_ok=True)
            except OSError as err:
                warnings.append(f"旧分卷 {path.name} 未清理，请按本次导出清单查看。{err}")


def _is_generated_report_docx(name: str) -> bool:
    return (
        name == "weekly_report.docx"
        or name == "weekly_report_sum.docx"
        or re.fullmatch(r"weekly_report_\d{2}\.docx", name) is not None
        or name == "warma_weekly_report.docx"
        or re.fullmatch(r"warma_weekly_report_\d{2}\.docx", name) is not None
    )


def _remove_legacy_report_files(run_dir: Path) -> None:
    for path in [run_dir / "warma_weekly_report.md", *run_dir.glob("warma_weekly_report*.docx")]:
        if path.exists() and (path.name == "warma_weekly_report.md" or _is_generated_report_docx(path.name)):
            path.unlink(missing_ok=True)


def _collect_missing_image_warnings(run_dir: Path, posts: list[dict]) -> list[str]:
    missing = 0
    for post in posts:
        for key in ("image_local_paths_all", "image_local_paths", "comment_image_local_paths"):
            for raw in _split_paths(post.get(key)):
                path = Path(raw)
                if not path.is_absolute():
                    path = run_dir / path
                if not path.exists():
                    missing += 1
    if not missing:
        return []
    return [f"有 {missing} 个本地图片路径不存在，报告已继续生成，请检查 images 目录。"]


def _split_paths(value: Any) -> list[str]:
    if isinstance(value, list):
        rows = [str(item).strip() for item in value]
    else:
        rows = [part.strip() for part in str(value or "").replace("\n", "|").split("|")]
    return [item for item in rows if item]
