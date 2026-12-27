from __future__ import annotations

import re
import shutil
import threading
from time import monotonic
import uuid
from datetime import datetime
from contextlib import ExitStack
from pathlib import Path
from typing import Any

from core.cache import CacheStore, sanitize_for_cache
from core.crawl_types import CrawlConfig, CrawlError
from core.errors import CacheError, JobCancelled
from core.events import (
    EVENT_LIMIT,
    SNAPSHOT_LIMIT,
    STAGE_LABELS,
    STAGE_ORDER,
    JobEvent,
    clamp_percent,
    infer_log_level,
    optional_int,
    sanitize_event_payload,
    stage_label,
)
from core.history import add_history_item_from_manifest
from core.paths import make_run_dir, is_relative_to
from core.recovery import failure_diagnostic, recovery_suggestions_for_status
from crawler import (
    WeiboSuperTopicCrawler,
    download_post_images,
    parse_super_topic_id,
    select_weekly_posts,
)
from export.context import ExportContext
from export.activity_exporter import export_activity_package
from export.image_report import export_image_report
from export.manifest import build_manifest, finish_report, manifest_to_result
from export.scheduler import generate_reports, work_units
from core.formats import normalize_export_types
from core.quality import integrity
from core.resume import ResumePlan
from core.birthday_runs import BirthdayExport, new_package
from core.run_guard import reserve_runs
from export.summary_exporter import analyze_active_period, build_summary
from export.report_helpers import build_candidate_audit
from modules.comments.ranking import build_comment_leaderboards, top_boards
from modules.comments.selection import build_comment_review, validate_comment_selection, apply_comment_selection
from modules.activity_rules import ACTIVITY_REPORT_MODE
from modules.post_archive import PostArchiveStore
from modules.text_cleaning import clean_post_text, remove_weibo_private_chars
from modules.images.candidate_thumbnails import build_candidate_thumbnails
from modules.topic import build_report_title, format_report_title_with_issue
from modules.images.url_extract import dedup_image_urls

ACTIVE_STATUSES = {"running", "awaiting_selection", "exporting"}
RUN_DIR_RE = re.compile(r"^\d{8}_\d{6}$")
WEEKLY_CANDIDATE_COUNT = 25
WEEKLY_COLLECTION_COUNT = 15
MONTHLY_CANDIDATE_COUNT = 40
MONTHLY_COLLECTION_COUNT = 30
SHARED_COMMENT_CACHE_DIR = Path(__file__).resolve().parents[1] / "cache" / "weibo_comments"
SHARED_POST_ARCHIVE_DIR = Path(__file__).resolve().parents[1] / "cache" / "weibo_posts"
_console_lock = threading.Lock()
_job_lock = threading.RLock()
_current_job: CrawlJob | None = None


def console_log(message: str, timestamp: str | None = None) -> None:
    stamp = timestamp or datetime.now().strftime("%H:%M:%S")
    with _console_lock:
        print(f"[{stamp}] {message}", flush=True)


def compact_content(value: Any, max_chars: int = 420) -> str:
    content = remove_weibo_private_chars(str(value or ""))
    content = re.sub(r"\s+", " ", content).strip()
    if len(content) > max_chars:
        return content[:max_chars] + "..."
    return content


def visible_job_result(result: dict[str, Any] | None) -> dict[str, Any] | None:
    if not isinstance(result, dict):
        return None
    run_dir = str(result.get("run_dir") or "").strip()
    if run_dir and not Path(run_dir).exists():
        return None
    return dict(result)


def to_int(value: Any) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def report_selection_policy(report_mode: str) -> tuple[int, int]:
    if str(report_mode or "").strip().lower() == "monthly":
        return MONTHLY_CANDIDATE_COUNT, MONTHLY_COLLECTION_COUNT
    return WEEKLY_CANDIDATE_COUNT, WEEKLY_COLLECTION_COUNT


def to_float(value: Any) -> float:
    try:
        return float(value or 0)
    except (TypeError, ValueError):
        return 0.0


def split_multi_value(value: Any) -> list[str]:
    if isinstance(value, list):
        rows = [str(item).strip() for item in value]
    else:
        rows = [part.strip() for part in re.split(r"\s*\|\s*|\n+", str(value or ""))]
    return [item for item in rows if item]


def serialize_candidate(post: dict, index: int) -> dict[str, Any]:
    content = clean_post_text(post.get("content"), post.get("raw_content"))
    image_count = to_int(post.get("image_count"))
    if image_count <= 0:
        image_count = len(dedup_image_urls(split_multi_value(post.get("original_image_urls"))))
    thumbnail_urls = post.get("candidate_thumbnail_urls")
    if isinstance(thumbnail_urls, list):
        preview_paths = [str(path) for path in thumbnail_urls if str(path or "").strip()][:3]
    else:
        preview_paths = split_multi_value(post.get("candidate_thumbnail_paths"))[:3]
    if not preview_paths:
        preview_paths = [
            path
            for path in split_multi_value(post.get("image_local_paths"))
            if Path(path).exists() and Path(path).is_file()
        ][:3]
    return {
        "index": index,
        "rank": index + 1,
        "user_name": str(post.get("user_name", "未知作者") or "未知作者"),
        "publish_time": str(post.get("publish_time", "") or ""),
        "content": compact_content(content),
        "content_excerpt": compact_content(content, max_chars=160),
        "content_full": content,
        "full_text_status": post.get("full_text_status", ""),
        "score": round(to_float(post.get("score")), 2),
        "score_detail": dict(post.get("score_detail") or {}),
        "likes": to_int(post.get("likes")),
        "comments": to_int(post.get("comments")),
        "reposts": to_int(post.get("reposts")),
        "post_url": str(post.get("post_url", "") or ""),
        "image_count": image_count,
        "image_preview_paths": preview_paths,
    }


def count_expected_images(posts: list[dict]) -> int:
    total = 0
    for post in posts:
        total += len(dedup_image_urls(split_multi_value(post.get("original_image_urls"))))
        for comment in list(post.get("all_comments_data" if post.get("download_all_comment_images") else "top_comments_data") or []):
            total += len(dedup_image_urls(split_multi_value(comment.get("image_urls"))))
    return total


def count_downloaded_images(posts: list[dict]) -> int:
    total = 0
    for post in posts:
        paths = split_multi_value(post.get("image_local_paths_all"))
        if not paths:
            paths = split_multi_value(post.get("image_local_paths")) + split_multi_value(
                post.get("comment_image_local_paths")
            )
        total += sum(1 for path in paths if Path(path).exists())
    return total


def build_images_manifest(run_dir: Path, posts: list[dict]) -> dict[str, Any]:
    success: list[dict[str, Any]] = []
    failed: list[dict[str, Any]] = []

    def rel(path_text: str) -> str:
        path = Path(path_text)
        try:
            return str(path.resolve().relative_to(run_dir.resolve())).replace("\\", "/")
        except Exception:
            return str(path_text).replace("\\", "/")

    def add_rows(post: dict, urls: list[str], paths: list[str], image_type: str) -> None:
        post_id = str(post.get("post_id") or "")
        for index, path_text in enumerate(paths):
            path = Path(path_text)
            row = {
                "post_id": post_id,
                "type": image_type,
                "url": urls[index] if index < len(urls) else "",
                "local_path": rel(path_text),
            }
            if path.exists():
                success.append(row)
            else:
                failed.append(row)
        if len(urls) > len(paths):
            failed.extend(
                {"post_id": post_id, "type": image_type, "url": url, "local_path": ""}
                for url in urls[len(paths):]
            )

    for post in posts:
        recorded = post.get("image_download_results")
        if isinstance(recorded, list):
            for entry in recorded:
                row = dict(entry)
                path_text = row.get("local_path") or ""
                path = Path(path_text) if path_text else None
                if path and not path.is_absolute():
                    path = run_dir / path
                if row.get("ok") and path and path.is_file():
                    row["local_path"] = rel(str(path))
                    success.append(row)
                else:
                    row["ok"] = False
                    failed.append(row)
            continue
        add_rows(
            post,
            dedup_image_urls(split_multi_value(post.get("original_image_urls"))),
            split_multi_value(post.get("image_local_paths")),
            "post_image",
        )
        for comment in list(post.get("all_comments_data" if post.get("download_all_comment_images") else "top_comments_data") or []):
            add_rows(
                post,
                dedup_image_urls(split_multi_value(comment.get("image_urls"))),
                split_multi_value(comment.get("image_local_paths")),
                "comment_image",
            )
    return {
        "schema_version": 1,
        "success": success,
        "failed": failed,
        "success_count": len(success),
        "failed_count": len(failed),
    }


class CrawlJob:
    def __init__(self, cfg: CrawlConfig, output_dir: Path, resume: ResumePlan | None = None,
                 *, birthday_export: BirthdayExport | None = None) -> None:
        self.birthday_export = birthday_export
        self.resume = resume
        self.saved_selection = {}
        self.id = str(uuid.uuid4())
        self.cfg = cfg
        self.output_dir = output_dir
        self.status = "running"
        self.started_at = datetime.now()
        self.updated_at = self.started_at
        self._stage_started = monotonic()
        self._durations = {}
        self.stage = "idle"
        self.stage_label = STAGE_LABELS["idle"]
        self.last_work_stage = "init"
        self.progress: dict[str, Any] = {
            "current": 0,
            "total": 0,
            "percent": 0.0,
            "message": "",
        }
        self.subtasks: list[dict[str, Any]] = []
        self.logs: list[dict[str, str]] = []
        self.events: list[JobEvent] = []
        self._revision = 0
        self.integrity = {}
        self.candidates: list[dict[str, Any]] = []
        self.required_pick_count = 0
        self.comment_candidates: dict[str, list[dict]] = {}
        self.comment_selection: dict[str, list[str]] | None = None
        self.result: dict[str, Any] | None = None
        self.error: str | None = None
        self.run_dir: Path | None = None
        self.cancel_cleanup: dict[str, Any] | None = None
        self.artifact_cleanup: dict[str, Any] | None = None
        self.selected_indexes: list[int] | None = None
        self.cancel_requested = threading.Event()
        self.super_topic_name = ""
        self.report_title = self._period_title("")

        self._candidate_posts: list[dict] = []
        self._lock = threading.RLock()
        self._selection_event = threading.Event()
        self.thread = threading.Thread(target=self._run, name=f"crawl-{self.id[:8]}", daemon=True)

    def start(self) -> None:
        self.set_stage("init", message="任务初始化")
        self.thread.start()

    def log(self, message: str) -> None:
        self.add_log(message)

    def _switch_stage(self, stage):
        # Called under _lock. Accumulate repeated visits (activity search, retries).
        if self.stage != stage:
            now = monotonic()
            if self.stage in STAGE_ORDER[:-1]:
                self._durations[self.stage] = self._durations.get(self.stage, 0.0) + now - self._stage_started
            self._stage_started = now
            self.stage = stage

    def stage_seconds(self):
        with self._lock:
            elapsed = self._durations.copy()
            if self.stage in STAGE_ORDER[:-1]:
                elapsed[self.stage] = elapsed.get(self.stage, 0.0) + monotonic() - self._stage_started
            return {key: round(value, 3) for key, value in elapsed.items()}

    def set_stage(self, stage: str, label: str | None = None, message: str | None = None) -> None:
        clean_stage = stage if stage in STAGE_LABELS else "idle"
        with self._lock:
            self._switch_stage(clean_stage)
            if clean_stage in STAGE_ORDER:
                self.last_work_stage = clean_stage
            self.stage_label = label or stage_label(clean_stage)
            if message is not None:
                self.progress["message"] = str(message)
            self.updated_at = datetime.now()
            self._append_event_unlocked(
                JobEvent(
                    type="progress",
                    stage=self.stage,
                    message=message or self.stage_label,
                    level="info",
                    current=optional_int(self.progress.get("current")),
                    total=optional_int(self.progress.get("total")),
                    percent=clamp_percent(self.progress.get("percent")),
                )
            )

    def _stage_label(self, stage):
        if self.cfg.report_mode == "birthday" and stage == "score":
            return "核对生贺评论"
        return stage_label(stage)

    def update_progress(
        self,
        current: int | None = None,
        total: int | None = None,
        percent: float | None = None,
        message: str | None = None,
        stage: str | None = None,
    ) -> None:
        with self._lock:
            if stage:
                self._switch_stage(stage if stage in STAGE_LABELS else self.stage)
                self.stage_label = self._stage_label(self.stage)
                if self.stage in STAGE_ORDER:
                    self.last_work_stage = self.stage
            if current is not None:
                self.progress["current"] = max(0, int(current))
            if total is not None:
                self.progress["total"] = max(0, int(total))
            if percent is None:
                cur = int(self.progress.get("current") or 0)
                tot = int(self.progress.get("total") or 0)
                if tot > 0:
                    percent = (cur / tot) * 100
            if percent is not None:
                self.progress["percent"] = clamp_percent(percent)
            if message is not None:
                self.progress["message"] = str(message)
            self.updated_at = datetime.now()
            self._append_event_unlocked(
                JobEvent(
                    type="progress",
                    stage=self.stage,
                    message=str(message or self.progress.get("message") or self.stage_label),
                    level="info",
                    current=optional_int(self.progress.get("current")),
                    total=optional_int(self.progress.get("total")),
                    percent=clamp_percent(self.progress.get("percent")),
                )
            )

    def add_event(
        self,
        type: str,
        stage: str,
        message: str,
        level: str = "info",
        current: int | None = None,
        total: int | None = None,
        percent: float | None = None,
        payload: dict[str, Any] | None = None,
    ) -> None:
        clean_stage = stage if stage in STAGE_LABELS else self.stage
        with self._lock:
            self._append_event_unlocked(
                JobEvent(
                    type=str(type or "log"),
                    stage=clean_stage,
                    message=str(message),
                    level=str(level or "info"),
                    current=current,
                    total=total,
                    percent=clamp_percent(percent) if percent is not None else None,
                    payload=sanitize_event_payload(payload or {}),
                )
            )
            self.updated_at = datetime.now()

    def add_log(self, message: str, level: str = "info", stage: str | None = None) -> None:
        timestamp = datetime.now().strftime("%H:%M:%S")
        clean_stage = stage if stage in STAGE_LABELS else self.stage
        clean_level = level or infer_log_level(str(message))
        with self._lock:
            self.logs.append({"time": timestamp, "message": str(message)})
            if len(self.logs) > 1000:
                self.logs = self.logs[-1000:]
            self._append_event_unlocked(
                JobEvent(
                    type="log" if clean_level not in {"warning", "error"} else clean_level,
                    stage=clean_stage,
                    message=str(message),
                    level=clean_level,
                )
            )
            self.updated_at = datetime.now()
        console_log(str(message), timestamp=timestamp)

    def snapshot(self, since: str = "") -> dict[str, Any]:
        with self._lock:
            revision = f"{self.id}:{self._revision}"
            if since == revision:
                return {"unchanged": True}
            subtasks = self._build_subtasks_unlocked()
            return {
                "id": self.id,
                "revision": revision,
                "report_mode": self.cfg.report_mode,
                "status": self.status,
                "stage": self.stage,
                "stage_label": self.stage_label,
                "progress": dict(self.progress),
                "subtasks": subtasks,
                "started_at": self.started_at.strftime("%Y-%m-%d %H:%M:%S"),
                "created_at": self.started_at.strftime("%Y-%m-%d %H:%M:%S"),
                "updated_at": self.updated_at.strftime("%Y-%m-%d %H:%M:%S"),
                "logs": list(self.logs[-SNAPSHOT_LIMIT:]),
                "events": [event.to_dict() for event in self.events[-SNAPSHOT_LIMIT:]],
                "candidates": list(self.candidates),
                "required_pick_count": self.required_pick_count,
                "integrity": dict(self.integrity),
                "saved_selection": self.saved_selection if self.status == "awaiting_selection" else {},
                "comment_candidates": self.comment_candidates if self.status == "awaiting_selection" else {},
                "result": visible_job_result(self.result),
                "error": self.error,
                "cancel_cleanup": sanitize_for_cache(self.cancel_cleanup),
                "artifact_cleanup": sanitize_for_cache(self.artifact_cleanup),
                "cancel_requested": self.cancel_requested.is_set(),
                "recovery_suggestions": recovery_suggestions_for_status(
                    {"status": self.status, "error": self.error, "progress": self.progress}
                ),
            }

    def submit_selection(self, indexes: list[Any], comment_selection=None) -> None:
        with self._lock:
            if self.status != "awaiting_selection":
                raise ValueError("当前任务不在人工筛选阶段。")
            if self.cancel_requested.is_set():
                raise ValueError("任务正在取消，不能提交人工筛选。")

            cleaned: list[int] = []
            for item in indexes:
                try:
                    idx = int(item)
                except (TypeError, ValueError):
                    continue
                if 0 <= idx < len(self._candidate_posts) and idx not in cleaned:
                    cleaned.append(idx)

            target = self.required_pick_count
            if len(self._candidate_posts) >= target and len(cleaned) != target:
                raise ValueError(f"请恰好勾选 {target} 条帖子。")
            if not cleaned:
                raise ValueError("请至少勾选 1 条帖子。")

            if self.comment_candidates:
                self.comment_selection = validate_comment_selection(self.comment_candidates, comment_selection)
            self.selected_indexes = cleaned[:target]
            self.status = "exporting"
            self._switch_stage("images")
            self.last_work_stage = "images"
            self.stage_label = stage_label("images")
            self.progress.update(
                {
                    "current": 0,
                    "total": len(cleaned[:target]),
                    "percent": 0.0,
                    "message": f"已收到人工选择 {len(cleaned[:target])} 条，准备下载图片",
                }
            )
            self._append_event_unlocked(
                JobEvent(
                    type="selection",
                    stage="selection",
                    message=f"已收到人工选择 {len(cleaned[:target])} 条",
                    level="success",
                    current=len(cleaned[:target]),
                    total=target,
                    percent=100.0,
                    payload={"selected_count": len(cleaned[:target])},
                )
            )
            self.updated_at = datetime.now()
        self._selection_event.set()

    def cancel_selection(self) -> None:
        self.request_cancel("已取消人工筛选。")

    def request_cancel(self, message: str = "正在取消，请等待当前请求结束。") -> bool:
        with self._lock:
            if self.status in {"completed", "failed", "cancelled"}:
                self._append_event_unlocked(
                    JobEvent(
                        type="warning",
                        stage=self.stage,
                        message="任务已结束，无需取消。",
                        level="warning",
                    )
                )
                return False
            self.cancel_requested.set()
            self.progress["message"] = message
            self._append_event_unlocked(
                JobEvent(type="warning", stage=self.stage, message=message, level="warning")
            )
            self.updated_at = datetime.now()
        self._selection_event.set()
        return True

    def check_cancelled(self) -> None:
        if self.cancel_requested.is_set():
            raise JobCancelled("任务已取消。")

    def _set_failed(self, message: str) -> None:
        with self._lock:
            self.status = "failed"
            self._switch_stage("failed")
            self.stage_label = stage_label("failed")
            self.error = message
            self.progress["message"] = message
            self.updated_at = datetime.now()
            self._append_event_unlocked(
                JobEvent(type="error", stage="failed", message=message, level="error")
            )

    def _set_completed(self, result: dict[str, Any]) -> None:
        with self._lock:
            self.status = "completed"
            self._switch_stage("completed")
            self.stage_label = stage_label("completed")
            self.result = {**result, "stage_seconds": self.stage_seconds()}
            self.progress.update(
                {
                    "current": 1,
                    "total": 1,
                    "percent": 100.0,
                    "message": "任务完成，导出文件已生成",
                }
            )
            self.updated_at = datetime.now()
            self._append_event_unlocked(
                JobEvent(
                    type="result",
                    stage="completed",
                    message="任务完成",
                    level="success",
                    current=1,
                    total=1,
                    percent=100.0,
                    payload={"run_dir": str(result.get("run_dir") or "")},
                )
            )

    def _set_cancelled(self, message: str = "任务已取消。") -> None:
        with self._lock:
            self.status = "cancelled"
            self._switch_stage("cancelled")
            self.stage_label = stage_label("cancelled")
            self.progress["message"] = message
            self.updated_at = datetime.now()
            self._append_event_unlocked(
                JobEvent(type="warning", stage="cancelled", message=message, level="warning")
            )

    def _crawler_log(self, message: str) -> None:
        self.check_cancelled()
        self.add_log(str(message), level=infer_log_level(str(message)))
        self.check_cancelled()

    def _stage_progress(self, stage, current, total, message, percent=None):
        self.check_cancelled()
        self.update_progress(current, total, 0 if not total and percent is None else percent, message, stage)

    def _append_event_unlocked(self, event: JobEvent) -> None:
        self._revision += 1
        self.events.append(event)
        if len(self.events) > EVENT_LIMIT:
            self.events = self.events[-EVENT_LIMIT:]

    def _build_subtasks_unlocked(self) -> list[dict[str, Any]]:
        current_stage = self.stage
        if current_stage in {"failed", "cancelled"}:
            active_index = STAGE_ORDER.index(self.last_work_stage) if self.last_work_stage in STAGE_ORDER else 0
        elif current_stage in STAGE_ORDER:
            active_index = STAGE_ORDER.index(current_stage)
        else:
            active_index = -1
        rows: list[dict[str, Any]] = []
        for index, stage in enumerate(STAGE_ORDER):
            if self.birthday_export and stage not in {"init", "export", "completed"}:
                continue
            if self.cfg.report_mode in {ACTIVITY_REPORT_MODE, "birthday"} and stage in {"selection", "thumbnails"}:
                continue
            if self.status == "completed":
                state = "done"
                percent = 100.0
            elif self.status == "failed" and index == min(active_index, len(STAGE_ORDER) - 1):
                state = "failed"
                percent = clamp_percent(self.progress.get("percent"))
            elif self.status == "cancelled" and index == min(active_index, len(STAGE_ORDER) - 1):
                state = "cancelled"
                percent = clamp_percent(self.progress.get("percent"))
            elif index < active_index:
                state = "done"
                percent = 100.0
            elif index == active_index:
                state = "active"
                percent = clamp_percent(self.progress.get("percent"))
            else:
                state = "pending"
                percent = 0.0
            rows.append(
                {
                    "id": stage,
                    "label": self._stage_label(stage),
                    "status": state,
                    "percent": percent,
                }
            )
        self.subtasks = rows
        return list(rows)

    def _run(self) -> None:
        cache_store = None
        reservations = ExitStack()
        try:
            self.set_stage("init", message="任务初始化")
            self.add_log("开始任务...", stage="init")
            self.add_log("计算方式：Python", stage="init")
            if self.cfg.report_mode == "birthday":
                self._run_birthday()
                return
            self.output_dir.mkdir(parents=True, exist_ok=True)
            if self.resume:
                reservations.enter_context(reserve_runs(self.resume.source))
            run_dir = make_run_dir(self.output_dir)
            self.run_dir = run_dir
            reservations.enter_context(reserve_runs(run_dir))
            image_dir = run_dir / "images"
            cache_store = CacheStore(run_dir, shared_comments_dir=None if self.cfg.report_mode == ACTIVITY_REPORT_MODE else SHARED_COMMENT_CACHE_DIR)
            cache_store.init()
            post_archive = PostArchiveStore(
                SHARED_POST_ARCHIVE_DIR,
                legacy_output_roots=[self.output_dir, Path(__file__).resolve().parents[1] / "output"],
            )
            self._write_cache_stage(cache_store, "run_config", self._run_config_payload(run_dir), critical=True)
            if self.cfg.window_start and self.cfg.window_end:
                self.add_log(
                    (
                        "暑期活动统计区间："
                        if self.cfg.report_mode == ACTIVITY_REPORT_MODE
                        else "月刊统计区间："
                        if self.cfg.report_mode == "monthly"
                        else "自定义日期区间："
                    )
                    + f"{self.cfg.window_start.strftime('%Y-%m-%d %H:%M')} -> "
                    f"{self.cfg.window_end.strftime('%Y-%m-%d %H:%M')}",
                    stage="init",
                )

            self.check_cancelled()
            if self.cfg.report_mode == ACTIVITY_REPORT_MODE:
                self._run_activity(run_dir, cache_store, post_archive)
                return
            posts_all, crawl_warnings = self._collect_period(run_dir, cache_store, post_archive)
            active_period = analyze_active_period(posts_all)
            if int(active_period.get("valid_posts", 0) or 0) > 0:
                h = int(active_period.get("top_hour", 0) or 0)
                c = int(active_period.get("top_hour_count", 0) or 0)
                s = int(active_period.get("top_two_hour_start", 0) or 0)
                c2 = int(active_period.get("top_two_hour_count", 0) or 0)
                rec = int(active_period.get("recommended_anchor_hour", s) or s)
                self.add_log(f"活跃单小时高峰：{h:02d}:00-{h:02d}:59（{c}帖）", stage="score")
                self.add_log(f"活跃两小时高峰：{s:02d}:00-{(s + 2) % 24:02d}:00（{c2}帖）", stage="score")
                if self.cfg.report_mode == "weekly":
                    self.add_log(f"建议固定周统计时间：每周 {rec:02d}:00", level="warning", stage="score")

            selected_posts, boards, audit, candidate_count = self._review_period(cache_store, posts_all)
            images_manifest = self._collect_media(cache_store, run_dir, image_dir, selected_posts)
            self._publish_period(cache_store, posts_all, selected_posts, boards, audit, candidate_count,
                                 images_manifest, active_period, crawl_warnings)
        except JobCancelled as err:
            self.add_log(str(err), level="warning", stage="cancelled")
            self._cleanup_incomplete_artifacts(self.run_dir, cache_store, reason="cancelled")
            self._set_cancelled(str(err))
        except Exception as err:
            if cache_store is not None:
                self._write_cache_stage(cache_store, "run_failure", failure_diagnostic(err, self.last_work_stage) | {"stage_seconds": self.stage_seconds()})
            message = str(err) if isinstance(err, CrawlError) else f"{type(err).__name__}: {err}"
            self.add_log(f"任务失败：{message}", level="error", stage="failed")
            self._cleanup_incomplete_artifacts(self.run_dir, cache_store, reason="failed")
            self._set_failed(message if isinstance(err, CrawlError) else f"任务执行失败：{message}")
        finally:
            reservations.close()

    def _finish_crawl(self, crawler, cache_store):
        crawler.session.close()
        timings = getattr(crawler, "page_timings", None)
        if isinstance(timings, list) and timings:
            self._write_cache_stage(cache_store, "page_timings", timings)

    def _period_title(self, title):
        title = title or build_report_title(self.super_topic_name, self.cfg.super_topic, self.cfg.report_mode)
        if self.cfg.report_mode == "weekly" and self.cfg.issue:
            return format_report_title_with_issue(title, self.cfg.issue)
        return title

    def _collect_period(self, run_dir, cache_store, post_archive):
        self.set_stage("crawl", message="读取历史检查点" if self.resume else "开始翻页抓取超话帖子")
        self.update_progress(current=0, total=self.cfg.max_pages, percent=0,
                             message="正在恢复历史数据" if self.resume else "准备抓取第一页", stage="crawl")

        def cache_crawl_stage(stage: str, posts: list[dict]) -> None:
            if stage == "posts_raw":
                # Preserve the discovered title even if hydration or scoring is interrupted.
                self.super_topic_name = crawler.topic_name
                self.report_title = self._period_title(crawler.report_title)
                self._write_cache_stage(cache_store, "run_config", self._run_config_payload(run_dir))
            # The final list is persisted once below, after crawl() returns.
            if stage != "posts_scored":
                self._write_cache_stage(cache_store, stage, posts)

        crawler = WeiboSuperTopicCrawler(
            cookie=self.cfg.cookie,
            progress_callback=self._crawler_log,
            stage_callback=cache_crawl_stage,
            comment_cache_reader=cache_store.read_comment_cache,
            comment_cache_writer=cache_store.write_comment_cache,
            post_archive_reader=post_archive.load_posts,
            post_archive_writer=post_archive.merge_posts,
        )
        crawler.cancel_checker = self.check_cancelled
        crawler.stage_progress = self._stage_progress
        try:
            if self.resume:
                self.add_log(f"从 {self.resume.source.name} 的 {self.resume.stage} 继续，另存为新任务。")
                posts_all = self.resume.restore(crawler, self.cfg, cache_store)
            else:
                posts_all = crawler.crawl(self.cfg)
        finally:
            self._finish_crawl(crawler, cache_store)
        crawl_warnings = list(crawler.warnings)
        self.super_topic_name = crawler.topic_name
        self.report_title = self._period_title(crawler.report_title)
        self._write_cache_stage(cache_store, "run_config", self._run_config_payload(run_dir), critical=True)
        self.check_cancelled()
        self._write_cache_stage(cache_store, "posts_scored", posts_all)
        self.update_progress(
            current=len(posts_all),
            total=max(1, len(posts_all)),
            percent=100,
            message=f"抓取、正文补全与评分完成，共获取 {len(posts_all)} 条原始帖子",
            stage="score",
        )
        return posts_all, crawl_warnings

    def _review_period(self, cache_store, posts_all):
        candidate_limit, collection_count = report_selection_policy(self.cfg.report_mode)
        candidates = select_weekly_posts(posts_all, limit=candidate_limit)
        if not candidates:
            report_name = "月刊" if self.cfg.report_mode == "monthly" else "周报"
            raise CrawlError(f"当前窗口内没有可用于{report_name}的候选帖子。")
        self.check_cancelled()
        self.set_stage("thumbnails", message="准备候选缩略图")
        try:
            build_candidate_thumbnails(
                candidates, cache_store,
                reuse_from=CacheStore(self.resume.source).cache_dir if self.resume else None,
                cancel_checker=self.check_cancelled,
                progress_callback=self._candidate_thumbnail_log,
            )
        except JobCancelled:
            raise
        except OSError as err:
            self.add_log(f"缩略图缓存不可用，仍可按正文筛选。{type(err).__name__}", level="warning")
        self.check_cancelled()
        self._write_cache_stage(cache_store, "candidates", candidates)
        audit = build_candidate_audit(posts_all, candidate_limit)
        self._write_cache_stage(cache_store, "candidate_audit", audit)
        self.add_log("逐帖候选原因已写入 cache/candidate_audit.json，可区分规则排除与排名未达候选线。", stage="selection")
        target = min(collection_count, len(candidates))
        boards = build_comment_leaderboards(posts_all, top_n=None)
        comment_candidates = build_comment_review(posts_all, boards=boards)
        self._write_cache_stage(cache_store, "comment_candidates", comment_candidates)
        if self.resume:
            self.saved_selection = self.resume.selections(candidates, comment_candidates)
        with self._lock:
            self.integrity = integrity(posts_all)
            self.comment_candidates = comment_candidates
            self._candidate_posts = list(candidates)
            self.candidates = [serialize_candidate(post, i) for i, post in enumerate(candidates)]
            self.required_pick_count = target
            self.status = "awaiting_selection"
            self._switch_stage("selection")
            self.last_work_stage = "selection"
            self.stage_label = stage_label("selection")
            self.progress.update(
                {
                    "current": target,
                    "total": len(candidates),
                    "percent": 100.0,
                    "message": f"已生成候选 {len(candidates)} 条，等待人工筛选",
                }
            )
            self._append_event_unlocked(
                JobEvent(
                    type="selection",
                    stage="selection",
                    message=f"已生成候选 {len(candidates)} 条，等待人工筛选",
                    level="success",
                    current=target,
                    total=len(candidates),
                    percent=100.0,
                    payload={"candidate_count": len(candidates), "required_pick_count": target},
                )
            )
            self.updated_at = datetime.now()
        self.add_log(f"等待人工筛选：候选 {len(candidates)} 条，需勾选 {target} 条。", stage="selection")

        while not self._selection_event.wait(0.5):
            self.check_cancelled()
        self.check_cancelled()
        with self._lock:
            if self.status == "cancelled":
                raise JobCancelled("任务已取消。")
            selected_indexes = list(self.selected_indexes or [])

        default_indexes = list(range(min(target, len(candidates))))
        selection_audit = {
            "schema_version": 1,
            "submitted_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "required_pick_count": target,
            "candidate_count": len(candidates),
            "default_indexes": default_indexes,
            "selected_indexes": selected_indexes,
            "removed_default_indexes": [index for index in default_indexes if index not in selected_indexes],
            "added_indexes": [index for index in selected_indexes if index not in default_indexes],
            "selected_posts": [
                {
                    "index": index,
                    "post_id": str(candidates[index].get("post_id") or ""),
                    "user_name": str(candidates[index].get("user_name") or ""),
                    "score": float(candidates[index].get("score", 0.0) or 0.0),
                }
                for index in selected_indexes
                if 0 <= index < len(candidates)
            ],
        }
        self._write_cache_stage(cache_store, "selection_audit", selection_audit, critical=True)
        if self.comment_selection is not None:
            self._write_cache_stage(cache_store, "comment_selection", {
                "schema_version": 1, "selected": self.comment_selection,
                "submitted_at": selection_audit["submitted_at"],
            }, critical=True)
        if selection_audit["removed_default_indexes"] or selection_audit["added_indexes"]:
            self.add_log(
                "人工选择与默认前排不同："
                f"取消 {selection_audit['removed_default_indexes']}，"
                f"补选 {selection_audit['added_indexes']}。",
                stage="selection",
            )

        selected_posts = [candidates[i] for i in selected_indexes if 0 <= i < len(candidates)]
        if not selected_posts:
            raise CrawlError("没有可导出的入选帖子。")
        self._write_cache_stage(cache_store, "selected_posts", selected_posts, critical=True)
        self.add_log(
            f"人工筛选完成：最终导出 {len(selected_posts)} 条。",
            level="success",
            stage="selection",
        )
        self.check_cancelled()
        return selected_posts, boards, audit, len(candidates)

    def _collect_media(self, cache_store, run_dir, image_dir, selected_posts):
        image_total = max(1, len(selected_posts))
        self.set_stage("images", message="开始下载帖子图片和热评图片")
        self.update_progress(current=0, total=image_total, percent=0, message="正在下载帖子/评论图片...", stage="images")
        self.add_log("正在下载帖子/评论图片...", stage="images")
        download_post_images(
            posts=selected_posts,
            image_dir=image_dir,
            cookie=self.cfg.cookie,
            progress_callback=self._crawler_log,
            cancel_checker=self.check_cancelled, stage_progress=self._stage_progress,
            reuse=self.resume.image_sources(selected_posts) if self.resume else None,
            allow_download=not self.resume or not self.resume.targets or "images" in self.resume.targets,
        )
        self.check_cancelled()
        images_manifest = build_images_manifest(run_dir, selected_posts)
        self._write_cache_stage(cache_store, "images_manifest", images_manifest)
        self._write_cache_stage(cache_store, "selected_posts", selected_posts, critical=True)
        self.update_progress(
            current=image_total,
            total=image_total,
            percent=100,
            message="图片下载阶段完成",
            stage="images",
        )

        self.check_cancelled()
        return images_manifest

    def _publish_period(self, cache_store, posts_all, selected_posts, boards, audit, candidate_count,
                        images_manifest, active_period, crawl_warnings):
        run_dir = cache_store.run_dir
        failed_image_count = images_manifest["failed_count"]
        self.set_stage("export", message="开始生成导出文件")
        formats = normalize_export_types(self.cfg.report_exports)
        export_total = work_units(formats)
        self.update_progress(current=0, total=export_total, percent=0, message="正在准备导出文件", stage="export")
        summary = build_summary(selected_posts)
        all_posts_summary = build_summary(posts_all)
        leaderboards = top_boards(boards)
        leaderboards = apply_comment_selection(leaderboards, self.comment_selection)
        community_stats = {
            "schema_version": 1,
            "summary": summary,
            "all_posts_summary": all_posts_summary,
            "leaderboards": leaderboards,
            "active_period": active_period,
            "warnings": list(crawl_warnings),
            "activity": {
                "enabled": False,
                "all_entries_exported": False,
                "post_count": 0,
            },
        }
        self._write_cache_stage(cache_store, "community_stats", community_stats)

        ctx = ExportContext(
            run_dir=run_dir, selected_posts=selected_posts, all_posts=posts_all,
            config=self._run_config_payload(run_dir) | {
                "candidate_count": candidate_count, "leaderboards": leaderboards,
                "eligible_count": sum(row["eligible"] for row in audit),
            },
            stats=summary, images_manifest=images_manifest, warnings=list(crawl_warnings),
        )
        if failed_image_count:
            ctx.warnings.append(f"约 {failed_image_count} 张图片未成功保存，可在导出目录中检查 images 文件夹。")
        files = generate_reports(ctx, formats, active_period=active_period, all_summary=all_posts_summary,
                                 check=self.check_cancelled, progress=self._mark_export_result,
                                 render=export_image_report)
        self.add_log(f"抓取完成，共 {len(posts_all)} 条帖子，入选 {len(selected_posts)} 条。", level="success")
        for warning in ctx.warnings:
            self.add_log(warning, level="warning")
        manifest = build_manifest(ctx, files, failed_images=failed_image_count)
        _, archive = self._finish_report(run_dir, manifest, export_total)
        try:
            add_history_item_from_manifest(run_dir, manifest)
        except Exception as err:
            self.add_log(f"历史记录写入失败：{type(err).__name__}: {err}", level="warning", stage="export")
        result = manifest_to_result(run_dir, manifest)
        result["zip_path"] = str(archive or "")
        self._set_completed(result)

    def _run_birthday(self) -> None:
        from modules.birthday import collect

        self.check_cancelled()
        if self.birthday_export:
            with reserve_runs(self.output_dir):
                self.set_stage("export", message="正在按入选清单导出生贺特辑")
                with self._lock:
                    self.status = "exporting"
                result = self.birthday_export.publish(self.output_dir)
        else:
            folder = new_package(self.output_dir, self.cfg.window_start.year)
            with reserve_runs(folder):
                self.set_stage("crawl", message="开始采集生贺候选")
                crawler = WeiboSuperTopicCrawler(cookie=self.cfg.cookie, progress_callback=self._crawler_log)
                crawler.cancel_checker = self.check_cancelled
                crawler.stage_progress = self._stage_progress
                try:
                    bundle = collect(crawler, self.cfg, folder, refresh=self.cfg.birthday_refresh,
                                     candidate_mode="strict" if self.cfg.birthday_strict else "wide")
                finally:
                    self._finish_crawl(crawler, CacheStore(folder))
                self.check_cancelled()
                result = dict(
                    report_mode="birthday", run_dir=str(folder), birthday_package=str(folder),
                    birthday_review=str(folder / "birthday_review.html"), candidate_count=len(bundle["posts"]),
                    total_posts=bundle["community_count"], zip_path=bundle["zip_path"],
                    warnings=list(bundle["zip_warnings"]), failed_image_count=len(bundle["image_failures"]),
                )
                self.add_log(f"已生成 {len(bundle['posts'])} 条候选，请打开生贺审核页确认入选。")
        for warning in result["warnings"]:
            self.add_log(warning, level="warning")
        self._set_completed(result)

    def _run_activity(self, run_dir: Path, cache_store: CacheStore, archive: PostArchiveStore) -> None:
        self.set_stage("crawl", message="暑期活动：发现参赛帖与全超话评论底稿")
        crawler = WeiboSuperTopicCrawler(
            cookie=self.cfg.cookie, progress_callback=self._crawler_log,
            stage_callback=lambda stage, data: self._write_cache_stage(cache_store, stage, data),
            comment_cache_reader=cache_store.read_comment_cache,
            comment_cache_writer=cache_store.write_comment_cache,
            post_archive_reader=archive.load_posts, post_archive_writer=archive.merge_posts,
        )
        crawler.cancel_checker = self.check_cancelled
        crawler.stage_progress = self._stage_progress
        try:
            entries = crawler.crawl(self.cfg)
        finally:
            self._finish_crawl(crawler, cache_store)
        self.super_topic_name, self.report_title = crawler.topic_name, crawler.report_title
        self._write_cache_stage(cache_store, "run_config", self._run_config_payload(run_dir), critical=True)
        self._write_cache_stage(cache_store, "selected_posts", entries, critical=True)
        self._write_cache_stage(cache_store, "candidates", entries)
        self.check_cancelled()
        self.set_stage("images", message="归档全部参赛作品及评论图片")
        for post in entries:
            post["download_all_comment_images"] = True
        image_dir = run_dir / "images"
        image_dir.mkdir(parents=True, exist_ok=True)
        download_post_images(entries, image_dir, self.cfg.cookie,
                             progress_callback=self._crawler_log, cancel_checker=self.check_cancelled, stage_progress=self._stage_progress)
        images = build_images_manifest(run_dir, entries)
        self._write_cache_stage(cache_store, "images_manifest", images)
        self._write_cache_stage(cache_store, "posts_scored", entries)
        self._write_cache_stage(cache_store, "selected_posts", entries)
        comments = list(getattr(crawler, "activity_comment_posts", []))
        # Persist the image paths added after the final collection checkpoint.
        self._write_cache_stage(cache_store, "activity_comment_posts", comments)
        audit = {"coverage": getattr(crawler, "activity_coverage", {}), "sources": getattr(crawler, "activity_audit", [])}
        boards = getattr(crawler, "activity_leaderboards", {})
        warnings = list(crawler.warnings)
        if images.get("failed_count"):
            warnings.append(f"{images['failed_count']} 张参赛作品/评论图片未下载成功，原链接已保留。")
        self._write_cache_stage(cache_store, "community_stats", {"leaderboards": boards, "warnings": warnings, "activity": audit})
        self.check_cancelled()
        self.set_stage("export", message="生成独立活动复核包和分区榜单")
        files = export_activity_package(entries, run_dir, leaderboards=boards, warnings=warnings,
            comment_posts=comments, audit=audit, review_candidates=getattr(crawler, "activity_review_candidates", []))
        files["images"] = image_dir
        ctx = ExportContext(run_dir=run_dir, selected_posts=entries, all_posts=entries,
            config=self._run_config_payload(run_dir), stats={"total_posts": len(entries), **audit["coverage"]},
            images_manifest=images, warnings=warnings, failed_images=images.get("failed", []))
        manifest = build_manifest(ctx, files, warnings=[], failed_images=images.get("failed_count", 0))
        manifest["activity_coverage"] = audit["coverage"]
        self._mark_export_result("暑期活动复核包", files["activity_html"], 1, 3)
        manifest_path, zip_path = self._finish_report(run_dir, manifest, 3)
        warnings = list(manifest["warnings"])
        try:
            add_history_item_from_manifest(run_dir, manifest)
        except Exception as err:
            warnings.append(f"复核包已保存，但历史列表更新失败：{type(err).__name__}")
        self._set_completed({"report_mode": "activity", "total_posts": len(entries), "run_dir": str(run_dir),
            **{key: str(value) for key, value in files.items()}, "image_dir": str(image_dir),
            "zip_path": str(zip_path or ""),
            "manifest_path": str(manifest_path), "manifest": manifest, "warnings": warnings,
            "failed_image_count": images.get("failed_count", 0), "activity_coverage": audit["coverage"]})

    def _finish_report(self, run_dir: Path, manifest: dict, total: int) -> tuple[Path, Path | None]:
        self.check_cancelled()
        self.update_progress(current=total - 1, total=total, message="正在保存清单并生成 ZIP 压缩包", stage="export")
        manifest["stage_seconds"] = self.stage_seconds()
        path, archive = finish_report(run_dir, manifest)
        self.add_event("result", "export", f"已生成 manifest.json: {path}", level="success",
                       current=total - 1, total=total, payload={"label": "manifest.json", "path": str(path)})
        if archive:
            self._mark_export_result("ZIP 压缩包", archive, total, total)
        else:
            self.add_log(manifest["warnings"][-1], level="warning", stage="export")
        return path, archive

    def _run_config_payload(self, run_dir: Path) -> dict[str, Any]:
        return sanitize_for_cache(
            {
                "schema_version": 1,
                "run_id": run_dir.name,
                "created_at": self.started_at.strftime("%Y-%m-%d %H:%M:%S"),
                "super_topic": self.cfg.super_topic,
                "super_topic_name": self.super_topic_name,
                "report_title": self.report_title,
                "issue": self.cfg.issue if self.cfg.report_mode == "weekly" else "",
                "report_mode": self.cfg.report_mode,
                "report_month": self.cfg.report_month,
                "super_topic_id": parse_super_topic_id(self.cfg.super_topic) or "",
                "max_pages": self.cfg.max_pages,
                "pause_seconds": self.cfg.pause_seconds,
                "days_window": self.cfg.days_window,
                "topic_comment_factor": self.cfg.topic_comment_factor,
                "report_exports": sorted(normalize_export_types(self.cfg.report_exports)),
                "score_weights_verified": not self.resume or self.resume.score_weights_verified,
                "likes_weight": self.cfg.likes_weight,
                "comment_weight": self.cfg.comment_weight,
                "author_reply_weight": self.cfg.author_reply_weight,
                "repost_weight": self.cfg.repost_weight,
                "comment_page_limit": self.cfg.comment_page_limit,
                "text_workers": self.cfg.text_workers,
                "comment_workers": self.cfg.comment_workers,
                "window_start": self.cfg.window_start.strftime("%Y-%m-%d %H:%M:%S") if self.cfg.window_start else "",
                "window_end": self.cfg.window_end.strftime("%Y-%m-%d %H:%M:%S") if self.cfg.window_end else "",
                "carryover_hours": self.cfg.carryover_hours,
                "activity_tags": list(self.cfg.activity_tags or ()),
                "activity_force_refresh": self.cfg.activity_force_refresh,
                "activity_extra_urls": list(self.cfg.activity_extra_urls),
                "recovery_source": self.resume.info() if self.resume else None,
                "activity_pipeline_version": 2 if self.cfg.report_mode == ACTIVITY_REPORT_MODE else None,
            }
        )

    def _write_cache_stage(
        self,
        cache_store: CacheStore,
        stage: str,
        data: Any,
        critical: bool = False,
    ) -> None:
        try:
            path = cache_store.write_stage(stage, data)
        except Exception as err:
            message = f"缓存写入失败：{stage}，{type(err).__name__}: {err}"
            self.add_log(message, level="error" if critical else "warning", stage=self.stage)
            self.add_event("warning", self.stage, message, level="warning", payload={"cache_stage": stage})
            if critical:
                raise CrawlError(message) from err
            return
        self.add_event(
            "result",
            self.stage,
            f"已写入缓存：cache/{path.name}",
            level="success",
            payload={"cache_stage": stage, "path": str(path)},
        )

    def _mark_export_result(self, label: str, path: Path, current: int, total: int) -> None:
        message = f"已生成 {label}: {path}"
        self.add_log(message, level="success", stage="export")
        self.update_progress(current=current, total=total, message=message, stage="export")
        self.add_event(
            "result",
            "export",
            message,
            level="success",
            current=current,
            total=total,
            payload={"label": label, "path": str(path)},
        )


    def _candidate_thumbnail_log(self, event: dict[str, Any]) -> None:
        message = str(event.get("message") or "").strip()
        if not message:
            return
        level = str(event.get("level") or "info")
        current = optional_int(event.get("current"))
        total = optional_int(event.get("total"))
        if current is not None and total:
            self.update_progress(
                current=current,
                total=total,
                percent=(current / max(1, total)) * 100,
                message=message,
                stage="thumbnails",
            )
        elif str(event.get("type") or "") in {"start", "skip"}:
            self.update_progress(message=message, stage="thumbnails")
        self.add_log(message, level=level, stage="thumbnails")

    def _cleanup_incomplete_artifacts(
        self,
        run_dir: Path | None,
        cache_store: CacheStore | None,
        *,
        reason: str,
    ) -> None:
        folder = run_dir or self.run_dir
        try:
            cleanup = cleanup_incomplete_artifacts(
                run_dir=folder,
                output_dir=self.output_dir,
                cache_store=cache_store,
            )
        except (CacheError, OSError, RuntimeError, ValueError) as err:
            # Cleanup must never mask the terminal state of the original task.
            cleanup = {
                "run_dir": str(folder) if folder else "",
                "deleted_dirs": [],
                "skipped": [],
                "errors": [f"无法核对任务目录（{type(err).__name__}）"],
            }
        self.artifact_cleanup = cleanup
        if reason == "cancelled":
            self.cancel_cleanup = cleanup
        deleted = list(cleanup.get("deleted_dirs") or [])
        skipped = list(cleanup.get("skipped") or [])
        errors = list(cleanup.get("errors") or [])
        stage = "cancelled" if reason == "cancelled" else "failed"
        action = "取消清理" if reason == "cancelled" else "失败清理"
        if deleted:
            self.add_log(f"已自动清理未完成任务目录与缓存：{', '.join(deleted)}", level="success", stage=stage)
        if skipped:
            self.add_log(f"{action}跳过：{'; '.join(skipped)}", level="warning", stage=stage)
        if errors:
            self.add_log(f"{action}失败：{'; '.join(errors)}", level="warning", stage=stage)


def cleanup_incomplete_artifacts(
    run_dir: Path | None,
    output_dir: Path,
    cache_store: CacheStore | None = None,
) -> dict[str, Any]:
    result: dict[str, Any] = {
        "run_dir": str(run_dir) if run_dir else "",
        "deleted_dirs": [],
        "skipped": [],
        "errors": [],
    }
    if run_dir is None:
        result["skipped"].append("尚未创建运行目录")
        return result

    resolved_run_dir = run_dir.resolve()
    resolved_output_dir = output_dir.resolve()
    result["run_dir"] = str(resolved_run_dir)
    if run_dir.absolute() != resolved_run_dir or not _is_cancel_run_dir_deletable(resolved_run_dir, resolved_output_dir):
        result["skipped"].append(f"运行目录不符合自动清理规则：{resolved_run_dir}")
        return result

    store = cache_store or CacheStore(resolved_run_dir)
    if store.run_dir != resolved_run_dir:
        result["skipped"].append("缓存归属与运行目录不一致")
        return result
    # Retain evidence and resumable observations. An early cancellation
    # with only a configuration file still uses the original cleanup path.
    cache = store.cache_dir
    try:
        if cache.is_dir() and any(
            p.name not in {"run_config.json", "page_timings.json"}
            for p in cache.glob("*.json") if not p.name.startswith(".")
        ):
            result["skipped"].append("已保留检查点或诊断记录，可在历史任务中查看")
            return result
        if cache.exists() and not is_relative_to(cache, resolved_run_dir):
            if not store.owns_project_cache():
                result["skipped"].append("未确认项目缓存归属")
                return result
            _delete_dir(cache, result)
            if result["errors"]:
                return result
    except OSError as err:
        result["errors"].append(f"核对缓存目录失败：{type(err).__name__}")
        return result
    _delete_dir(resolved_run_dir, result)
    return result


def cleanup_cancelled_artifacts(
    run_dir: Path | None,
    output_dir: Path,
    cache_store: CacheStore | None = None,
) -> dict[str, Any]:
    return cleanup_incomplete_artifacts(run_dir, output_dir, cache_store)


def _is_cancel_run_dir_deletable(run_dir: Path, output_dir: Path) -> bool:
    if not RUN_DIR_RE.match(run_dir.name):
        return False
    try:
        if run_dir.parent.resolve() != output_dir.resolve():
            return False
    except OSError:
        return False
    # A published report (including one with an unreadable manifest) must survive.
    return not (run_dir / "manifest.json").exists()


def _delete_dir(path: Path, result: dict[str, Any]) -> None:
    if not path.exists():
        return
    if not path.is_dir():
        result["skipped"].append(f"不是目录：{path}")
        return
    try:
        shutil.rmtree(path, ignore_errors=False)
        result["deleted_dirs"].append(str(path))
    except OSError as err:
        result["errors"].append(f"{path}: {type(err).__name__}: {err}")


class JobManager:
    def get_current_job(self) -> CrawlJob | None:
        return get_current_job()

    def create_job(self, cfg: CrawlConfig, output_dir: Path) -> CrawlJob:
        return create_job(cfg, output_dir)

    def cancel_current_job(self) -> tuple[bool, str, CrawlJob | None]:
        return cancel_current_job()


def get_current_job() -> CrawlJob | None:
    with _job_lock:
        return _current_job


def create_job(cfg: CrawlConfig, output_dir: Path, *, resume: ResumePlan | None = None,
               birthday_export: BirthdayExport | None = None) -> CrawlJob:
    global _current_job
    with _job_lock:
        if _current_job and _current_job.status in ACTIVE_STATUSES:
            raise RuntimeError("已有任务正在运行，请等待完成后再开始新的任务。")
        _current_job = CrawlJob(cfg, output_dir, resume=resume, birthday_export=birthday_export)
        _current_job.start()
        return _current_job


def cancel_current_job() -> tuple[bool, str, CrawlJob | None]:
    job = get_current_job()
    if not job:
        return False, "当前没有可取消的任务。", None
    if job.status in {"completed", "failed", "cancelled"}:
        return True, "任务已结束，无需取消。", job
    job.request_cancel("正在取消，请等待当前请求结束。")
    return True, "已请求取消任务。", job


def serialize_job(job: CrawlJob | None) -> dict[str, Any] | None:
    return job.snapshot() if job else None
