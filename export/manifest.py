from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any

from core.quality import integrity
from core.cache import sanitize_for_cache, write_manifest_json
from export.archive import archive_destination, export_zip
from export.context import ExportContext
from modules.weibo_url import parse_super_topic_id


def build_manifest(
    ctx: ExportContext,
    files: dict[str, Any],
    warnings: list[str] | None = None,
    failed_images: int | None = None,
    previous: dict[str, Any] | None = None,
    status: str = "completed",
) -> dict[str, Any]:
    run_dir = ctx.run_dir.resolve()
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    previous = previous if isinstance(previous, dict) else {}
    run_id = run_dir.name
    config = sanitize_for_cache(ctx.config or {})
    super_topic = str(config.get("super_topic") or "")
    reexport_count = int(previous.get("reexport_count") or 0)
    if ctx.reexport:
        reexport_count += 1

    failed_image_count = int(failed_images or 0)
    failed_image_rows = list(ctx.failed_images or [])
    if isinstance(ctx.images_manifest, dict):
        failed_image_rows = failed_image_rows or list(ctx.images_manifest.get("failed") or [])
        if not failed_image_count:
            failed_image_count = len(failed_image_rows)
    merged_warnings = [*list(ctx.warnings or []), *list(warnings or [])]

    manifest = {
        "schema_version": 1,
        "run_id": run_id,
        "created_at": str(previous.get("created_at") or now),
        "updated_at": now,
        "tool": "weibo_super_stats",
        "super_topic": super_topic,
        "super_topic_name": str(config.get("super_topic_name") or ""),
        "report_title": str(config.get("report_title") or ""),
        "report_mode": str(config.get("report_mode") or "weekly"),
        "report_month": str(config.get("report_month") or ""),
        "super_topic_id": str(config.get("super_topic_id") or parse_super_topic_id(super_topic) or ""),
        "window_start": str(config.get("window_start") or ""),
        "window_end": str(config.get("window_end") or ""),
        "selected_count": len(ctx.selected_posts),
        "total_posts": len(ctx.all_posts),
        "counts_version": 2,
        "eligible_count": config.get("eligible_count", previous.get("eligible_count")),
        "candidate_count": int(config.get("candidate_count") or previous.get("candidate_count") or 0),
        "status": status,
        "files": {
            "markdown": _rel(run_dir, files.get("markdown")),
            "docx": [_rel(run_dir, path) for path in files.get("docx", []) or []],
            "docx_sum": _rel(run_dir, files.get("docx_sum")),
            "excel": _rel(run_dir, files.get("xlsx") or files.get("excel")),
            "xlsx": _rel(run_dir, files.get("xlsx") or files.get("excel")),
            "csv": _rel(run_dir, files.get("csv")),
            "summary": _rel(run_dir, files.get("summary")),
            "weibo_body": _rel(run_dir, files.get("weibo_body")),
            "images_dir": _rel(run_dir, files.get("images") or files.get("images_dir")),
            "images": _rel(run_dir, files.get("images") or files.get("images_dir")),
            "image_report_preview": _rel(run_dir, files.get("image_report_preview")),
            "image_report_pages": [_rel(run_dir, path) for path in files.get("image_report_pages", []) or []],
            "image_report_metadata": _rel(run_dir, files.get("image_report_metadata")),
            "activity_review": _rel(run_dir, files.get("activity_review")),
            "activity_posts_csv": _rel(run_dir, files.get("activity_posts_csv")),
            "activity_fanwork_csv": _rel(run_dir, files.get("activity_fanwork_csv")),
            "activity_nonfanwork_csv": _rel(run_dir, files.get("activity_nonfanwork_csv")),
            "activity_commenter_csv": _rel(run_dir, files.get("activity_commenter_csv")),
            "activity_comments_csv": _rel(run_dir, files.get("activity_comments_csv")),
            "activity_data_json": _rel(run_dir, files.get("activity_data_json")),
            "activity_html": _rel(run_dir, files.get("activity_html")),
            "activity_audit": _rel(run_dir, files.get("activity_audit")),
            "activity_scope_csv": _rel(run_dir, files.get("activity_scope_csv")),
        },
        "cache": {
            "run_config": "cache/run_config.json",
            "posts_raw": "cache/posts_raw.json",
            "posts_hydrated": "cache/posts_hydrated.json",
            "posts_scored": "cache/posts_scored.json",
            "candidates": "cache/candidates.json",
            "selection_audit": "cache/selection_audit.json",
            "comment_candidates": "cache/comment_candidates.json",
            "comment_selection": "cache/comment_selection.json",
            "selected_posts": "cache/selected_posts.json",
            "community_stats": "cache/community_stats.json",
            "images_manifest": "cache/images_manifest.json",
            "comments_dir": "cache/comments",
            "activity_comment_posts": "cache/activity_comment_posts.json",
            "activity_audit": "cache/activity_audit.json",
            "activity_review_candidates": "cache/activity_review_candidates.json",
        },
        "warnings": merged_warnings,
        "failed_image_count": failed_image_count,
        "failed_images": failed_image_rows,
        "reexport_count": reexport_count,
        "last_reexport_at": now if ctx.reexport else previous.get("last_reexport_at"),
        "stats": dict(ctx.stats or {}),
    }
    if manifest["report_mode"] in {"weekly", "monthly"}:
        manifest["integrity"] = integrity(ctx.all_posts, ctx.images_manifest)
    if previous.get("stage_seconds"):
        manifest["stage_seconds"] = previous["stage_seconds"]
    return sanitize_for_cache(manifest)


def write_manifest(run_dir: Path, manifest: dict[str, Any]) -> Path:
    return write_manifest_json(run_dir, manifest)


def finish_report(run_dir: Path, manifest: dict[str, Any]) -> tuple[Path, Path | None]:
    """Finalize after the last cache write. Only include the current report set."""
    target = archive_destination(run_dir)
    # The sibling archive is not an in-directory file or a cleanup target.
    manifest["zip_name"] = target.name
    path = write_manifest(run_dir, manifest)
    members = ["manifest.json", "cache"]
    for value in manifest["files"].values():
        if value:
            members.extend(value if isinstance(value, list) else [value])
    archive = export_zip(run_dir, members, manifest["warnings"], destination=target)
    if archive is None:
        manifest.pop("zip_name")
        write_manifest(run_dir, manifest)
    return path, archive


def _rel(run_dir: Path, raw_path: Any) -> str | None:
    if raw_path is None:
        return None
    text = str(raw_path or "").strip()
    if not text:
        return None
    path = Path(text)
    try:
        return str(path.resolve().relative_to(run_dir.resolve())).replace("\\", "/")
    except Exception:
        return text.replace("\\", "/")


def manifest_to_result(run_dir: Path, manifest: dict[str, Any]) -> dict[str, Any]:
    files = manifest.get("files") if isinstance(manifest, dict) else {}

    def abs_path(value: Any) -> str:
        text = str(value or "").strip()
        if not text:
            return ""
        path = Path(text)
        return str(path if path.is_absolute() else run_dir / path)

    docx = [abs_path(item) for item in list((files or {}).get("docx") or []) if item]
    image_report_pages = [abs_path(item) for item in list((files or {}).get("image_report_pages") or []) if item]
    return {
        "run_dir": str(run_dir),
        "total_posts": manifest.get("total_posts", 0),
        "selected_count": manifest.get("selected_count", 0),
        "manifest_path": str(run_dir / "manifest.json"),
        "image_dir": abs_path((files or {}).get("images_dir") or (files or {}).get("images")),
        "xlsx": abs_path((files or {}).get("xlsx") or (files or {}).get("excel")),
        "csv": abs_path((files or {}).get("csv")),
        "docx": docx,
        "docx_sum": abs_path((files or {}).get("docx_sum")),
        "md": abs_path((files or {}).get("markdown")),
        "summary": abs_path((files or {}).get("summary")),
        "weibo_body": abs_path((files or {}).get("weibo_body")),
        "image_report_preview": abs_path((files or {}).get("image_report_preview")),
        "image_report_pages": image_report_pages,
        "image_report_metadata": abs_path((files or {}).get("image_report_metadata")),
        "activity_review": abs_path((files or {}).get("activity_review")),
        "activity_posts_csv": abs_path((files or {}).get("activity_posts_csv")),
        "activity_fanwork_csv": abs_path((files or {}).get("activity_fanwork_csv")),
        "activity_nonfanwork_csv": abs_path((files or {}).get("activity_nonfanwork_csv")),
        "activity_commenter_csv": abs_path((files or {}).get("activity_commenter_csv")),
        "activity_comments_csv": abs_path((files or {}).get("activity_comments_csv")),
        "activity_data_json": abs_path((files or {}).get("activity_data_json")),
        "activity_html": abs_path((files or {}).get("activity_html")),
        "activity_audit": abs_path((files or {}).get("activity_audit")),
        "activity_scope_csv": abs_path((files or {}).get("activity_scope_csv")),
        "activity_coverage": manifest.get("activity_coverage") or {},
        "failed_image_count": int(manifest.get("failed_image_count") or 0),
        "warnings": list(manifest.get("warnings") or []),
        "manifest": manifest,
    }
