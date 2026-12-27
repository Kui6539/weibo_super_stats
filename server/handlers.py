from __future__ import annotations

import os
import re
import shutil
import time
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlparse

from cookie_helper import (
    CookieFetchError,
    browser_display_name,
    clear_cdp_debug_cache,
    close_debug_browser,
    extract_cookie_from_text,
    get_weibo_cookie_header,
    launch_debug_browser,
    normalize_browser_name,
)
from core.birthday_runs import BirthdayExport, list_packages, resolve_package
from core.crawl_types import CrawlConfig
from core.cache import CacheStore, read_manifest
from core.config import (
    REPORT_MODE_WEEKLY,
    normalize_report_mode,
    activate_preset,
    app_defaults,
    build_crawl_config,
    clear_config,
    delete_preset,
    duplicate_preset,
    get_presets_payload,
    load_saved_config,
    parse_datetime_local,
    save_user_config,
    save_preset,
    validate_config_payload,
)
from core.errors import CacheError, WeiboStatsError, to_error_response
from core.history import (
    add_history_item_from_manifest,
    find_history_duplicate,
    find_history_item,
    load_history,
    remove_history_item,
    resolve_history_report_dir,
    scan_output_history,
)
from core.job import (
    ACTIVE_STATUSES,
    cancel_current_job,
    console_log,
    create_job,
    get_current_job,
    serialize_job,
)
from core.resume import prepare_resume
from core.run_guard import reserve_runs
from core.output_cleanup import cleanup_output, cleanup_preview, output_summary
from core.paths import is_relative_to, normalize_output_dir, safe_resolve
from crawler import parse_super_topic_id
from export.reexport import reexport_from_cache
from modules.crawler_client import WeiboClient
from modules.images.candidate_thumbnails import THUMBNAIL_DIR_NAME
from modules.topic import (
    build_report_title,
    calculate_weekly_issue,
    format_report_title_with_issue,
    normalize_issue_value,
    normalize_super_topic_name,
)
from modules.weibo_chaohua_api import CHAOHUA_API_URL, extract_chaohua_topic_name, initial_chaohua_params
from server.responses import (
    json_error,
    json_ok,
    parse_json_body,
    send_json,
    send_static_file,
)

ROOT_DIR = Path(__file__).resolve().parents[1]
WEB_ROOT = ROOT_DIR / "web"
HELP_DOC_PATH = ROOT_DIR / "docs" / "Cookie获取简短教程.md"
BACKGROUND_PATH = WEB_ROOT / "Background.png"


class AppRequestHandler(BaseHTTPRequestHandler):
    server_version = "WeiboStatsHTML/3.0"

    def do_GET(self) -> None:
        path = urlparse(self.path).path
        if path == "/api/defaults":
            self.handle_get_config()
            return
        if path == "/api/presets":
            self.handle_get_presets()
            return
        if path == "/api/history":
            self.handle_history()
            return
        if path == "/api/status":
            self.handle_status()
            return
        if path == "/api/report-preview":
            self.handle_report_preview()
            return
        if path == "/api/report-asset":
            self.handle_report_asset()
            return
        if path == "/api/candidate-thumbnail":
            self.handle_candidate_thumbnail()
            return
        if path == "/api/history/asset":
            self.handle_history_asset()
            return
        if path == "/api/help-doc":
            self.handle_help_doc()
            return
        if path == "/Background.png":
            if BACKGROUND_PATH.exists() and BACKGROUND_PATH.is_file():
                send_static_file(self, BACKGROUND_PATH)
            else:
                json_error(self, "NOT_FOUND", "背景图片不存在", "请确认 web/Background.png 是否存在。", HTTPStatus.NOT_FOUND)
            return
        if path == "/favicon.ico":
            self.send_response(HTTPStatus.NO_CONTENT)
            self.end_headers()
            return

        static_path = resolve_static_path(path)
        if static_path:
            send_static_file(self, static_path)
            return
        json_error(self, "NOT_FOUND", "接口或页面不存在", "请检查访问地址。", HTTPStatus.NOT_FOUND)

    def do_POST(self) -> None:
        path = urlparse(self.path).path
        try:
            if path == "/api/birthday/packages":
                json_ok(self, {"packages": list_packages()})
                return
            if path == "/api/birthday/open-review":
                folder = resolve_package(parse_json_body(self).get("package"))
                open_local_path(folder / "birthday_review.html")
                json_ok(self, {"opened": True})
                return
            if path == "/api/birthday/export":
                payload = parse_json_body(self)
                folder = resolve_package(payload.get("package"))
                plan = BirthdayExport.parse(payload)
                job = create_job(CrawlConfig("", "", report_mode="birthday"), folder, birthday_export=plan)
                json_ok(self, {"job": serialize_job(job)})
                return
            if path == "/api/preflight":
                self.handle_preflight()
                return
            if path == "/api/topic-preview":
                self.handle_topic_preview()
                return
            if path == "/api/check-cookie":
                self.handle_check_cookie()
                return
            if path == "/api/clear-config":
                self.handle_clear_config()
                return
            if path == "/api/cancel-job":
                self.handle_cancel_job()
                return
            if path == "/api/cache-status":
                self.handle_cache_status()
                return
            if path == "/api/reexport":
                self.handle_reexport()
                return
            if path == "/api/history/scan":
                self.handle_history_scan()
                return
            if path == "/api/history/remove":
                self.handle_history_remove()
                return
            if path == "/api/history/cache-status":
                self.handle_history_cache_status()
                return
            if path == "/api/history/resume":
                self.handle_resume()
                return
            if path == "/api/history/reexport":
                self.handle_history_reexport()
                return
            if path == "/api/history/open-dir":
                self.handle_history_open_dir()
                return
            if path == "/api/history/preview":
                self.handle_history_preview()
                return
            if path == "/api/presets/save":
                self.handle_presets_save()
                return
            if path == "/api/presets/delete":
                self.handle_presets_delete()
                return
            if path == "/api/presets/activate":
                self.handle_presets_activate()
                return
            if path == "/api/presets/duplicate":
                self.handle_presets_duplicate()
                return
            if path == "/api/output/summary":
                self.handle_output_summary()
                return
            if path == "/api/output/cleanup-preview":
                self.handle_output_cleanup_preview()
                return
            if path == "/api/output/cleanup":
                self.handle_output_cleanup()
                return
            if path == "/api/start":
                self.handle_start()
                return
            if path == "/api/config":
                self.handle_save_config()
                return
            if path == "/api/select":
                self.handle_select()
                return
            if path == "/api/cancel-selection":
                self.handle_cancel_selection()
                return
            if path == "/api/cookie/auto":
                self.handle_cookie_auto()
                return
            if path == "/api/cookie/edge-debug":
                self.handle_cookie_edge_debug()
                return
            if path == "/api/cookie/clear-cdp-cache":
                self.handle_cookie_clear_cdp_cache()
                return
            if path == "/api/cookie/extract":
                self.handle_cookie_extract()
                return
            if path == "/api/open-result-dir":
                self.handle_open_result_dir()
                return
            if path == "/api/activity/open-review":
                self.handle_activity_open_review()
                return
            json_error(self, "NOT_FOUND", "接口不存在", "请检查请求地址。", HTTPStatus.NOT_FOUND)
        except CookieFetchError as err:
            console_log(f"Cookie 自动读取失败：{err}")
            json_error(self, "COOKIE_AUTO_FAILED", "Cookie 自动读取失败", str(err), HTTPStatus.BAD_REQUEST)
        except WeiboStatsError as err:
            send_json(self, to_error_response(err), HTTPStatus.BAD_REQUEST)
        except RuntimeError as err:
            json_error(self, "TASK_CONFLICT", str(err), "请等待当前任务完成或取消后重试。", HTTPStatus.CONFLICT)
        except ValueError as err:
            json_error(self, "BAD_REQUEST", str(err), "请检查输入参数后重试。", HTTPStatus.BAD_REQUEST)
        except Exception as err:
            self.handle_unknown_error(path, err)

    def handle_get_config(self) -> None:
        defaults = app_defaults()
        json_ok(self, {"defaults": defaults}, defaults=defaults)

    def handle_get_presets(self) -> None:
        data = get_presets_payload()
        json_ok(self, data, **data)

    def handle_save_config(self) -> None:
        payload = parse_json_body(self)
        config = save_user_config(payload)
        json_ok(self, {"config": config}, config=config)

    def handle_start(self) -> None:
        payload = parse_json_body(self)
        duplicate = find_duplicate_topic_issue(payload)
        if duplicate:
            raise ValueError(build_duplicate_topic_issue_message(duplicate))
        cfg, output_dir = build_crawl_config(payload)
        save_user_config(payload)
        job = create_job(cfg, output_dir)
        snapshot = serialize_job(job)
        json_ok(self, {"job": snapshot}, job=snapshot)

    def handle_status(self) -> None:
        job = get_current_job()
        since = parse_qs(urlparse(self.path).query).get("since", [""])[0]
        snapshot = job.snapshot(since=since) if job else None
        json_ok(self, {"job": snapshot}, job=snapshot)

    def handle_history(self) -> None:
        history = load_history()
        json_ok(self, {"history": history, "items": history.get("items", [])}, history=history, items=history.get("items", []))

    def handle_select(self) -> None:
        payload = parse_json_body(self)
        job = get_current_job()
        if not job:
            raise ValueError("没有正在运行的任务。")
        job.submit_selection(list(payload.get("indexes") or []), payload.get("comment_selection"))
        snapshot = job.snapshot()
        json_ok(self, {"job": snapshot}, job=snapshot)

    def handle_cancel_selection(self) -> None:
        job = get_current_job()
        if not job:
            raise ValueError("没有正在运行的任务。")
        job.cancel_selection()
        snapshot = job.snapshot()
        json_ok(self, {"job": snapshot}, job=snapshot)

    def handle_preflight(self) -> None:
        payload = parse_json_body(self)
        data = build_preflight(payload)
        json_ok(self, data, **data)

    def handle_topic_preview(self) -> None:
        payload = parse_json_body(self)
        data = resolve_topic_preview(payload)
        json_ok(self, data, **data)

    def handle_check_cookie(self) -> None:
        payload = parse_json_body(self)
        data = check_cookie_state(payload)
        json_ok(self, data, **data)

    def handle_clear_config(self) -> None:
        payload = parse_json_body(self)
        config = clear_config(str(payload.get("scope") or "cookie"))
        json_ok(self, {"config": config}, config=config)

    def handle_cancel_job(self) -> None:
        ok, message, job = cancel_current_job()
        snapshot = serialize_job(job)
        if not ok:
            send_json(
                self,
                {
                    "ok": False,
                    "error": {
                        "code": "NO_ACTIVE_JOB",
                        "message": "没有正在运行的任务",
                        "suggestion": "当前没有需要取消的任务。",
                    },
                    "job": snapshot,
                },
            )
            return
        json_ok(self, {"message": message, "job": snapshot}, message=message, job=snapshot)

    def handle_cache_status(self) -> None:
        payload = parse_json_body(self)
        run_dir = resolve_run_dir_from_payload(payload)
        if not run_dir.exists() or not run_dir.is_dir():
            json_error(self, "CACHE_DIR_NOT_FOUND", "运行目录不存在", "请确认 run_dir 指向 output 下的时间戳目录。", HTTPStatus.NOT_FOUND)
            return
        data = CacheStore(run_dir).get_cache_status()
        json_ok(self, data, **data)

    def handle_reexport(self) -> None:
        payload = parse_json_body(self)
        run_dir = resolve_run_dir_from_payload(payload)
        if not run_dir.exists() or not run_dir.is_dir():
            json_error(self, "CACHE_DIR_NOT_FOUND", "运行目录不存在", "请确认 run_dir 指向 output 下的时间戳目录。", HTTPStatus.NOT_FOUND)
            return
        data = reexport_from_cache(
            run_dir,
            selected_post_ids=payload.get("selected_post_ids"),
            export_types=list(payload.get("export_types") or []),
        )
        if isinstance(data.get("manifest"), dict):
            add_history_item_from_manifest(run_dir, data["manifest"])
        json_ok(self, data, **data)

    def handle_history_scan(self) -> None:
        payload = parse_json_body(self)
        data = scan_output_history(payload.get("output_dir") or "output")
        json_ok(self, data, **data)

    def handle_history_remove(self) -> None:
        payload = parse_json_body(self)
        run_id = str(payload.get("run_id") or "").strip()
        if not run_id:
            raise ValueError("请填写 run_id。")
        item = find_history_item(run_id)
        if payload.get("delete_files"):
            if payload.get("confirm") is not True:
                json_error(self, "DELETE_CONFIRM_REQUIRED", "删除真实文件需要二次确认", "请确认 delete_files=true 且 confirm=true。", HTTPStatus.BAD_REQUEST)
                return
            report_dir = resolve_history_report_dir(run_id)
            output_root = (ROOT_DIR / "output").resolve()
            if not is_relative_to(report_dir, output_root) or not re.match(r"^\d{8}_\d{6}$", report_dir.name):
                json_error(self, "DELETE_PATH_REJECTED", "拒绝删除非运行目录", "只能删除 output 下的时间戳运行目录。", HTTPStatus.BAD_REQUEST)
                return
            with reserve_runs(report_dir):
                if report_dir.is_dir():
                    shutil.rmtree(report_dir)
        history = remove_history_item(run_id)
        json_ok(self, {"history": history, "removed": run_id, "item": item}, history=history, removed=run_id, item=item)

    def handle_history_cache_status(self) -> None:
        payload = parse_json_body(self)
        run_dir = resolve_history_report_dir(str(payload.get("run_id") or ""))
        data = CacheStore(run_dir).get_cache_status()
        json_ok(self, data, **data)

    def handle_resume(self) -> None:
        payload = parse_json_body(self)
        source = resolve_history_report_dir(str(payload.get("run_id") or ""))
        if source.parent != (ROOT_DIR / "output").resolve():
            raise ValueError("仅支持项目 output 下的历史任务。")
        cfg, plan = prepare_resume(source, payload)
        job = create_job(cfg, source.parent, resume=plan)
        snapshot = serialize_job(job)
        json_ok(self, {"job": snapshot}, job=snapshot)

    def handle_history_reexport(self) -> None:
        payload = parse_json_body(self)
        run_dir = resolve_history_report_dir(str(payload.get("run_id") or ""))
        data = reexport_from_cache(
            run_dir,
            selected_post_ids=payload.get("selected_post_ids"),
            export_types=list(payload.get("export_types") or []),
        )
        if isinstance(data.get("manifest"), dict):
            add_history_item_from_manifest(run_dir, data["manifest"])
        json_ok(self, data, **data)

    def handle_activity_open_review(self) -> None:
        payload = parse_json_body(self)
        run_dir = resolve_run_dir_from_payload(payload)
        target = (run_dir / "activity_review.html").resolve()
        if not is_relative_to(target, run_dir) or not target.is_file():
            raise ValueError("该任务没有活动复核页面，请先生成活动复核包。")
        open_local_path(target)
        send_json(self, {"path": str(target)})

    def handle_history_open_dir(self) -> None:
        payload = parse_json_body(self)
        run_dir = resolve_history_report_dir(str(payload.get("run_id") or ""))
        open_local_path(run_dir)
        send_json(self, {"path": str(run_dir)})

    def handle_history_preview(self) -> None:
        payload = parse_json_body(self)
        run_dir = resolve_history_report_dir(str(payload.get("run_id") or ""))
        manifest_path = run_dir / "manifest.json"
        md_path: Path | None = None
        if manifest_path.exists():
            import json as _json
            manifest = _json.loads(manifest_path.read_text(encoding="utf-8"))
            files = manifest.get("files") if isinstance(manifest.get("files"), dict) else {}
            md_name = files.get("markdown")
            if md_name:
                candidate = Path(str(md_name))
                if not candidate.is_absolute():
                    candidate = run_dir / candidate
                if candidate.exists() and candidate.is_file():
                    md_path = candidate
        if not md_path:
            for name in ("weekly_report.md", "report.md"):
                candidate = run_dir / name
                if candidate.exists() and candidate.is_file():
                    md_path = candidate
                    break
        if not md_path:
            json_error(self, "NO_MARKDOWN", "该历史任务没有 Markdown 报告", "请确认报告文件是否存在。", HTTPStatus.NOT_FOUND)
            return
        try:
            markdown = md_path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            markdown = md_path.read_text(encoding="utf-8-sig")
        send_json(self, {"markdown": markdown, "path": _rel_display_path(md_path)})

    def handle_history_asset(self) -> None:
        parsed = urlparse(self.path)
        qs = parse_qs(parsed.query)
        run_id = (qs.get("run_id") or [""])[0]
        rel_text = (qs.get("path") or [""])[0]
        if not run_id or not rel_text:
            json_error(self, "BAD_REQUEST", "缺少参数", "需要 run_id 和 path 参数。", HTTPStatus.BAD_REQUEST)
            return
        run_dir = resolve_history_report_dir(run_id)
        asset_path = resolve_report_asset_path(run_dir / "_placeholder", rel_text)
        if not asset_path:
            json_error(self, "ASSET_NOT_FOUND", "资源不存在", "请检查路径。", HTTPStatus.NOT_FOUND)
            return
        send_static_file(self, asset_path)

    def handle_presets_save(self) -> None:
        payload = parse_json_body(self)
        preset = payload.get("preset") if isinstance(payload.get("preset"), dict) else payload
        data = save_preset(str(payload.get("preset_id") or payload.get("id") or ""), dict(preset))
        json_ok(self, data, **data)

    def handle_presets_delete(self) -> None:
        payload = parse_json_body(self)
        data = delete_preset(str(payload.get("preset_id") or payload.get("id") or ""))
        json_ok(self, data, **data)

    def handle_presets_activate(self) -> None:
        payload = parse_json_body(self)
        data = activate_preset(str(payload.get("preset_id") or payload.get("id") or ""))
        json_ok(self, data, **data)

    def handle_presets_duplicate(self) -> None:
        payload = parse_json_body(self)
        data = duplicate_preset(
            str(payload.get("source_id") or payload.get("preset_id") or payload.get("id") or ""),
            str(payload.get("new_id") or "") or None,
            str(payload.get("name") or "") or None,
        )
        json_ok(self, data, **data)

    def handle_output_summary(self) -> None:
        payload = parse_json_body(self)
        data = output_summary(payload.get("output_dir") or "output")
        json_ok(self, data, **data)

    def handle_output_cleanup_preview(self) -> None:
        payload = parse_json_body(self)
        data = cleanup_preview(
            output_dir=payload.get("output_dir") or "output",
            older_than_days=payload.get("older_than_days"),
            keep_recent=parse_optional_int(payload.get("keep_recent"), 5),
            incomplete_only=bool(payload.get("incomplete_only")),
            include_warnings=bool(payload.get("include_warnings")),
            include_failed=bool(payload.get("include_failed")),
            selected_run_ids=list(payload.get("selected_run_ids") or []) if isinstance(payload.get("selected_run_ids"), list) else None,
        )
        json_ok(self, data, **data)

    def handle_output_cleanup(self) -> None:
        payload = parse_json_body(self)
        data = cleanup_output(
            output_dir=payload.get("output_dir") or "output",
            confirm=payload.get("confirm") is True,
            older_than_days=payload.get("older_than_days"),
            keep_recent=parse_optional_int(payload.get("keep_recent"), 5),
            incomplete_only=bool(payload.get("incomplete_only")),
            include_warnings=bool(payload.get("include_warnings")),
            include_failed=bool(payload.get("include_failed")),
            selected_run_ids=list(payload.get("selected_run_ids") or []) if isinstance(payload.get("selected_run_ids"), list) else None,
        )
        json_ok(self, data, **data)

    def handle_report_preview(self) -> None:
        parsed = urlparse(self.path)
        qs_md = parse_qs(parsed.query).get("md_path", [])
        if qs_md and qs_md[0]:
            report_path = resolve_report_file_path(qs_md[0])
        else:
            report_path = current_report_md_path()
        if not report_path:
            json_error(self, "NO_MARKDOWN_REPORT", "当前没有可预览的 Markdown 周报", "请先完成一次导出。", HTTPStatus.NOT_FOUND)
            return
        try:
            markdown = report_path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            markdown = report_path.read_text(encoding="utf-8-sig")
        send_json(self, {"markdown": markdown, "path": _rel_display_path(report_path)})

    def handle_report_asset(self) -> None:
        parsed = urlparse(self.path)
        qs = parse_qs(parsed.query)
        if qs.get("run_dir"):
            asset_path = resolve_exported_page(qs["run_dir"][0], qs.get("path", [""])[0])
            if asset_path is None:
                json_error(self, "ASSET_NOT_FOUND", "未找到导出的长图", "请检查长图是否已生成。", HTTPStatus.NOT_FOUND)
                return
            send_static_file(self, asset_path)
            return
        qs_md = qs.get("md_path", [])
        if qs_md and qs_md[0]:
            report_path = resolve_report_file_path(qs_md[0])
        else:
            report_path = current_report_md_path()
        if not report_path:
            json_error(self, "NO_MARKDOWN_REPORT", "当前没有可预览的 Markdown 周报", "请先完成一次导出。", HTTPStatus.NOT_FOUND)
            return
        rel_values = qs.get("path", [])
        rel_text = rel_values[0] if rel_values else ""
        asset_path = resolve_report_asset_path(report_path, rel_text)
        if not asset_path:
            json_error(self, "ASSET_NOT_FOUND", "资源不存在", "请检查 Markdown 中的图片路径。", HTTPStatus.NOT_FOUND)
            return
        send_static_file(self, asset_path)

    def handle_candidate_thumbnail(self) -> None:
        parsed = urlparse(self.path)
        qs = parse_qs(parsed.query)
        run_id = (qs.get("run_id") or [""])[0]
        rel_text = (qs.get("path") or [""])[0]
        job = get_current_job()
        run_dir = getattr(job, "run_dir", None) if job else None
        if not run_dir or not rel_text:
            json_error(self, "ASSET_NOT_FOUND", "缩略图不存在", "当前没有可读取的候选缩略图。", HTTPStatus.NOT_FOUND)
            return
        run_dir = Path(run_dir).resolve()
        if run_id and run_id != run_dir.name:
            json_error(self, "ASSET_NOT_FOUND", "缩略图不属于当前任务", "请刷新任务状态后重试。", HTTPStatus.NOT_FOUND)
            return
        cache_dir = CacheStore(run_dir).cache_dir
        try:
            asset_path = safe_resolve(cache_dir, unquote(rel_text).replace("\\", "/"))
        except ValueError:
            json_error(self, "ASSET_PATH_REJECTED", "缩略图路径越界", "已拒绝访问非缓存目录资源。", HTTPStatus.BAD_REQUEST)
            return
        thumbnail_root = (cache_dir / THUMBNAIL_DIR_NAME).resolve()
        if not is_relative_to(asset_path, thumbnail_root) or not asset_path.exists() or not asset_path.is_file():
            json_error(self, "ASSET_NOT_FOUND", "缩略图不存在", "请刷新任务状态后重试。", HTTPStatus.NOT_FOUND)
            return
        send_static_file(self, asset_path)

    def handle_help_doc(self) -> None:
        if not HELP_DOC_PATH.exists() or not HELP_DOC_PATH.is_file():
            json_error(self, "HELP_DOC_NOT_FOUND", "教程文档不存在", "请确认 docs/Cookie获取简短教程.md 是否存在。", HTTPStatus.NOT_FOUND)
            return
        try:
            markdown = HELP_DOC_PATH.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            markdown = HELP_DOC_PATH.read_text(encoding="utf-8-sig")
        send_json(self, {"markdown": markdown, "path": _rel_display_path(HELP_DOC_PATH)})

    def handle_open_result_dir(self) -> None:
        payload = parse_json_body(self)
        run_dir_value = (payload.get("run_dir") or "").strip() if payload else ""
        if run_dir_value:
            result_dir = Path(run_dir_value)
            if not result_dir.exists() or not result_dir.is_dir():
                result_dir = None
        else:
            result_dir = current_result_dir_path()
        if not result_dir:
            raise ValueError("当前没有可打开的导出目录。")
        open_local_path(result_dir)
        send_json(self, {"path": str(result_dir)})

    def handle_cookie_auto(self) -> None:
        payload = parse_json_body(self)
        browser = normalize_browser_name(payload.get("browser"))
        browser_label = browser_display_name(browser)
        console_log(f"正在自动读取 {browser_label} Cookie...")
        cookie = get_weibo_cookie_header(browser=browser)
        console_log(f"{browser_label} Cookie 自动读取成功。")
        console_log(f"等待 3 秒后关闭调试 {browser_label}，确保浏览器登录状态写入本地配置目录。")
        time.sleep(3)
        debug_browser_closed = close_debug_browser(browser)
        if debug_browser_closed:
            console_log(f"调试 {browser_label} 已自动关闭。")
        send_json(
            self,
            {
                "cookie": cookie,
                "browser": browser,
                "browser_label": browser_label,
                "debug_browser_closed": debug_browser_closed,
                "debug_edge_closed": debug_browser_closed if browser == "edge" else False,
            },
        )

    def handle_cookie_edge_debug(self) -> None:
        payload = parse_json_body(self)
        browser = normalize_browser_name(payload.get("browser"))
        browser_label = browser_display_name(browser)
        console_log(f"正在打开调试 {browser_label}...")
        endpoint = launch_debug_browser(browser, ROOT_DIR / f".{browser}_cdp_profile")
        console_log(f"调试 {browser_label} 已启动：{endpoint}")
        send_json(self, {"endpoint": endpoint, "browser": browser, "browser_label": browser_label})

    def handle_cookie_clear_cdp_cache(self) -> None:
        console_log("正在清理 CDP 调试缓存...")
        result = clear_cdp_debug_cache(ROOT_DIR)
        deleted_count = len(result.get("deleted") or [])
        missing_count = len(result.get("missing") or [])
        errors = list(result.get("errors") or [])
        if errors:
            send_json(
                self,
                {
                    "ok": False,
                    **result,
                    "error": {
                        "code": "CDP_CACHE_CLEAR_FAILED",
                        "message": "CDP 调试缓存清理不完整",
                        "suggestion": "请关闭调试浏览器窗口后重试。",
                    },
                },
                HTTPStatus.CONFLICT,
            )
            return
        console_log(f"CDP 调试缓存清理完成：删除 {deleted_count} 个，未找到 {missing_count} 个。")
        send_json(self, {"ok": True, **result})

    def handle_cookie_extract(self) -> None:
        payload = parse_json_body(self)
        cookie = extract_cookie_from_text(str(payload.get("text") or ""))
        if not cookie:
            raise ValueError("粘贴内容中未识别到 Cookie。")
        send_json(self, {"cookie": cookie})

    def handle_unknown_error(self, path: str, err: Exception) -> None:
        if path == "/api/preflight":
            json_error(self, "PREFLIGHT_FAILED", "预检查失败", "请检查输入参数后重试。", HTTPStatus.INTERNAL_SERVER_ERROR)
            return
        if path == "/api/check-cookie":
            json_error(self, "COOKIE_CHECK_FAILED", "Cookie 检测失败", "请确认已登录微博网页，或重新获取 Cookie。", HTTPStatus.INTERNAL_SERVER_ERROR)
            return
        if path == "/api/clear-config":
            json_error(self, "CLEAR_CONFIG_FAILED", "清空配置失败", "请确认配置文件没有被其他程序占用后重试。", HTTPStatus.INTERNAL_SERVER_ERROR)
            return
        json_error(self, "INTERNAL_ERROR", "任务执行失败", f"{type(err).__name__}: {err}", HTTPStatus.INTERNAL_SERVER_ERROR)

    def log_message(self, _format: str, *_args: Any) -> None:
        return


def build_preflight(payload: dict[str, Any]) -> dict[str, Any]:
    checks = validate_config_payload(payload)
    duplicate = find_duplicate_topic_issue(payload)
    if duplicate:
        checks.append({
            "id": "duplicate_issue",
            "label": "周报期数",
            "status": "error",
            "message": build_duplicate_topic_issue_message(duplicate),
        })
    elif normalize_report_mode(payload.get("report_mode")) == REPORT_MODE_WEEKLY:
        checks.append({
            "id": "duplicate_issue",
            "label": "周报期数",
            "status": "ok",
            "message": "当前超话与期数未发现重复历史。",
        })
    job = get_current_job()
    if job and job.status in ACTIVE_STATUSES:
        checks.append({"id": "active_job", "label": "任务状态", "status": "error", "message": "当前已有任务正在运行。请等待完成或取消后再开始。"})
    else:
        checks.append({"id": "active_job", "label": "任务状态", "status": "ok", "message": "当前没有运行中的任务。"})
    can_start = not any(item["status"] == "error" for item in checks)
    return {"can_start": can_start, "checks": checks}


def find_duplicate_topic_issue(payload: dict[str, Any]) -> dict[str, Any] | None:
    if normalize_report_mode(payload.get("report_mode")) != REPORT_MODE_WEEKLY:
        return None
    super_topic = str(payload.get("super_topic") or "").strip()
    issue = normalize_issue_value(payload.get("issue")) or str(calculate_weekly_issue(_topic_preview_reference(payload)))
    if not super_topic or not issue:
        return None
    return find_history_duplicate(super_topic, issue)


def build_duplicate_topic_issue_message(item: dict[str, Any]) -> str:
    title = str(item.get("title_with_issue") or item.get("report_title") or item.get("super_topic_name") or item.get("run_id") or "该周报")
    run_id = str(item.get("run_id") or "")
    if run_id:
        return f"已存在相同超话与期数的历史任务：{title}（{run_id}）。"
    return f"已存在相同超话与期数的历史任务：{title}。"


def resolve_topic_preview(
    payload: dict[str, Any],
    *,
    client_factory: Any = WeiboClient,
) -> dict[str, str]:
    super_topic = str(payload.get("super_topic") or "").strip()
    topic_id = parse_super_topic_id(super_topic) if super_topic else ""
    issue = normalize_issue_value(payload.get("issue")) or str(calculate_weekly_issue(_topic_preview_reference(payload)))
    if not topic_id:
        return {
            "super_topic_id": "",
            "topic_name": "",
            "issue": issue,
            "title": "",
            "title_with_issue": "",
            "source": "empty",
            "message": "无法解析超话 ID，请检查链接或 ID。",
        }

    topic_name = normalize_super_topic_name(super_topic)
    source = "fallback" if topic_name else "id"
    message = "已解析超话 ID，等待识别名称。"
    cookie = str(payload.get("cookie") or "").strip()
    if cookie:
        try:
            client = client_factory(cookie=cookie, timeout=(3, 8), retry=0, pause_seconds=0)
            data = client.get_json(
                CHAOHUA_API_URL,
                params=initial_chaohua_params(topic_id),
                headers={
                    "Referer": f"https://weibo.com/p/{topic_id}/super_index",
                    "X-Requested-With": "XMLHttpRequest",
                    "Accept": "application/json, text/plain, */*",
                },
            )
            fetched_name = normalize_super_topic_name(extract_chaohua_topic_name(data))
            if fetched_name:
                topic_name = fetched_name
                source = "chaohua_api"
                message = "已识别超话名称。"
        except Exception as err:
            message = f"已解析超话 ID，但名称识别失败：{type(err).__name__}"
    else:
        message = "已解析超话 ID；填写 Cookie 后可识别超话名称。"

    title = build_report_title(topic_name, super_topic)
    title_with_issue = format_report_title_with_issue(title, issue)
    if source == "chaohua_api":
        message = title_with_issue
    return {
        "super_topic_id": topic_id,
        "topic_name": topic_name,
        "issue": issue,
        "title": title,
        "title_with_issue": title_with_issue,
        "source": source,
        "message": message,
    }


def _topic_preview_reference(payload: dict[str, Any]) -> Any:
    for key in ("window_end", "window_start"):
        try:
            return parse_datetime_local(payload.get(key))
        except ValueError:
            continue
    return None


def check_cookie_state(payload: dict[str, Any]) -> dict[str, str]:
    cookie = str(payload.get("cookie") or "").strip()
    super_topic = str(payload.get("super_topic") or "").strip()
    topic_id = parse_super_topic_id(super_topic) if super_topic else None
    return WeiboClient(cookie=cookie, timeout=10, retry=0).check_cookie(topic_id)


def parse_optional_int(value: Any, default: int) -> int:
    if value is None or value == "":
        return default
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def resolve_run_dir_from_payload(payload: dict[str, Any]) -> Path:
    raw = str(payload.get("run_dir") or "").strip()
    if not raw:
        raise ValueError("请填写运行目录。")
    path = Path(raw).expanduser()
    path = (ROOT_DIR / path).resolve() if not path.is_absolute() else path.resolve()
    configured_output = normalize_output_dir(load_saved_config().get("output_dir")).resolve()
    allowed_roots = [ROOT_DIR.resolve(), configured_output]
    if not any(is_relative_to(path, root) for root in allowed_roots):
        raise ValueError("运行目录不在允许的项目或导出目录范围内。")
    return path


def current_report_md_path() -> Path | None:
    job = get_current_job()
    if not job:
        return None
    snapshot = job.snapshot()
    result = snapshot.get("result")
    if not isinstance(result, dict):
        return None
    md_path = result.get("md")
    if not md_path:
        return None
    path = Path(str(md_path))
    if path.exists() and path.is_file():
        return path.resolve()
    return None


def current_result_dir_path() -> Path | None:
    job = get_current_job()
    if not job:
        return None
    snapshot = job.snapshot()
    result = snapshot.get("result")
    if not isinstance(result, dict):
        return None
    run_dir = result.get("run_dir")
    if not run_dir:
        return None
    path = Path(str(run_dir))
    if path.exists() and path.is_dir():
        return path.resolve()
    return None


def resolve_report_file_path(raw: str) -> Path | None:
    """Resolve a report path while keeping preview reads inside known roots."""
    value = str(raw or "").strip()
    if not value:
        return None
    path = Path(value).expanduser()
    path = (ROOT_DIR / path).resolve() if not path.is_absolute() else path.resolve()
    try:
        configured_output = normalize_output_dir(load_saved_config().get("output_dir")).resolve()
    except Exception:
        configured_output = (ROOT_DIR / "output").resolve()
    allowed_roots = (ROOT_DIR.resolve(), configured_output)
    if not any(is_relative_to(path, root) for root in allowed_roots):
        return None
    if path.suffix.lower() not in {".md", ".markdown"}:
        return None
    return path if path.is_file() else None


def _rel_display_path(path: Path) -> str:
    try:
        return str(path.resolve().relative_to(ROOT_DIR.resolve())).replace("\\", "/")
    except ValueError:
        return str(path).replace("\\", "/")


def open_local_path(path: Path) -> None:
    if os.name == "nt":
        os.startfile(str(path))
        return
    raise RuntimeError("当前系统不支持从页面打开本地目录。")


def resolve_exported_page(raw_dir: str, rel_text: str) -> Path | None:
    """JPG-only publications have no Markdown file to anchor their preview."""
    try:
        folder = Path(raw_dir).expanduser().resolve()
        job = get_current_job()
        result = job.snapshot().get("result") if job else None
        if isinstance(result, dict) and result.get("run_dir") and Path(result["run_dir"]).resolve() == folder:
            pages = result.get("image_report_pages")
        else:
            folder = resolve_run_dir_from_payload({"run_dir": raw_dir})
            manifest = read_manifest(folder, {})
            if not isinstance(manifest, dict) or manifest.get("tool") != "weibo_super_stats":
                return None
            files = manifest.get("files")
            pages = files.get("image_report_pages") if isinstance(files, dict) else None
        if not isinstance(pages, (list, tuple)):
            return None
        asset = resolve_report_asset_path(folder / "_placeholder", rel_text)
        if asset and asset.suffix.lower() in {".jpg", ".jpeg", ".png", ".webp"}:
            if any(isinstance(page, (str, Path)) and (folder / page).resolve() == asset for page in pages):
                return asset
    except (CacheError, OSError, ValueError, RuntimeError):
        return None
    return None


def resolve_report_asset_path(report_path: Path, rel_text: str) -> Path | None:
    if not rel_text or re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*:", rel_text):
        return None
    base = report_path.parent.resolve()
    try:
        target = safe_resolve(base, unquote(rel_text).replace("\\", "/"))
    except ValueError:
        return None
    if target.exists() and target.is_file():
        return target
    return None


def resolve_static_path(url_path: str) -> Path | None:
    rel = "index.html" if url_path in {"", "/", "/index.html"} else unquote(url_path).lstrip("/")
    try:
        target = safe_resolve(WEB_ROOT, rel)
    except ValueError:
        return None
    if target.is_file():
        return target
    return None
