"""Crawler compatibility layer.

已迁移：评分/过滤、评论榜单、Markdown/CSV/summary、DOCX、XLSX 等低风险导出入口。
暂留：超话抓取调度、HTML 解析、长正文补全、评论请求调度、图片下载调度和部分历史辅助函数。
"""

from __future__ import annotations

import heapq
import json
import re
import threading
import time
from collections.abc import Callable, Iterable, Iterator
from concurrent.futures import Future, ThreadPoolExecutor, as_completed
from contextlib import contextmanager
from datetime import datetime, timedelta
from functools import partial
from pathlib import Path
from typing import Any

import requests
from bs4 import BeautifulSoup, Tag
from core.cache import CacheStore
from modules.comments.cache_policy import COMMENT_CACHE_SCHEMA_VERSION, reusable
from modules.calibration import recalibrate, _date_key_from_publish_time as _date_key_from_publish_time, _time_age_ratio, _time_weight_from_age_ratio
from core.crawl_types import CrawlConfig, CrawlError
from core.errors import JobCancelled
from core.quality import has_comment_414
from export.csv_exporter import DEFAULT_EXPORT_COLUMN_MAP
from export.csv_exporter import build_export_row as _export_build_row
from export.csv_exporter import export_posts_csv as _export_posts_csv
from export.docx_exporter import export_weekly_report_docx as _export_weekly_report_docx
from export.docx_exporter import export_weekly_report_sum_docx as _export_weekly_report_sum_docx
from export.excel_exporter import export_posts_xlsx as _export_posts_xlsx
from export.markdown_exporter import export_weekly_report_md as _export_weekly_report_md
from export.report_helpers import clean_report_text as _report_clean_report_text
from export.report_helpers import format_hot_comment_text as _report_format_hot_comment_text
from export.report_helpers import format_posts_date_range as _report_format_posts_date_range
from export.report_helpers import iter_report_comments as _report_iter_report_comments
from export.report_helpers import replace_unicode_emoji as _report_replace_unicode_emoji
from export.report_helpers import replace_weibo_emoticons as _report_replace_weibo_emoticons
from export.report_helpers import select_weekly_posts as _report_select_weekly_posts
from export.report_helpers import simplify_hot_comment as _report_simplify_hot_comment
from export.report_helpers import strip_url_like_text as _report_strip_url_like_text
from export.report_helpers import to_rel_path as _report_to_rel_path
from export.summary_exporter import analyze_active_period as _export_analyze_active_period
from export.summary_exporter import build_summary as _export_build_summary
from export.summary_exporter import calc_date_distribution_fit as _export_calc_date_distribution_fit
from export.summary_exporter import write_summary_txt as _export_write_summary_txt
from modules.activity_rules import (
    ACTIVITY_REPORT_MODE,
    extract_super_topic_level,
)
from modules.comments.ranking import build_comment_leaderboards as _comments_build_comment_leaderboards
from modules.crawler_filters import should_exclude_post
from modules.crawler_scoring import PreparedScoreConfig, calculate_score_values, prepare_score_config
from modules.images.url_extract import collect_comment_image_urls as _image_collect_comment_image_urls
from modules.images.url_extract import collect_top_comment_image_urls as _image_collect_top_comment_image_urls
from modules.images.url_extract import dedup_image_urls as _image_dedup_image_urls
from modules.images.url_extract import dedup_keep_order as _image_dedup_keep_order
from modules.images.url_extract import extract_sinaimg_host as _image_extract_sinaimg_host
from modules.images.url_extract import extract_status_image_urls as _image_extract_status_image_urls
from modules.images.url_extract import extract_urls_from_data_node as _image_extract_urls_from_data_node
from modules.images.url_extract import guess_image_ext as _image_guess_image_ext
from modules.images.url_extract import image_signature as _image_image_signature
from modules.images.url_extract import looks_like_image_url as _image_looks_like_image_url
from modules.images.url_extract import split_multi_urls as _image_split_multi_urls
from modules.images.url_extract import split_url_candidates as _image_split_url_candidates
from modules.images.url_extract import to_original_pic_url as _image_to_original_pic_url
from modules.post_normalizer import deduplicate_posts, post_identity_keys
from modules.images.pipeline import download_post_images as download_post_images, _safe_filename_part as _safe_filename_part
from modules.images.media_policy import media_fields, sanitize_still_media, MEDIA_VERSION
from modules.text_cleaning import clean_post_text, clean_topic_tags, collapse_blank_lines, normalize_weibo_text, strip_html_text
from modules.time_utils import normalize_date as _normalize_date
from modules.time_utils import parse_weibo_time
from modules.topic import build_report_title as _topic_build_report_title
from modules.topic import extract_super_topic_name as _topic_extract_super_topic_name
from modules.topic import normalize_super_topic_name as _topic_normalize_super_topic_name
from modules.weibo_chaohua_api import CHAOHUA_API_URL
from modules.weibo_chaohua_api import extract_chaohua_topic_name as _chaohua_extract_topic_name
from modules.weibo_chaohua_api import initial_chaohua_params as _chaohua_initial_params
from modules.weibo_chaohua_api import is_latest_chaohua_flow as _chaohua_is_latest_flow
from modules.weibo_chaohua_api import next_chaohua_params as _chaohua_next_params
from modules.weibo_chaohua_api import parse_chaohua_posts_from_json as _chaohua_parse_posts_from_json
from modules.weibo_html_parser import extract_feed_html_from_page as _html_extract_feed_html_from_page
from modules.weibo_html_parser import extract_original_image_urls as _html_extract_original_image_urls
from modules.weibo_html_parser import is_inside_forwarded_content as _html_is_inside_forwarded_content
from modules.weibo_html_parser import parse_count as _html_parse_count
from modules.weibo_html_parser import parse_fm_view_objects as _html_parse_fm_view_objects
from modules.weibo_html_parser import parse_posts_from_html as _html_parse_posts_from_html
from modules.weibo_url import parse_super_topic_id as _parse_super_topic_id, to_absolute_url

COMMENTS_API_URL = "https://weibo.com/ajax/statuses/buildComments"
COMMENT_ANALYSIS_MIN_ROWS = 60
COMMENT_ANALYSIS_RATIO = 0.36
FINAL_COMMENT_ANALYSIS_LIMIT = 45
EXPORT_COLUMN_MAP = DEFAULT_EXPORT_COLUMN_MAP
DOCX_SIZE_LIMIT_BYTES = 10 * 1000 * 1000
LATEST_FLOW_NO_WINDOW_PAGE_LIMIT = 5
SECONDARY_FLOW_MIN_PAGES = 12
COMMENT_REPLY_PAGE_LIMIT = 50


class CommentAuthError(RuntimeError):
    pass


class WeiboSuperTopicCrawler:
    def __init__(
        self,
        cookie: str,
        user_agent: str | None = None,
        progress_callback: Callable[[str], None] | None = None,
        stage_callback: Callable[[str, list[dict]], None] | None = None,
        comment_cache_reader: Callable[[str], dict | None] | None = None,
        comment_cache_writer: Callable[[str, dict], None] | None = None,
        post_archive_reader: Callable[[str], list[dict]] | None = None,
        post_archive_writer: Callable[[str, list[dict], dict], Any] | None = None,
    ) -> None:
        self.cookie = cookie.strip()
        self.user_agent = user_agent or (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/124.0.0.0 Safari/537.36"
        )
        self.progress_callback = progress_callback
        self.stage_progress: Callable | None = None
        self.stage_callback = stage_callback
        self.comment_cache_reader = comment_cache_reader
        self.comment_cache_writer = comment_cache_writer
        self.post_archive_reader = post_archive_reader
        self.post_archive_writer = post_archive_writer
        self.topic_name = ""
        self.report_title = "微博超话周报"
        self.report_mode = "weekly"
        self.warnings: list[str] = []
        self._comment_auth_failed = threading.Event()
        self._comment_resume_at = 0.0
        self._comment_backoff_lock = threading.Lock()
        self._failed_first_pages: dict[str, float] = {}
        self.page_timings: list[dict] = []
        self._active_page: dict | None = None
        self.cancel_checker: Callable[[], None] | None = None
        self._topic_level_by_author: dict[str, tuple[int, str]] = {}
        self.session = requests.Session()
        self.session.headers.update(
            {
                "User-Agent": self.user_agent,
                "Cookie": self.cookie,
                "X-Requested-With": "XMLHttpRequest",
                "Accept": "application/json, text/plain, */*",
            }
        )

    def _new_session(self) -> requests.Session:
        session = requests.Session()
        session.headers.update(self.session.headers)
        return session

    def _check_cancelled(self) -> None:
        if self.cancel_checker:
            self.cancel_checker()

    def _wait(self, seconds: float) -> None:
        """Allow cancellation during page intervals and HTTP backoff."""
        if seconds <= 0:
            return
        if not self.cancel_checker:
            time.sleep(seconds)
            return
        self._check_cancelled()
        while seconds > 0:
            step = min(seconds, 0.2)
            time.sleep(step)
            seconds -= step
            self._check_cancelled()

    @contextmanager
    def _post_request_workers(
        self,
        workers: int,
        name: str,
        process: Callable[..., Any],
    ) -> Iterator[Callable[[dict], Future[Any]]]:
        thread_state = threading.local()
        sessions: list[requests.Session] = []
        sessions_lock = threading.Lock()

        def run(post: dict) -> Any:
            self._check_cancelled()
            session = getattr(thread_state, "session", None)
            if session is None:
                session = self._new_session()
                thread_state.session = session
                with sessions_lock:
                    sessions.append(session)
            else:
                # Keep the connection pool but isolate response cookies per post,
                # as when each post started with a fresh session.
                session.cookies.clear()
            return process(post, session=session)

        try:
            with ThreadPoolExecutor(max_workers=workers, thread_name_prefix=name) as executor:
                yield lambda post: executor.submit(run, post)
        finally:
            for session in sessions:
                session.close()

    def _timed_page(self, flow, page, fetch, *args, total=0, percent=None):
        """Track the serial feed request, excluding intentional inter-page delays."""
        record = {"flow": flow, "page": page, "attempts": []}
        self._active_page = record
        self._page_progress = (page, total, percent)
        started = time.monotonic()
        try:
            return fetch(*args)
        except Exception as err:
            record["error"] = type(err).__name__
            raise
        finally:
            self._active_page = None
            record["seconds"] = round(time.monotonic() - started, 3)
            record["retries"] = max(0, len(record["attempts"]) - 1)
            self.page_timings.append(record)
            if record["seconds"] >= 3 or record["retries"]:
                self._log(f"{flow}第 {page} 页耗时 {record['seconds']:.2f} 秒，重试 {record['retries']} 次。")

    def _record_page_attempt(self, started, outcome, retry, attempt, limit):
        record = self._active_page
        if record is None:
            return
        record["attempts"].append({"outcome": outcome, "seconds": round(time.monotonic() - started, 3)})
        if retry and self.stage_progress:
            page, total, percent = self._page_progress
            message = f"{record['flow']}第 {page} 页遇到 {outcome}，重试 {attempt}/{limit - 1}"
            self.stage_progress("crawl", page, total, message, percent)

    def _retry_comment_414(self, params, attempt):
        """Always retry a primary cursor. Coalesce duplicate fallback retries during a burst."""
        now = time.monotonic()
        root = params.get("is_mix") == "0" and "max_id" not in params
        post_id = str(params.get("id") or "")
        with self._comment_backoff_lock:
            recent = self._failed_first_pages
            for key in list(recent):
                if now - recent[key] > 30:
                    del recent[key]
            if attempt > 1:
                if root and post_id and params.get("flow") == "1":
                    recent[post_id] = now
                return False
            # Do not suppress another stream, a reply, or a subsequent page.
            # Only omit the identical second request for an already failing
            # fallback first page after several independent primary failures.
            if root and params.get("flow") != "1" and post_id in recent and len(recent) >= 3:
                return False
            self._comment_resume_at = now + 1.5
            return True

    def _request_with_retries(
        self,
        session: requests.Session,
        url: str,
        *,
        retry_label: str = "微博请求",
        max_attempts: int = 4,
        **kwargs: Any,
    ) -> requests.Response:
        headers = dict(kwargs.pop("headers", {}) or {})
        last_error: Exception | None = None
        for attempt in range(1, max(1, max_attempts) + 1):
            self._check_cancelled()
            if url == COMMENTS_API_URL:
                self._wait(self._comment_resume_at - time.monotonic())
            started = time.monotonic() if self._active_page is not None else None
            try:
                resp = session.get(url, headers=headers, **kwargs)
                transient = resp.status_code in {429, 500, 502, 503, 504} and attempt < max_attempts
                if started is not None:
                    self._record_page_attempt(started, f"HTTP {resp.status_code}", transient, attempt, max_attempts)
                # The same short comment request can intermittently return 414.
                # Pause all comment workers before retrying this cursor once.
                if url == COMMENTS_API_URL and resp.status_code == 414 and max_attempts > 1:
                    if self._retry_comment_414(kwargs.get("params") or {}, attempt):
                        self._log(f"{retry_label} 返回 HTTP 414，稍后重试当前页。")
                        continue
                if transient:
                    self._log(f"{retry_label} 临时失败 HTTP {resp.status_code}，重试 {attempt}/{max_attempts - 1}。")
                    self._wait(min(8.0, 0.8 * attempt * attempt))
                    continue
                return resp
            except requests.RequestException as err:
                if started is not None:
                    self._record_page_attempt(started, type(err).__name__, attempt < max_attempts, attempt, max_attempts)
                last_error = err
                if attempt >= max_attempts:
                    break
                self._log(f"{retry_label} 网络中断，重试 {attempt}/{max_attempts - 1}：{err}")
                session.close()
                self._wait(min(8.0, 0.8 * attempt * attempt))
        raise CrawlError(f"{retry_label} 请求失败：{last_error}") from last_error

    def _progress(self, stage, current, total, message, percent=None):
        if self.stage_progress:
            self.stage_progress(stage, current, total, message, percent)
        self._log(message)

    def _log(self, message: str) -> None:
        if self.progress_callback:
            self.progress_callback(message)

    def _emit_stage_cache(self, stage: str, posts: list[dict]) -> None:
        if self.stage_callback:
            self.stage_callback(stage, posts)

    def crawl(self, config: CrawlConfig) -> list[dict]:
        self.page_timings.clear()
        self._failed_first_pages.clear()
        self._comment_resume_at = 0.0
        requested_mode = str(config.report_mode or "").strip().lower()
        if requested_mode == ACTIVITY_REPORT_MODE:
            from modules.activity_pipeline import ActivityPipeline
            return ActivityPipeline(self).crawl(config)
        topic_id = parse_super_topic_id(config.super_topic)
        if not topic_id:
            raise CrawlError("无法从输入中解析超话ID，请确认链接格式。")
        if not self.cookie:
            raise CrawlError("Cookie 为空。请先从已登录的微博页面复制 Cookie。")

        self.report_mode = requested_mode if requested_mode in {"monthly", ACTIVITY_REPORT_MODE} else "weekly"
        self.report_title = build_report_title(self.topic_name, config.super_topic, self.report_mode)

        referer = f"https://weibo.com/p/{topic_id}/super_index"
        use_fixed_window = bool(config.window_start and config.window_end)
        if use_fixed_window:
            window_start = config.window_start or (datetime.now() - timedelta(days=config.days_window))
            window_end = config.window_end or datetime.now()
            if window_end <= window_start:
                raise CrawlError("固定周窗口参数错误：结束时间必须晚于开始时间。")
            self._log(
                f"按固定窗口抓取：{window_start.strftime('%Y-%m-%d %H:%M')} 至 "
                f"{window_end.strftime('%Y-%m-%d %H:%M')}"
            )
        else:
            window_end = datetime.now()
            window_start = window_end - timedelta(days=config.days_window)
            self._log(f"按近 {config.days_window} 天抓取：{window_start.strftime('%Y-%m-%d %H:%M')} 起")

        carryover_hours = max(0, int(config.carryover_hours or 0))
        if carryover_hours > 0:
            self._log(
                f"已启用统计保险窗口：截止前 {carryover_hours} 小时发布的帖子顺延到下一期。"
            )

        all_posts: list[dict] = []
        seen_post_keys: set[str] = set()
        last_page_sig: tuple[str, ...] | None = None
        consecutive_same_pages = 0
        monthly_pages_seen: set[tuple[str, tuple[str, ...]]] = set()
        repeated_cursor_pages = 0
        no_new_hit_streak = 0
        no_window_page_streak = 0
        latest_flow_reached_window = False
        use_chaohua_api = False
        chaohua_latest_flow = False
        chaohua_next_params: dict[str, Any] | None = None
        page_limit = None if self.report_mode in {"monthly", ACTIVITY_REPORT_MODE} else max(1, int(config.max_pages or 80))
        if page_limit is None:
            self._log("月刊抓取不设页数上限；到达所选月份后，连续5页没有窗口内帖子才停止。")

        page = 0
        while True:
            page += 1
            percent = min(60.0, 5 + page * 1.5) if page_limit is None else min(60.0, page * 60 / page_limit)
            label = "最新流" if use_chaohua_api else "超话"
            self._progress("crawl", page, page_limit or 0, f"{label}抓取第 {page} 页...", percent)
            page_started = time.monotonic()
            if use_chaohua_api:
                if page > 1 and not chaohua_next_params:
                    self._log("新版超话接口没有更多页，停止翻页。")
                    break
                page_data = self._timed_page(
                    "最新流", page, self._fetch_chaohua_page, topic_id, chaohua_next_params or _chaohua_initial_params(topic_id),
                    total=page_limit or 0, percent=percent,
                )
                self._apply_chaohua_topic_name(page_data, config.super_topic)
                page_posts = _chaohua_parse_posts_from_json(page_data)
                chaohua_latest_flow = _chaohua_is_latest_flow(page_data)
                chaohua_next_params = _chaohua_next_params(topic_id, page_data)
            else:
                page_html = self._timed_page(
                    "超话网页", page, self._fetch_super_index_page, referer, page,
                    total=page_limit or 0, percent=percent,
                )
                if not self.topic_name:
                    self.topic_name = extract_super_topic_name(page_html, config.super_topic)
                    self.report_title = build_report_title(self.topic_name, config.super_topic, self.report_mode)
                    if self.topic_name:
                        self._log(f"已识别超话名称：{self.topic_name}")
                try:
                    feed_html = extract_feed_html_from_page(page_html)
                    page_posts = parse_posts_from_html(feed_html)
                except (ValueError, CrawlError):
                    if page != 1 or "FM.view(" in page_html:
                        raise
                    self._log("旧版 FM.view 数据块不存在，切换新版超话接口（最新时间流）。")
                    use_chaohua_api = True
                    page_started = time.monotonic()
                    page_data = self._timed_page(
                        "最新流", page, self._fetch_chaohua_page, topic_id, _chaohua_initial_params(topic_id),
                        total=page_limit or 0, percent=percent,
                    )
                    self._apply_chaohua_topic_name(page_data, config.super_topic)
                    page_posts = _chaohua_parse_posts_from_json(page_data)
                    chaohua_latest_flow = _chaohua_is_latest_flow(page_data)
                    if not chaohua_latest_flow:
                        self._log("新版接口未确认最新时间流，将继续使用兼容停页规则。")
                    chaohua_next_params = _chaohua_next_params(topic_id, page_data)
            if not page_posts:
                self._log("本页没有帖子数据，停止翻页。")
                break

            self._observe_topic_levels(page_posts)

            # 用整页签名做“连续重复页”判断，避免仅比较前几条导致误判提前停页
            identities = [post_identity_keys(post) for post in page_posts]
            sig = tuple(min(keys) for keys in identities if keys)
            if sig and last_page_sig == sig:
                consecutive_same_pages += 1
                self._log(f"检测到重复页内容（连续{consecutive_same_pages + 1}页相同），本页只做去重，不作为停页依据。")
            else:
                consecutive_same_pages = 0
            last_page_sig = sig if sig else last_page_sig

            # A monthly run has no page cap. Identical content alone is valid,
            # but repeatedly cycling through the same page/cursor pairs is not.
            if self.report_mode == "monthly" and chaohua_next_params and sig:
                key = (json.dumps(chaohua_next_params, sort_keys=True), sig)
                repeated_cursor_pages = repeated_cursor_pages + 1 if key in monthly_pages_seen else 0
                monthly_pages_seen.add(key)
                if repeated_cursor_pages >= LATEST_FLOW_NO_WINDOW_PAGE_LIMIT:
                    warning = "最新流连续 5 页重复返回相同的帖子和翻页参数，已停止该流，月刊抓取范围未确认完整。"
                    self.warnings.append(warning)
                    self._log(warning)
                    break

            page_recent = 0
            page_kept = 0
            page_bucket_times: list[datetime] = []
            for post, post_keys in zip(page_posts, identities):
                post_dt = parse_publish_datetime(str(post.get("publish_time") or ""))
                bucket_dt = _apply_carryover_bucket(post_dt, carryover_hours)
                if bucket_dt is not None:
                    page_bucket_times.append(bucket_dt)

                if bucket_dt and window_start <= bucket_dt < window_end:
                    page_recent += 1

                keep = bucket_dt is not None and window_start <= bucket_dt < window_end
                if not keep:
                    continue
                if post_keys and post_keys.intersection(seen_post_keys):
                    continue
                seen_post_keys.update(post_keys)
                all_posts.append(post)
                page_kept += 1

            if use_fixed_window:
                self._progress("crawl", page, page_limit or 0, f"第 {page} 页读取 {len(page_posts)} 条，窗口内命中 {page_recent} 条，新增 {page_kept} 条。", percent)
            else:
                self._progress("crawl", page, page_limit or 0, f"第 {page} 页读取 {len(page_posts)} 条，近 {config.days_window} 天命中 {page_recent} 条，新增 {page_kept} 条。", percent)

            if chaohua_latest_flow:
                if page_recent > 0:
                    latest_flow_reached_window = True
                elif page_bucket_times and max(page_bucket_times) < window_end:
                    latest_flow_reached_window = True

                if latest_flow_reached_window and page_recent == 0:
                    no_window_page_streak += 1
                    self._log(
                        "最新时间流连续无时间窗口命中页："
                        f"{no_window_page_streak}/{LATEST_FLOW_NO_WINDOW_PAGE_LIMIT}"
                    )
                else:
                    no_window_page_streak = 0

                if no_window_page_streak >= LATEST_FLOW_NO_WINDOW_PAGE_LIMIT:
                    self._log("已连续5页无时间窗口命中帖子，停止翻页。")
                    break

            # 推荐流兼容规则：连续5页没有“时间窗口内的新增帖子”才停止。
            # 最新时间流在尚未翻到历史统计窗口前不能套用该规则，否则会提前漏掉整周数据。
            should_count_no_new = not chaohua_latest_flow
            if page_kept == 0 and should_count_no_new:
                no_new_hit_streak += 1
                if page_recent > 0:
                    self._log(f"本页窗口内帖子均已收集，连续无新增命中页：{no_new_hit_streak}/5")
                else:
                    self._log(f"连续无新增命中页：{no_new_hit_streak}/5")
            else:
                no_new_hit_streak = 0

            if chaohua_latest_flow and not latest_flow_reached_window:
                self._log("当前仍晚于统计窗口，继续沿最新时间流向前翻页。")

            if no_new_hit_streak >= 5:
                self._log("已连续5页没有时间窗口内的新增帖子，停止翻页。")
                break

            if use_chaohua_api and not chaohua_next_params:
                self._log("新版超话接口没有更多页，停止翻页。")
                break

            if page_limit is not None and page >= page_limit:
                warning = f"已翻到最大页数 {page_limit}，接口仍有下一页；本次发现范围未确认完整，可提高最大页数继续抓取。"
                self.warnings.append(warning)
                self._log(warning)
                break

            # Measure the configured interval between page starts, including
            # time already spent waiting for and parsing the current response.
            self._wait(config.pause_seconds - (time.monotonic() - page_started))

        fresh_primary_count = len(all_posts)
        secondary_count = 0
        if use_chaohua_api:
            try:
                secondary_posts = self._collect_secondary_chaohua_posts(
                    topic_id=topic_id,
                    config=config,
                    window_start=window_start,
                    window_end=window_end,
                    carryover_hours=carryover_hours,
                    seen_post_keys=seen_post_keys,
                    page_limit=page_limit,
                )
                all_posts.extend(secondary_posts)
                secondary_count = len(secondary_posts)
                self._log(f"推荐补充流新增 {secondary_count} 条窗口内帖子。")
            except JobCancelled:
                raise
            except Exception as err:
                warning = f"推荐补充流抓取失败，已保留最新流结果：{type(err).__name__}: {err}"
                self.warnings.append(warning)
                self._log(f"注意：{warning}")

        fresh_total = len(all_posts)
        archive_added = 0
        if self.post_archive_reader:
            try:
                archived_posts = self.post_archive_reader(topic_id)
                for post in archived_posts:
                    if not isinstance(post, dict):
                        continue
                    post_dt = parse_publish_datetime(str(post.get("publish_time") or ""))
                    bucket_dt = _apply_carryover_bucket(post_dt, carryover_hours)
                    if bucket_dt is None or not (window_start <= bucket_dt < window_end):
                        continue
                    post_keys = post_identity_keys(post)
                    if post_keys and post_keys.intersection(seen_post_keys):
                        continue
                    seen_post_keys.update(post_keys)
                    all_posts.append(post)
                    archive_added += 1
                if archive_added:
                    self._log(f"本地帖子归档补回 {archive_added} 条本次在线接口未返回的窗口内帖子。")
            except Exception as err:
                warning = f"本地帖子归档读取失败：{type(err).__name__}: {err}"
                self.warnings.append(warning)
                self._log(f"注意：{warning}")

        if archive_added and fresh_total < max(20, int(len(all_posts) * 0.65)):
            warning = (
                f"本次在线接口仅返回 {fresh_total} 条，归档补回 {archive_added} 条；"
                "微博时间流存在明显轮换，最终结果已使用在线数据与本地归档的并集。"
            )
            self.warnings.append(warning)
            self._log(f"注意：{warning}")

        if not all_posts:
            if use_fixed_window:
                raise CrawlError(
                    "未抓到该固定窗口内帖子。可能是 Cookie 失效，或该时段无数据。"
                )
            raise CrawlError(
                f"未抓到近 {config.days_window} 天帖子。可能是 Cookie 失效，或超话近 {config.days_window} 天无数据。"
            )

        deduped_posts = deduplicate_posts(all_posts)
        if len(deduped_posts) != len(all_posts):
            self._log(f"最终去重：移除 {len(all_posts) - len(deduped_posts)} 条重复帖子。")
        all_posts = deduped_posts

        if self.post_archive_writer:
            try:
                archive_result = self.post_archive_writer(
                    topic_id,
                    all_posts,
                    {
                        "report_mode": self.report_mode,
                        "window_start": window_start.strftime("%Y-%m-%d %H:%M:%S"),
                        "window_end": window_end.strftime("%Y-%m-%d %H:%M:%S"),
                        "latest_flow_count": fresh_primary_count,
                        "recommend_added_count": secondary_count,
                        "fresh_total_count": fresh_total,
                        "archive_recovered_count": archive_added,
                        "activity_tag_search_count": 0,
                        "combined_count": len(all_posts),
                    },
                )
                if isinstance(archive_result, dict):
                    self._log(
                        "帖子归档已更新："
                        f"累计 {int(archive_result.get('after', 0) or 0)} 条，"
                        f"本次新增 {int(archive_result.get('added', 0) or 0)} 条。"
                    )
            except Exception as err:
                warning = f"本地帖子归档写入失败：{type(err).__name__}: {err}"
                self.warnings.append(warning)
                self._log(f"注意：{warning}")

        self._emit_stage_cache("posts_raw", all_posts)
        return self.complete_period(all_posts, config)

    def record_text_coverage(self, all_posts):
        incomplete_text = [p for p in all_posts if p.get("full_text_status") == "partial"]
        self._emit_stage_cache("text_coverage", [
            {k: p.get(k) for k in ("post_id", "post_url", "full_text_status", "full_text_source", "full_text_errors")}
            for p in all_posts if p.get("full_text_status")])
        if incomplete_text:
            warning = f"{len(incomplete_text)} 条疑似长文未能确认补全，已保留最长实抓正文；详情见 cache/text_coverage.json。"
            self.warnings.append(warning)
            self._log(warning)

    def complete_period(self, all_posts, config, *, hydrated=False):
        self._progress("hydrate", 0, 0, "补全帖子正文（包含疑似截断内容）...")
        if not hydrated:
            self.hydrate_full_text_posts(all_posts, max_workers=config.text_workers)
        self.record_text_coverage(all_posts)
        self._emit_stage_cache("posts_hydrated", all_posts)

        self._progress("score", 0, 0, "开始计算评分（包含评论结构估算与时间权重）...")
        self.enrich_score_fields(all_posts, config)

        return self.finalize_scores(all_posts, config)

    def finalize_scores(self, all_posts, config, *, check_candidates=True):
        self._log("自动校准时间权重（目标拟合度 90%~93%）...")
        self._recalibrate_time_weight(all_posts, config)
        for _ in range(2):
            if not check_candidates or not self._ensure_candidate_comment_analysis(all_posts, config):
                break
            self._recalibrate_time_weight(all_posts, config)
        self._validate_comment_analysis_health(all_posts)

        all_posts.sort(key=lambda x: float(x.get("score", 0.0)), reverse=True)
        self._emit_stage_cache("posts_scored", all_posts)
        return all_posts

    def _observe_topic_levels(self, posts: Iterable[dict[str, Any]]) -> None:
        for post in posts:
            author_id = str(post.get("author_id") or "").strip()
            try:
                level = int(post.get("super_topic_level"))
            except (TypeError, ValueError):
                continue
            if not author_id or level < 0:
                continue
            source = str(post.get("super_topic_level_source") or "super_topic_feed")
            current = self._topic_level_by_author.get(author_id)
            if current is None or level > current[0]:
                self._topic_level_by_author[author_id] = (level, source)

    def _enrich_activity_author_levels(
        self,
        posts: list[dict[str, Any]],
        topic_id: str,
        config: CrawlConfig,
    ) -> None:
        self._observe_topic_levels(posts)
        author_ids = sorted({str(post.get("author_id") or "").strip() for post in posts if str(post.get("author_id") or "").strip()})
        missing = [author_id for author_id in author_ids if author_id not in self._topic_level_by_author]
        if missing:
            worker_count = _bounded_worker_count(min(config.text_workers, 4), len(missing))
            self._log(f"补查参赛作者超话等级：{len(missing)} 人，{worker_count} 个线程。")
            with ThreadPoolExecutor(max_workers=worker_count, thread_name_prefix="activity-level") as executor:
                futures = {
                    executor.submit(self._fetch_author_topic_level, author_id, topic_id): author_id
                    for author_id in missing
                }
                for completed, future in enumerate(as_completed(futures), start=1):
                    author_id = futures[future]
                    try:
                        level, source = future.result()
                    except Exception as err:
                        level, source = None, f"error:{type(err).__name__}"
                    if level is not None:
                        self._topic_level_by_author[author_id] = (level, source)
                    if completed == len(missing) or completed % 10 == 0:
                        self._log(f"作者等级补查进度 {completed}/{len(missing)}")

        unknown = 0
        fetched_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        for post in posts:
            author_id = str(post.get("author_id") or "").strip()
            found = self._topic_level_by_author.get(author_id)
            if found:
                post["super_topic_level"] = found[0]
                post["super_topic_level_source"] = found[1]
                post["super_topic_level_status"] = "fetched"
                post["super_topic_level_fetched_at"] = fetched_at
            else:
                unknown += 1
                post["super_topic_level"] = ""
                post["super_topic_level_source"] = ""
                post["super_topic_level_status"] = "需人工核验（微博未返回该作者的超话等级卡片）"
                post["super_topic_level_fetched_at"] = fetched_at
        if unknown:
            unknown_authors = len(
                {
                    str(post.get("author_id") or post.get("user_name") or "")
                    for post in posts
                    if not post.get("super_topic_level_status") == "fetched"
                }
            )
            warning = f"{unknown_authors} 位参赛作者的超话等级接口不可见，复核表已明确标记，不能自动认定为新人。"
            self.warnings.append(warning)
            self._log(f"注意：{warning}")

    def _fetch_author_topic_level(self, author_id: str, topic_id: str) -> tuple[int | None, str]:
        session = self._new_session()
        try:
            for page in range(1, 6):
                resp = self._request_with_retries(
                    session,
                    "https://weibo.com/ajax/statuses/mymblog",
                    params={"uid": author_id, "page": page, "feature": 0},
                    headers={"Referer": f"https://weibo.com/u/{author_id}", "X-Requested-With": "XMLHttpRequest"},
                    timeout=20,
                    retry_label=f"作者 {author_id} 超话等级",
                    max_attempts=3,
                )
                if resp.status_code >= 400:
                    break
                payload = resp.json()
                data = payload.get("data") if isinstance(payload, dict) and isinstance(payload.get("data"), dict) else {}
                statuses = data.get("list") if isinstance(data.get("list"), list) else []
                if not statuses:
                    break
                for status in statuses:
                    if not isinstance(status, dict):
                        continue
                    own_status = {key: value for key, value in status.items() if key != "retweeted_status"}
                    level, source = extract_super_topic_level(own_status, topic_id)
                    if level is not None:
                        return level, f"profile_page_{page}:{source}"
            return None, ""
        finally:
            session.close()

    def _apply_chaohua_topic_name(self, page_data: dict[str, Any], super_topic: str) -> None:
        if self.topic_name:
            return
        self.topic_name = normalize_super_topic_name(_chaohua_extract_topic_name(page_data))
        self.report_title = build_report_title(self.topic_name, super_topic, self.report_mode)
        if self.topic_name:
            self._log(f"已识别超话名称：{self.topic_name}")

    def _fetch_super_index_page(self, super_index_url: str, page: int) -> str:
        resp = self._request_with_retries(
            self.session,
            super_index_url,
            params={"page": str(page)},
            headers={"Referer": "https://weibo.com/"},
            timeout=20,
            retry_label=f"超话页面第 {page} 页",
        )
        text = resp.text.strip()
        if "<title>Sina Visitor System</title>" in text:
            raise CrawlError("微博返回访客验证页面。请使用已登录账号 Cookie 重试。")
        if resp.status_code >= 400:
            raise CrawlError(f"加载超话页面失败，HTTP {resp.status_code}")
        return text

    def _fetch_chaohua_page(self, topic_id: str, params: dict[str, Any]) -> dict[str, Any]:
        resp = self._request_with_retries(
            self.session,
            CHAOHUA_API_URL,
            params=params,
            headers={
                "Referer": f"https://weibo.com/p/{topic_id}/super_index",
                "X-Requested-With": "XMLHttpRequest",
                "Accept": "application/json, text/plain, */*",
            },
            timeout=20,
            retry_label="新版超话接口",
        )
        text = resp.text.strip()
        if "<title>Sina Visitor System</title>" in text or "passport.weibo.com/visitor" in resp.url:
            raise CrawlError("微博返回访客验证页面。请使用已登录账号 Cookie 重试。")
        if resp.status_code >= 400:
            raise CrawlError(f"加载新版超话接口失败，HTTP {resp.status_code}")
        try:
            data = resp.json()
        except ValueError as err:
            raise CrawlError("新版超话接口返回内容不是 JSON，无法解析帖子列表。") from err
        if not isinstance(data, dict):
            raise CrawlError("新版超话接口返回格式异常，无法解析帖子列表。")
        if data.get("code") and not data.get("items"):
            raise CrawlError(f"新版超话接口返回异常：{data.get('msg') or data.get('code')}")
        return data

    def enrich_score_fields(self, posts: list[dict], config: CrawlConfig) -> None:
        rows = list(posts)
        total = len(rows)
        if not total:
            return

        score_config = prepare_score_config(config)
        comment_rows = [
            post
            for post in rows
            if int(post.get("comments", 0) or 0) > 0
            and str(post.get("post_id") or "").strip()
            and str(post.get("author_id") or "").strip()
        ]
        analysis_rows = self._select_comment_analysis_rows(comment_rows, config)
        analysis_total = len(analysis_rows)
        # A successful analysis already writes every score field. Only estimate
        # for posts without a usable comment endpoint or if the worker fails.
        pending = {id(post) for post in analysis_rows}
        for post in rows:
            if id(post) not in pending:
                self._set_estimated_score_fields(post, score_config)
        if analysis_total:
            self._log(f"评论采集覆盖全部 {analysis_total} 条有评论的帖子（包含低互动帖子）。")
        else:
            return

        worker_count = _bounded_worker_count(config.comment_workers, analysis_total)
        if worker_count == 1:
            for idx, post in enumerate(analysis_rows, start=1):
                self._progress("score", idx, analysis_total, f"评分进度 {idx}/{analysis_total}: {post.get('post_id', '-')}")
                self._enrich_score_fields(post, config, score_config=score_config)
            return

        self._log(f"评论结构与基础评分并行处理：{worker_count} 个线程。")
        process = partial(self._enrich_score_fields, config=config, score_config=score_config)
        with self._post_request_workers(worker_count, "score-enrich", process) as submit:
            futures = {submit(post): post for post in analysis_rows}
            for completed, future in enumerate(as_completed(futures), start=1):
                post = futures[future]
                try:
                    future.result()
                except JobCancelled:
                    raise
                except Exception as err:
                    self._log(
                        f"评分失败 {completed}/{analysis_total}: {post.get('post_id', '-')}, "
                        f"{type(err).__name__}: {err}"
                    )
                    self._set_estimated_score_fields(post, score_config)
                if completed == analysis_total or completed % 5 == 0:
                    self._progress("score", completed, analysis_total, f"评分进度 {completed}/{analysis_total}")

    def _select_comment_analysis_rows(self, rows: list[dict], config: CrawlConfig) -> list[dict]:
        # The commenter leaderboard covers the whole time window, not a score sample.
        return list(rows)

    def _set_estimated_score_fields(self, post: dict, config: CrawlConfig | PreparedScoreConfig) -> None:
        total_comments = int(post.get("comments", 0) or 0)
        comment_factor = max(0.5, float(config.topic_comment_factor))
        publish_dt = parse_publish_datetime(str(post.get("publish_time") or ""))
        detail = calculate_score_values(
            likes=post.get("likes"),
            comments=total_comments,
            author_replies=0,
            reposts=post.get("reposts"),
            publish_dt=publish_dt,
            config=config,
        )

        post["non_author_comments"] = total_comments
        post["author_replies"] = 0
        post["topic_comment_factor"] = comment_factor
        post["base_score"] = detail.base_score
        post["time_weight"] = detail.time_weight
        post["score"] = detail.final_score
        post["score_detail"] = detail.to_dict()
        post.setdefault("top_comment_1", "")
        post.setdefault("top_comment_2", "")
        post.setdefault("top_comment_3", "")
        post.setdefault("top_comment_count", 0)
        post.setdefault("top_comments_data", [])
        post.setdefault("all_comments_data", [])
        post.setdefault("comment_image_urls", "")
        post["comment_analysis_done"] = total_comments <= 0

    def _ensure_candidate_comment_analysis(self, posts: list[dict], config: CrawlConfig) -> bool:
        if str(config.report_mode or "").strip().lower() == ACTIVITY_REPORT_MODE:
            return False
        candidate_pool = _select_weekly_posts(posts, limit=FINAL_COMMENT_ANALYSIS_LIMIT)
        missing = [
            post
            for post in candidate_pool
            if not bool(post.get("comment_analysis_done")) and not post.get("comment_analysis_attempted")
            and int(post.get("comments", 0) or 0) > 0
            and str(post.get("post_id") or "").strip()
            and str(post.get("author_id") or "").strip()
        ]
        if not missing:
            return False

        total = len(missing)
        score_config = prepare_score_config(config)
        worker_count = _bounded_worker_count(config.comment_workers, total)
        self._log(f"补全候选热评与评论结构：{total} 条，{worker_count} 个线程。")
        if worker_count == 1:
            for idx, post in enumerate(missing, start=1):
                self._enrich_score_fields(post, config, score_config=score_config)
                if idx == total or idx % 5 == 0:
                    self._progress("score", idx, total, f"候选评论补全进度 {idx}/{total}")
            return True

        process = partial(self._enrich_score_fields, config=config, score_config=score_config)
        with self._post_request_workers(worker_count, "candidate-comments", process) as submit:
            futures = {submit(post): post for post in missing}
            for completed, future in enumerate(as_completed(futures), start=1):
                post = futures[future]
                try:
                    future.result()
                except JobCancelled:
                    raise
                except Exception as err:
                    self._log(
                        f"候选评论补全失败 {completed}/{total}: {post.get('post_id', '-')}, "
                        f"{type(err).__name__}: {err}"
                    )
                if completed == total or completed % 5 == 0:
                    self._progress("score", completed, total, f"候选评论补全进度 {completed}/{total}")
        return True

    def _enrich_score_fields(
        self,
        post: dict,
        config: CrawlConfig,
        session: requests.Session | None = None,
        score_config: PreparedScoreConfig | None = None,
    ) -> None:
        total_comments = int(post.get("comments", 0) or 0)
        author_id = str(post.get("author_id") or "")
        post_id = str(post.get("post_id") or "")
        post_url = str(post.get("post_url") or "") or f"https://weibo.com/detail/{post_id}"

        author_replies = 0
        non_author_comments = max(0, total_comments)
        top_comments: list[dict] = []
        all_comments: list[dict] = []
        analysis_ok = total_comments <= 0
        if total_comments > 0 and post_id and author_id:
            try:
                comment_analysis = self._read_comment_cache(post_id, expected_total_comments=total_comments)
                if comment_analysis is None:
                    if self._comment_auth_failed.is_set():
                        raise CommentAuthError("评论接口登录态已失效（ok=-100）")
                    comment_analysis = self._analyze_comments(
                        post_id=post_id,
                        author_id=author_id,
                        page_limit=config.comment_page_limit,
                        expected_total_comments=total_comments,
                        referer_url=post_url,
                        session=session,
                    )
                    self._write_comment_cache(post_id, comment_analysis)
                else:
                    self._log(f"已读取评论缓存：{post_id}")
                total_comments = max(total_comments, int(comment_analysis.get("declared_total") or 0))
                post["comments"] = total_comments
                author_replies = int(comment_analysis.get("author_replies", 0) or 0)
                non_author_comments = int(
                    comment_analysis.get("non_author_comments", max(0, total_comments - author_replies)) or 0
                )
                post["non_author_comments_captured"] = int(
                    comment_analysis.get("non_author_comments_captured", non_author_comments) or 0
                )
                post["unresolved_comment_count"] = int(comment_analysis.get("unresolved_comment_count", 0) or 0)
                top_comments = list(comment_analysis.get("top_comments", []) or [])
                all_comments = list(comment_analysis.get("all_comments", []) or [])
                analysis_ok = comment_analysis.get("status") == "complete"
                post["comment_status"] = comment_analysis.get("status", "partial")
                post["comment_pagination_audit"] = comment_analysis.get("pagination_audit", [])
                post["comment_errors"] = comment_analysis.get("errors", [])
                post.pop("comment_analysis_error", None)
            except JobCancelled:
                raise
            except Exception as err:
                # 评论结构接口不稳定时，不让整批任务失败
                author_replies = 0
                top_comments = []
                all_comments = []
                if isinstance(err, CommentAuthError):
                    self._comment_auth_failed.set()
                post["comment_analysis_error"] = str(err)
                self._log(f"评论结构解析失败：{post_id}，{type(err).__name__}: {err}")

        if not analysis_ok and not all_comments:
            non_author_comments = max(0, total_comments - author_replies)
        comment_factor = max(0.5, float(config.topic_comment_factor))
        publish_dt = parse_publish_datetime(str(post.get("publish_time") or ""))
        detail = calculate_score_values(
            likes=post.get("likes"),
            comments=total_comments,
            author_replies=author_replies,
            reposts=post.get("reposts"),
            publish_dt=publish_dt,
            config=score_config or config,
            non_author_override=non_author_comments,
        )

        post["non_author_comments"] = non_author_comments
        post["author_replies"] = author_replies
        post["topic_comment_factor"] = comment_factor
        post["base_score"] = detail.base_score
        post["time_weight"] = detail.time_weight
        post["score"] = detail.final_score
        post["score_detail"] = detail.to_dict()
        post["top_comment_1"] = _format_comment_for_cell(top_comments[0]) if len(top_comments) >= 1 else ""
        post["top_comment_2"] = _format_comment_for_cell(top_comments[1]) if len(top_comments) >= 2 else ""
        post["top_comment_3"] = _format_comment_for_cell(top_comments[2]) if len(top_comments) >= 3 else ""
        post["top_comment_count"] = len(top_comments)
        post["top_comments_data"] = top_comments
        post["all_comments_data"] = all_comments
        post["comment_image_urls"] = " | ".join(_collect_top_comment_image_urls(top_comments))
        post["comment_analysis_attempted"] = True
        post["comment_analysis_done"] = analysis_ok

    def _read_comment_cache(self, post_id: str, expected_total_comments: int = 0) -> dict | None:
        if not self.comment_cache_reader:
            return None
        def accept(data):
            return reusable(data, expected_total_comments, post_id, self._log)

        try:
            reader = self.comment_cache_reader
            store = getattr(reader, "__self__", None)
            if isinstance(store, CacheStore) and reader == store.read_comment_cache:
                return reader(post_id, accept=accept)
            data = reader(post_id)
        except JobCancelled:
            raise
        except Exception as err:
            self._log(f"评论缓存无效，重新请求：{post_id}，{type(err).__name__}: {err}")
            return None
        return data if accept(data) else None

    def _collect_secondary_chaohua_posts(
        self,
        topic_id: str,
        config: CrawlConfig,
        window_start: datetime,
        window_end: datetime,
        carryover_hours: int,
        seen_post_keys: set[str],
        page_limit: int | None,
    ) -> list[dict]:
        """Collect a second, independently curated feed and union it with the latest flow."""
        self._log("开始抓取推荐补充流，用于补齐微博最新流的轮换缺口。")
        params: dict[str, Any] | None = _chaohua_initial_params(topic_id, flow="recommend")
        rows: list[dict] = []
        no_new_streak = 0
        flow_seen_keys: set[str] = set()
        page = 0
        while params:
            page += 1
            if page_limit is not None and page > page_limit:
                warning = f"推荐补充流达到最大页数 {page_limit}，接口仍有下一页；发现范围未确认完整。"
                self.warnings.append(warning)
                self._log(warning)
                break
            percent = min(96.0, 60 + (page if page_limit is None else page * 36 / page_limit))
            self._progress("crawl", page, page_limit or 0, f"推荐补充流第 {page} 页...", percent)
            page_started = time.monotonic()
            payload = self._timed_page(
                "推荐补充流", page, self._fetch_chaohua_page, topic_id, params,
                total=page_limit or 0, percent=percent,
            )
            self._apply_chaohua_topic_name(payload, config.super_topic)
            page_posts = _chaohua_parse_posts_from_json(payload)
            if not page_posts:
                self._log("推荐补充流本页没有帖子数据，停止翻页。")
                break
            self._observe_topic_levels(page_posts)

            page_recent = 0
            page_kept = 0
            flow_fresh = 0
            for post in page_posts:
                post_dt = parse_publish_datetime(str(post.get("publish_time") or ""))
                bucket_dt = _apply_carryover_bucket(post_dt, carryover_hours)
                if bucket_dt is None or not (window_start <= bucket_dt < window_end):
                    continue
                page_recent += 1
                post_keys = post_identity_keys(post)
                # Overlap with the primary feed says nothing about whether
                # this independent feed has reached the end of its window.
                if post_keys and not post_keys.intersection(flow_seen_keys):
                    flow_fresh += 1
                    flow_seen_keys.update(post_keys)
                if post_keys and post_keys.intersection(seen_post_keys):
                    continue
                seen_post_keys.update(post_keys)
                rows.append(post)
                page_kept += 1

            self._log(
                f"推荐补充流第 {page} 页读取 {len(page_posts)} 条，"
                f"窗口内命中 {page_recent} 条，新增 {page_kept} 条。"
            )
            no_new_streak = no_new_streak + 1 if flow_fresh == 0 else 0
            if page >= SECONDARY_FLOW_MIN_PAGES and no_new_streak >= LATEST_FLOW_NO_WINDOW_PAGE_LIMIT:
                self._log("推荐补充流已连续5页没有窗口内新增帖子，停止翻页。")
                break

            params = _chaohua_next_params(topic_id, payload, flow="recommend")
            if not params:
                self._log("推荐补充流没有更多页，停止翻页。")
                break
            self._wait(config.pause_seconds - (time.monotonic() - page_started))
        return rows

    def _write_comment_cache(self, post_id: str, data: dict) -> None:
        if not self.comment_cache_writer:
            return
        try:
            self.comment_cache_writer(post_id, data)
        except JobCancelled:
            raise
        except Exception as err:
            self._log(f"评论缓存写入失败：{post_id}，{type(err).__name__}: {err}")

    def _fetch_comment_page(
        self,
        http: requests.Session,
        post_id: str,
        author_id: str,
        max_id: str,
        preferred_flow: str | None,
        referer_url: str,
    ) -> tuple[dict | None, str | None, str]:
        flow_candidates = [preferred_flow] if preferred_flow is not None else ["1", "0", ""]
        for flow in ("1", "0", ""):
            if flow not in flow_candidates:
                flow_candidates.append(flow)

        last_error = ""
        for flow in flow_candidates:
            payload, error = self._fetch_comment_page_for_flow(
                http=http,
                object_id=post_id,
                author_id=author_id,
                max_id=max_id,
                flow=flow,
                referer_url=referer_url,
                is_reply=False,
            )
            if payload is not None:
                data = _extract_comment_roots(payload)
                if data or max_id != "0":
                    return payload, flow or None, ""
                last_error = f"评论 data 为空(flow={flow or 'none'})"
            else:
                last_error = error

        return None, preferred_flow, last_error

    def _fetch_comment_page_for_flow(
        self,
        http: requests.Session,
        object_id: str,
        author_id: str,
        max_id: str,
        flow: str,
        referer_url: str,
        is_reply: bool,
    ) -> tuple[dict | None, str]:
        params = {
            "id": object_id,
            "uid": author_id,
            "is_reload": "1" if max_id == "0" else "0",
            "is_show_bulletin": "2",
            "is_mix": "1" if is_reply else "0",
            "fetch_level": "1" if is_reply else "0",
            "locale": "zh-CN",
            "count": "20",
        }
        if flow and not is_reply:
            params["flow"] = flow
        if max_id != "0":
            params["max_id"] = max_id

        try:
            resp = self._request_with_retries(
                http,
                COMMENTS_API_URL,
                params=params,
                headers={
                    "Referer": referer_url or f"https://weibo.com/detail/{object_id}",
                    "Origin": "https://weibo.com",
                    "X-Requested-With": "XMLHttpRequest",
                    "Accept": "application/json, text/plain, */*",
                },
                timeout=20,
                retry_label=f"{'楼中楼' if is_reply else '评论'}接口 {object_id}",
                max_attempts=3,
            )
        except JobCancelled:
            raise
        except Exception as err:
            return None, f"请求异常 {type(err).__name__}: {err}"
        if resp.status_code >= 400:
            return None, f"HTTP {resp.status_code}"
        try:
            payload = resp.json()
        except Exception as err:
            return None, f"JSON 解析失败 {type(err).__name__}: {err}"
        if not isinstance(payload, dict):
            return None, "返回不是 JSON 对象"
        try:
            status = int(payload.get("ok") or 0)
        except (TypeError, ValueError):
            return None, "评论接口返回的 ok 字段无效"
        if status == -100:
            raise CommentAuthError("评论接口返回 ok=-100，Cookie 登录态失效或触发访问限制")
        if status != 1:
            return None, f"ok={payload.get('ok')}"
        return payload, ""

    def _validate_comment_analysis_health(self, posts: list[dict]) -> None:
        rows = [
            post
            for post in posts
            if int(post.get("comments", 0) or 0) > 0
            and str(post.get("post_id") or "").strip()
            and str(post.get("author_id") or "").strip()
        ]
        if not rows:
            return
        analyzed = [post for post in rows if post.get("all_comments_data") or post.get("comment_analysis_done")]
        failed = [post for post in rows if str(post.get("comment_analysis_error") or "").strip()]
        self._emit_stage_cache("comment_coverage", [
            {"post_id": p.get("post_id"), "declared_total": p.get("comments", 0),
             "captured_count": len(p.get("all_comments_data") or []),
             "status": p.get("comment_status", "not_collected"),
             "unresolved_comment_count": p.get("unresolved_comment_count"),
             "errors": p.get("comment_errors") or ([p["comment_analysis_error"]] if p.get("comment_analysis_error") else []),
             "pagination_audit": p.get("comment_pagination_audit", [])} for p in rows])
        if self._comment_auth_failed.is_set():
            raise CrawlError(
                "评论接口返回 ok=-100，当前 Cookie 的评论访问登录态已失效或触发限制。"
                "请重新从已登录浏览器读取 Cookie 后再运行。"
            )
        affected = sum(has_comment_414(post) for post in rows)
        if affected:
            warning = f"{affected} 条帖子采集评论时遇到 HTTP 414，未取得的评论可在历史任务中补抓。"
            self.warnings.append(warning)
            self._log(warning)
        if not analyzed and failed:
            raise CrawlError(
                "本次评论分析全部失败，已停止生成空评论榜。"
                + ("评论接口返回 HTTP 414，请稍后从本次任务缓存继续。" if affected else
                   "请检查 Cookie 后重试，帖子抓取缓存仍保留在本次运行目录中。")
            )
        if failed:
            warning = f"{len(failed)} 条帖子的评论未能采集，评论榜只统计已取得的评论，详见 cache/comment_coverage.json。"
            self.warnings.append(warning)
            self._log(f"注意：{warning}")
        declared = sum(int(post.get("comments", 0) or 0) for post in rows)
        captured = sum(len(post.get("all_comments_data") or []) for post in analyzed)
        partial = sum(p.get("comment_status") == "partial" for p in rows)
        if partial:
            warning = f"{partial} 条帖子的评论有数量差额或翻页缺口，详见 cache/comment_coverage.json；下次运行会重新请求这些不完整缓存。"
            self.warnings.append(warning)
            self._log(warning)
        if declared > 0:
            coverage = min(1.0, captured / declared)
            self._log(f"评论抓取覆盖率：{captured}/{declared}（{coverage * 100:.1f}%）。")
            if coverage < 0.90:
                warning = (
                    f"评论抓取覆盖率仅 {coverage * 100:.1f}%（{captured}/{declared}），"
                    "评论榜可能仍受删除评论或微博接口不可见回复影响。"
                )
                self.warnings.append(warning)
                self._log(f"注意：{warning}")

    def _recalibrate_time_weight(self, posts: list[dict], config: CrawlConfig) -> None:
        recalibrate(posts, config, self._log)

    def _analyze_comments(
        self,
        post_id: str,
        author_id: str,
        page_limit: int,
        expected_total_comments: int = 0,
        referer_url: str = "",
        session: requests.Session | None = None,
    ) -> dict:
        http = session or self.session
        comment_candidates: dict[str, dict[str, Any]] = {}
        root_meta: dict[str, dict[str, Any]] = {}
        reply_ids_by_root: dict[str, set[str]] = {}
        flows_used: list[str] = []
        errors: list[str] = []

        def add_comment(comment: dict[str, Any], root_id: str = "", is_reply: bool = False) -> None:
            candidate = _comment_candidate_from_api(comment)
            comment_id = str(comment.get("idstr") or comment.get("id") or "").strip()
            identity = comment_id or _comment_fallback_identity(candidate, root_id)
            if not identity:
                return
            candidate["comment_id"] = comment_id
            candidate["root_id"] = root_id
            candidate["is_reply"] = is_reply
            existing = comment_candidates.get(identity)
            if existing is None or int(candidate.get("like_counts", 0) or 0) > int(existing.get("like_counts", 0) or 0):
                comment_candidates[identity] = candidate
            if is_reply and root_id:
                reply_ids_by_root.setdefault(root_id, set()).add(identity)

        def consume_roots(roots: list[dict[str, Any]]) -> None:
            for root in roots:
                root_id = str(root.get("idstr") or root.get("id") or root.get("rootid") or "").strip()
                add_comment(root)
                if not root_id:
                    continue
                replies = root.get("comments") or root.get("comment_list") or []
                replies = replies if isinstance(replies, list) else []
                total_replies = _to_non_negative_int(root.get("total_number") or root.get("total") or len(replies))
                current = root_meta.setdefault(root_id, {"total_replies": 0})
                current["total_replies"] = max(int(current.get("total_replies", 0) or 0), total_replies, len(replies))
                for reply in replies:
                    if isinstance(reply, dict):
                        add_comment(reply, root_id=str(reply.get("rootid") or root_id), is_reply=True)

        pagination_audit: list[dict] = []

        def collect_pages(object_id, flow, reply=False):
            nonlocal expected_total_comments
            cursor, seen, any_payload = "0", set(), False
            # Zero means follow the real cursor; the guard only handles abnormal loops.
            limit = max(1, page_limit) if page_limit else 300
            stop, pages = "page_limit", 0
            for pages in range(1, limit + 1):
                self._check_cancelled()
                payload, error = self._fetch_comment_page_for_flow(
                    http=http, object_id=object_id, author_id=author_id, max_id=cursor,
                    flow=flow, referer_url=referer_url or f"https://weibo.com/detail/{post_id}", is_reply=reply)
                if payload is None:
                    errors.append(f"{object_id}/{flow}: {error or 'request_failed'}")
                    stop = "request_failed"
                    break
                any_payload = True
                items = _extract_comment_roots(payload)
                if reply:
                    for row in items:
                        add_comment(row, root_id=object_id, is_reply=True)
                else:
                    expected_total_comments = max(expected_total_comments, _to_non_negative_int(payload.get("total_number")))
                    consume_roots(items)
                nxt = _comment_next_max_id(payload)
                if nxt in {"0", "-1"}:
                    stop = "cursor_exhausted"
                    break
                if nxt == cursor or nxt in seen:
                    stop = "cursor_loop"
                    errors.append(f"{object_id}/{flow}: cursor_loop")
                    break
                seen.add(cursor)
                cursor = nxt
                # Empty pages with an advancing cursor are not the end.
            if stop == "page_limit":
                errors.append(f"{object_id}/{flow}: page_limit={limit}")
            pagination_audit.append(dict(object_id=object_id, flow=flow, is_reply=reply, pages=pages, stop=stop))
            if any_payload and not reply and (flow or "none") not in flows_used:
                flows_used.append(flow or "none")
            return any_payload

        def collect_root_flow(flow):
            return collect_pages(post_id, flow)

        def missing_replies():
            return {rid: int(meta["total_replies"]) - len(reply_ids_by_root.get(rid, set()))
                    for rid, meta in root_meta.items()
                    if int(meta["total_replies"]) > len(reply_ids_by_root.get(rid, set()))}

        def collect_missing_replies():
            for root_id in missing_replies():
                collect_pages(root_id, "", reply=True)

        # flow=1 is the chronological/full stream in current Weibo responses.
        # Fill hidden replies first; only query the hot stream when the declared
        # total is still not covered, then union everything by comment ID.
        collect_root_flow("1")
        collect_missing_replies()
        if expected_total_comments <= 0 or len(comment_candidates) < expected_total_comments or missing_replies() or errors:
            collect_root_flow("0")
            collect_missing_replies()
        if len(comment_candidates) < expected_total_comments or missing_replies():
            collect_root_flow("")
            collect_missing_replies()

        rows = list(comment_candidates.values())
        if expected_total_comments > 0 and not rows:
            raise RuntimeError("；".join(errors) or "评论接口未返回可解析评论")

        root_reply_counts: dict[str, int] = {}
        captured_non_author_comments = 0
        for candidate in rows:
            if str(candidate.get("user_id") or "") != author_id:
                captured_non_author_comments += 1
            if not bool(candidate.get("is_reply")):
                continue
            if str(candidate.get("user_id") or "") != author_id:
                continue
            root_id = str(candidate.get("root_id") or "")
            root_reply_counts[root_id] = min(root_reply_counts.get(root_id, 0) + 1, 3)

        top_comments = heapq.nlargest(
            3,
            rows,
            key=lambda x: (int(x.get("like_counts", 0) or 0), str(x.get("created_at", ""))),
        )

        unresolved_comments = max(0, int(expected_total_comments or 0) - len(rows))
        captured_count = len(rows)
        observed_non_author_ratio = captured_non_author_comments / captured_count if captured_count else 0.0
        estimated_non_author_comments = captured_non_author_comments + int(round(unresolved_comments * observed_non_author_ratio))
        return {
            "schema_version": COMMENT_CACHE_SCHEMA_VERSION,
            "status": "partial" if unresolved_comments or missing_replies() or errors else "complete",
            "fetched_at": datetime.now().isoformat(timespec="seconds"),
            "errors": errors,
            "pagination_audit": pagination_audit,
            "missing_reply_roots": missing_replies(),
            "declared_total": max(0, int(expected_total_comments or 0)),
            "captured_count": len(rows),
            "coverage": round(min(1.0, len(rows) / expected_total_comments), 4) if expected_total_comments > 0 else 1.0,
            "flows_used": flows_used,
            "author_replies": sum(root_reply_counts.values()),
            "author_comment_count": sum(1 for item in rows if str(item.get("user_id") or "") == author_id),
            "non_author_comments_captured": captured_non_author_comments,
            "non_author_comments": estimated_non_author_comments,
            "unresolved_comment_count": max(unresolved_comments, sum(missing_replies().values())),
            "top_comments": top_comments,
            "all_comments": rows,
        }

    def hydrate_full_text_posts(self, posts: list[dict], max_workers: int | None = None, *, force=False) -> None:
        all_rows = list(posts)
        for post in all_rows:
            post["content"] = clean_post_text(str(post.get("content") or ""), str(post.get("raw_content") or ""))
        rows = [post for post in all_rows if force or _needs_full_text_hydration(post)]
        total = len(rows)
        skipped = len(all_rows) - total
        if skipped > 0:
            self._log(f"正文校正筛选：{total}/{len(all_rows)} 条需要网络补全，跳过 {skipped} 条完整正文。")
        if not total:
            self._log("正文校正：未发现疑似截断正文，跳过网络补全。")
            return

        worker_count = _bounded_worker_count(max_workers or 6, total)
        if worker_count == 1:
            for idx, post in enumerate(rows, start=1):
                post_id = str(post.get("post_id") or "")
                self._progress("hydrate", idx, total, f"正文校正 {idx}/{total}: {post_id or '-'}")
                self._hydrate_one_post(post)
            return

        self._log(f"正文校正并行处理：{worker_count} 个线程。")
        with self._post_request_workers(worker_count, "text-hydrate", self._hydrate_one_post) as submit:
            futures = {submit(post): post for post in rows}
            for completed, future in enumerate(as_completed(futures), start=1):
                post = futures[future]
                try:
                    future.result()
                except JobCancelled:
                    raise
                except Exception as err:
                    self._log(
                        f"正文校正失败 {completed}/{total}: {post.get('post_id', '-')}, "
                        f"{type(err).__name__}: {err}"
                    )
                if completed == total or completed % 5 == 0:
                    self._progress("hydrate", completed, total, f"正文校正进度 {completed}/{total}")

    def _hydrate_one_post(self, post: dict, session: requests.Session | None = None) -> None:
        content = str(post.get("content") or "")
        post_id = str(post.get("post_id") or "")
        if not post_id and not str(post.get("post_url") or "").strip():
            return
        full_text, extra_image_urls = self._fetch_post_full_text(post, session=session)
        cleaned_old = _strip_specific_topic_tags(_remove_expand_hint(_clean_text(content)))
        report_old = _strip_specific_topic_tags_preserve(_remove_expand_hint_preserve(content))
        cleaned_new = _strip_specific_topic_tags(_remove_expand_hint(_clean_text(full_text)))
        report_new = _strip_specific_topic_tags_preserve(_remove_expand_hint_preserve(full_text))
        if _should_replace_content(cleaned_old, cleaned_new) or (post.get("full_text_status") == "complete" and cleaned_new):
            post["content"] = report_new or cleaned_new
        else:
            post["content"] = report_old or cleaned_old
        if post.get("full_text_status") == "complete":
            post["raw_content"] = full_text
        if extra_image_urls:
            merged = _dedup_keep_order(
                _split_multi_urls(str(post.get("original_image_urls") or ""), sep="|") + extra_image_urls
            )
            post["original_image_urls"] = " | ".join(merged)
            post["image_count"] = len(merged)
        sanitize_still_media(post)

    def _fetch_post_full_text(
        self, post: dict, session: requests.Session | None = None, *, detail_data: dict | None = None,
    ) -> tuple[str, list[str]]:
        http = session or self.session
        post_id = str(post.get("post_id") or "")
        post_url = str(post.get("post_url") or "")
        referer = post_url or f"https://weibo.com/detail/{post_id}"
        full_text = str(post.get("raw_content") or post.get("content") or "")
        image_urls: list[str] = []
        errors: list[str] = []
        confirmed = False
        long_flag = bool(post.get("is_long_text"))
        source = "feed"

        def plain(value):
            return clean_post_text(str(value or ""), str(post.get("raw_content") or ""))

        full_text = max((full_text, str(post.get("content") or "")), key=lambda value: len(plain(value)))

        def consider(text, origin, authoritative=False):
            nonlocal full_text, source, confirmed
            text = str(text or "").strip()
            old, new = plain(full_text), plain(text)
            if text and (not old or len(new) >= len(_remove_expand_hint_preserve(old))):
                full_text, source = text, origin
                if authoritative:
                    confirmed = True

        def get_json(url, label):
            try:
                response = self._request_with_retries(http, url, params={"id": post_id},
                    headers={"Referer": referer, "Origin": "https://weibo.com"},
                    timeout=20, max_attempts=2, retry_label=label)
                if response.status_code != 200:
                    errors.append(f"{label}: HTTP {response.status_code}")
                    return {}
                data = response.json()
                return data if isinstance(data, dict) else {}
            except JobCancelled:
                raise
            except Exception as err:
                errors.append(f"{label}: {type(err).__name__}")
                return {}

        def body(data):
            raw = data.get("longTextContent_raw") or data.get("text_raw")
            return str(raw) if raw else _html_to_text_preserve(str(data.get("longTextContent") or data.get("text") or ""))

        if post_id:
            detail = detail_data if detail_data is not None else get_json("https://weibo.com/ajax/statuses/show", "正文详情")
            if str(detail.get("idstr") or detail.get("id") or detail.get("mid") or "") == post_id:
                post.update(media_fields(detail))
                long_flag = long_flag or bool(detail.get("isLongText"))
                text = body(detail)
                consider(text, "desktop_detail", not long_flag and not _looks_truncated_text(text))
                image_urls.extend(post["attached_image_urls"])
            if not confirmed or long_flag:
                payload = get_json("https://weibo.com/ajax/statuses/longtext", "桌面长文")
                data = payload.get("data") if isinstance(payload.get("data"), dict) else payload
                consider(body(data), "desktop_longtext", True)
                image_urls.extend(_extract_status_image_urls(data))
            if not confirmed:
                payload = get_json("https://m.weibo.cn/statuses/extend", "移动长文")
                data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
                consider(body(data), "mobile_longtext", True)
                image_urls.extend(_extract_status_image_urls(data))

        if not confirmed and post_url:
            self._check_cancelled()
            try:
                page = http.get(post_url, headers={"Referer": "https://weibo.com/"}, timeout=20)
                if page.status_code == 200:
                    parsed = parse_posts_from_html(extract_feed_html_from_page(page.text))
                    # Never replace the post with the first unrelated/reposted card.
                    matched = next((x for x in parsed if str(x.get("post_id")) == post_id), None)
                    if matched:
                        consider(matched.get("raw_content") or matched.get("content"), "html_detail",
                                 not matched.get("is_long_text"))
                        image_urls.extend(_split_multi_urls(str(matched.get("original_image_urls") or ""), sep="|"))
            except JobCancelled:
                raise
            except Exception as err:
                errors.append(f"HTML详情: {type(err).__name__}")
        post.update(full_text_status="complete" if confirmed else "partial", full_text_source=source,
                    full_text_errors=errors)
        return _remove_expand_hint_preserve(full_text), _dedup_keep_order(image_urls)


def parse_super_topic_id(input_text: str) -> str | None:
    return _parse_super_topic_id(input_text)


def build_report_title(
    topic_name: str | None = None,
    super_topic: str | None = None,
    report_mode: str = "weekly",
) -> str:
    return _topic_build_report_title(topic_name, super_topic, report_mode)


def normalize_super_topic_name(value: str) -> str:
    return _topic_normalize_super_topic_name(value)


def extract_super_topic_name(page_html: str, fallback: str | None = None) -> str:
    return _topic_extract_super_topic_name(page_html, fallback)


def extract_feed_html_from_page(page_html: str) -> str:
    try:
        return _html_extract_feed_html_from_page(page_html)
    except ValueError as err:
        raise CrawlError(str(err)) from err


def parse_fm_view_objects(page_html: str) -> list[dict]:
    return _html_parse_fm_view_objects(page_html)


def _skip_space(text: str, start: int) -> int:
    i = start
    while i < len(text) and text[i] in (" ", "\n", "\r", "\t"):
        i += 1
    return i


def _find_json_object_end(text: str, obj_start: int) -> int:
    depth = 0
    in_string = False
    escaped = False
    for i, ch in enumerate(text[obj_start:], start=obj_start):
        if in_string:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_string = False
            continue
        if ch == '"':
            in_string = True
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return i
    return -1


def parse_posts_from_html(html: str) -> list[dict]:
    return _html_parse_posts_from_html(html)


def _extract_full_text_from_detail_html(page_html: str) -> str:
    try:
        soup = BeautifulSoup(page_html, "lxml")
    except Exception:
        soup = BeautifulSoup(page_html, "html.parser")
    selectors = [
        "div[node-type='feed_list_content_full']",
        "p[node-type='feed_list_content_full']",
        "div.WB_text",
        "p.WB_text",
    ]
    texts: list[str] = []
    for selector in selectors:
        for node in soup.select(selector):
            if _html_is_inside_forwarded_content(node):
                continue
            text = _clean_text_preserve(node.get_text("\n", strip=True))
            if text and "微博社区公约" not in text:
                texts.append(text)
    if not texts:
        return ""
    return max(texts, key=len)


def _extract_text_raw_from_page_blob(page_html: str) -> str:
    # 兜底：从详情页脚本中的 JSON 片段尝试抓 text_raw，避免“展开全文”残留。
    m = re.search(r'"text_raw"\s*:\s*"((?:\\.|[^"\\])*)"', page_html)
    if not m:
        return ""
    raw = m.group(1)
    try:
        decoded = json.loads(f"\"{raw}\"")
    except Exception:
        return ""
    return _html_to_text_preserve(str(decoded or ""))


def parse_publish_datetime(text: str) -> datetime | None:
    return parse_weibo_time(text)


def _parse_publish_datetime_with_format(raw: str, fmt: str) -> datetime | None:
    try:
        return datetime.strptime(raw, fmt)
    except ValueError:
        return None


def _apply_carryover_bucket(publish_dt: datetime | None, carryover_hours: int) -> datetime | None:
    """把截止前若干小时的帖子顺延到下一期（通过归档时间平移实现）。"""
    if publish_dt is None:
        return None
    hours = max(0, int(carryover_hours or 0))
    if hours <= 0:
        return publish_dt
    return publish_dt + timedelta(hours=hours)


def _bounded_worker_count(requested: int | None, total: int) -> int:
    if total <= 0:
        return 1
    try:
        desired = int(requested or 1)
    except (TypeError, ValueError):
        desired = 1
    return max(1, min(desired, total, 12))


def _calc_time_weight(
    publish_dt: datetime | None,
    now: datetime,
    window_start: datetime | None = None,
    strength: float = 0.06,
) -> float:
    """轻量时间权重：strength 越大，时间偏置越强。"""
    return _time_weight_from_age_ratio(_time_age_ratio(publish_dt, now, window_start), strength)


def _should_replace_content(old_text: str, new_text: str) -> bool:
    if not new_text:
        return False
    if not old_text:
        return True
    if old_text == new_text:
        return False
    if _looks_truncated_text(old_text) and len(new_text) >= len(_remove_expand_hint(old_text)):
        return True
    # 新内容明显更完整时替换
    if len(new_text) >= len(old_text) + 18:
        return True
    # 旧内容疑似截断，且新内容稍长时替换
    return _looks_truncated_text(old_text) and len(new_text) >= len(old_text) + 6


def _looks_truncated_text(text: str) -> bool:
    raw = _clean_text(text)
    if not raw:
        return False
    if "展开全文" in raw or "展开原文" in raw:
        return True
    if raw.endswith(("...", "…", "⋯")):
        return True
    # 超长但以半截字符结尾，通常是列表页截断文本
    return len(raw) >= 140 and not re.search(r"[。！？!?；;）)\]】”\"]$", raw)


def _needs_full_text_hydration(post: dict) -> bool:
    if post.get("has_video") and post.get("image_media_version") != MEDIA_VERSION:
        return True
    content = str(post.get("content") or "")
    cleaned = _clean_text(content)
    if post.get("is_long_text") or len(cleaned) >= 140 or _looks_truncated_text(cleaned):
        return True
    if "展开全文" in content or "展开原文" in content:
        return True
    declared = int(post.get("text_length") or 0)
    if cleaned and declared <= len(cleaned):
        return False
    # The feed includes topic tags in textLength. Only discount a difference
    # fully explained by those tags, never a long, truncated or missing source.
    raw = str(post.get("raw_content") or "")
    original = _clean_text(raw)
    if not original or len(original) >= 140 or declared > len(original) or _looks_truncated_text(original):
        return True
    return clean_topic_tags(raw) != cleaned


def _remove_expand_hint(text: str) -> str:
    raw = _clean_text(text)
    if not raw:
        return ""
    raw = re.sub(r"(展开全文|展开原文)\s*[cC]?", " ", raw)
    raw = re.sub(r"\s{2,}", " ", raw)
    return raw.strip()


def _remove_expand_hint_preserve(text: str) -> str:
    raw = _clean_text_preserve(text)
    if not raw:
        return ""
    raw = re.sub(r"(展开全文|展开原文)\s*[cC]?", " ", raw)
    return _clean_text_preserve(raw)


def export_posts_csv(posts: Iterable[dict], csv_path: Path) -> None:
    _export_posts_csv(posts, csv_path, EXPORT_COLUMN_MAP)


def export_posts_xlsx(posts: Iterable[dict], xlsx_path: Path) -> None:
    _export_posts_xlsx(posts, xlsx_path, EXPORT_COLUMN_MAP)


def _build_export_row(post: dict) -> dict:
    return _export_build_row(post, EXPORT_COLUMN_MAP)


def build_comment_leaderboards(posts: Iterable[dict], top_n: int = 3) -> dict:
    return _comments_build_comment_leaderboards(posts, top_n=top_n)


def _format_leaderboard_line(
    item: dict,
    include_hot: bool = True,
    include_quality: bool = False,
    include_like_total: bool = True,
    include_post_span: bool = False,
) -> str:
    rank = int(item.get("rank", 0) or 0)
    user_name = _clean_text(str(item.get("user_name", "") or "匿名用户"))
    comment_count = int(item.get("comment_count", 0) or 0)
    commented_post_count = int(item.get("commented_post_count", 0) or 0)
    like_total = int(item.get("comment_likes_total", 0) or 0)
    hot_count = int(item.get("hot_top3_count", 0) or 0)
    line = f"{rank}. @{user_name}：评论 {comment_count} 条"
    if include_post_span:
        line += f"，评论过 {commented_post_count} 条帖子"
    elif include_like_total:
        line += f"，本周评论获赞 {like_total}"
    if include_hot:
        line += f"，热评前三 {hot_count} 次"
    if include_quality:
        line += f"，质量分 {float(item.get('quality_score', 0.0)):.4f}"
    return line


def export_weekly_report_docx(
    posts: Iterable[dict],
    docx_path: Path,
    title: str = "微博超话周报",
    leaderboards: dict | None = None,
    preselected: bool = False,
    max_bytes: int = DOCX_SIZE_LIMIT_BYTES,
    report_mode: str = "weekly",
) -> list[Path]:
    return _export_weekly_report_docx(
        posts,
        docx_path,
        title=title,
        leaderboards=leaderboards,
        preselected=preselected,
        max_bytes=max_bytes,
        report_mode=report_mode,
    )


def export_weekly_report_sum_docx(
    posts: Iterable[dict],
    docx_path: Path,
    title: str = "微博超话周报",
    leaderboards: dict | None = None,
    preselected: bool = False,
    report_mode: str = "weekly",
) -> Path:
    return _export_weekly_report_sum_docx(
        posts,
        docx_path,
        title=title,
        leaderboards=leaderboards,
        preselected=preselected,
        report_mode=report_mode,
    )


def export_weekly_report_md(
    posts: Iterable[dict],
    md_path: Path,
    title: str = "微博超话周报",
    leaderboards: dict | None = None,
    preselected: bool = False,
    report_mode: str = "weekly",
) -> None:
    _export_weekly_report_md(
        posts,
        md_path,
        title=title,
        leaderboards=leaderboards,
        preselected=preselected,
        report_mode=report_mode,
    )


def build_summary(posts: Iterable[dict]) -> dict:
    return _export_build_summary(posts)


def analyze_active_period(posts: Iterable[dict]) -> dict:
    return _export_analyze_active_period(posts)


def write_summary_txt(
    summary: dict,
    txt_path: Path,
    leaderboards: dict | None = None,
    active_period: dict | None = None,
    all_posts_summary: dict | None = None,
    carryover_hours: int = 0,
    report_mode: str = "weekly",
) -> None:
    _export_write_summary_txt(
        summary,
        txt_path,
        leaderboards=leaderboards,
        active_period=active_period,
        all_posts_summary=all_posts_summary,
        carryover_hours=carryover_hours,
        format_leaderboard_line=_format_leaderboard_line,
        report_mode=report_mode,
    )


def _calc_date_distribution_fit(
    all_dist: dict[str, int],
    selected_dist: dict[str, int],
) -> dict:
    return _export_calc_date_distribution_fit(all_dist, selected_dist)


def normalize_date(text: str) -> str | None:
    return _normalize_date(text)


def _extract_original_image_urls(item: Tag) -> list[str]:
    return _html_extract_original_image_urls(item)


def _to_absolute_url(url: str) -> str:
    return to_absolute_url(url)


def _to_original_pic_url(url: str) -> str:
    return _image_to_original_pic_url(url)


def _split_url_candidates(text: str) -> list[str]:
    return _image_split_url_candidates(text)


def _split_multi_urls(text: str, sep: str) -> list[str]:
    return _image_split_multi_urls(text, sep=sep)


def _guess_image_ext(url: str) -> str:
    return _image_guess_image_ext(url)


def _extract_sinaimg_host(url: str) -> str:
    return _image_extract_sinaimg_host(url)


def _dedup_keep_order(values: list[str]) -> list[str]:
    return _image_dedup_keep_order(values)


def parse_count(text: str) -> int:
    return _html_parse_count(text)


def _format_comment_for_cell(comment: dict) -> str:
    if not comment:
        return ""
    user = _clean_text(str(comment.get("user_name", "") or "")) or "匿名用户"
    likes = int(comment.get("like_counts", 0) or 0)
    created = _normalize_comment_time(str(comment.get("created_at", "") or ""))
    content = _clean_text(str(comment.get("text", "") or ""))
    has_image = bool(_collect_comment_image_urls(comment))
    if has_image:
        content = _strip_url_like_text(content)
    content = re.sub(r"[\r\n]+", " ", content)
    if not content and has_image:
        content = "（图片评论）"
    if created:
        return f"{user}（赞{likes}，{created}）：{content}"
    return f"{user}（赞{likes}）：{content}"


def _extract_comment_roots(payload: dict[str, Any]) -> list[dict[str, Any]]:
    data = payload.get("data") if isinstance(payload, dict) else None
    if isinstance(data, list):
        return [item for item in data if isinstance(item, dict)]
    if isinstance(data, dict):
        for key in ("data", "comments", "comment_list", "list"):
            value = data.get(key)
            if isinstance(value, list):
                return [item for item in value if isinstance(item, dict)]
    return []


def _comment_next_max_id(payload: dict[str, Any]) -> str:
    if not isinstance(payload, dict):
        return "0"
    value = payload.get("max_id_str") or payload.get("max_id")
    data = payload.get("data")
    if value in (None, "") and isinstance(data, dict):
        value = data.get("max_id_str") or data.get("max_id")
    text = str(value or "0").strip()
    return text if text not in {"", "None", "null"} else "0"


def _comment_fallback_identity(comment: dict[str, Any], root_id: str = "") -> str:
    user_id = str(comment.get("user_id") or comment.get("user_name") or "").strip()
    created_at = str(comment.get("created_at") or "").strip()
    text = re.sub(r"\s+", " ", str(comment.get("text") or "")).strip()
    if not (user_id or created_at or text):
        return ""
    return f"fallback:{root_id}|{user_id}|{created_at}|{text[:160]}"


def _to_non_negative_int(value: Any) -> int:
    try:
        return max(0, int(value or 0))
    except (TypeError, ValueError):
        return 0


def _comment_candidate_from_api(comment: dict[str, Any]) -> dict[str, Any]:
    user = comment.get("user") if isinstance(comment.get("user"), dict) else {}
    return {
        "user_name": normalize_weibo_text(str(user.get("screen_name") or "")),
        "user_id": str(user.get("idstr") or user.get("id") or ""),
        "like_counts": _comment_like_count(comment),
        "created_at": str(comment.get("created_at") or ""),
        "text": _clean_api_comment_text(comment),
        "image_urls": _extract_comment_image_urls(comment),
    }


def _comment_like_count(comment: dict[str, Any]) -> int:
    for key in ("like_counts", "like_count", "attitudes_count"):
        if key not in comment or comment[key] is None:
            continue
        try:
            return max(0, int(comment.get(key) or 0))
        except (TypeError, ValueError):
            continue
    return 0


def _clean_api_comment_text(comment: dict[str, Any]) -> str:
    raw = str(comment.get("text_raw") or comment.get("text") or "")
    if "<" in raw and ">" in raw:
        raw = strip_html_text(raw, preserve_newlines=True)
    return clean_topic_tags(raw, preserve_newlines=True, post_body=False)


def _normalize_comment_time(text: str) -> str:
    raw = _clean_text(text)
    if not raw:
        return ""
    try:
        dt = datetime.strptime(raw, "%a %b %d %H:%M:%S %z %Y")
        return dt.strftime("%Y-%m-%d %H:%M")
    except ValueError:
        return raw


def _format_posts_date_range(posts: list[dict]) -> str:
    return _report_format_posts_date_range(posts)


def _simplify_hot_comment(text: str) -> str:
    return _report_simplify_hot_comment(text)


def _to_rel_path(base_dir: Path, target: Path) -> str:
    return _report_to_rel_path(base_dir, target)


def _report_divider_line() -> str:
    return "─" * 25


def _select_weekly_posts(posts: Iterable[dict], limit: int = 15) -> list[dict]:
    return _report_select_weekly_posts(posts, limit=limit)


def select_weekly_posts(posts: Iterable[dict], limit: int = 15) -> list[dict]:
    return _select_weekly_posts(posts, limit=limit)


def _should_skip_weekly_post(post: dict) -> bool:
    excluded, _reason = should_exclude_post(post)
    return excluded


def _is_video_post(post: dict) -> bool:
    excluded, reason = should_exclude_post(post)
    return excluded and reason == "视频帖"


def _is_summary_post(content: str) -> bool:
    excluded, reason = should_exclude_post({"content": content})
    return excluded and reason in {"汇总帖", "导航帖"}


def _get_embed_image_paths(post: dict) -> list[str]:
    all_paths = _split_multi_urls(str(post.get("image_local_paths_all") or ""), sep="|")
    if all_paths:
        return all_paths
    post_paths = _split_multi_urls(str(post.get("image_local_paths") or ""), sep="|")
    comment_paths = _split_multi_urls(str(post.get("comment_image_local_paths") or ""), sep="|")
    return _dedup_keep_order(post_paths + comment_paths)


def _iter_report_comments(post: dict) -> list[dict]:
    return _report_iter_report_comments(post)


def _format_hot_comment_text(comment: dict) -> str:
    return _report_format_hot_comment_text(comment)


def _collect_top_comment_image_urls(top_comments: list[dict]) -> list[str]:
    return _image_collect_top_comment_image_urls(top_comments)


def _extract_comment_image_urls(comment: dict) -> list[str]:
    return _collect_comment_image_urls(comment)


def _extract_status_image_urls(status: dict) -> list[str]:
    return _image_extract_status_image_urls(status)


def _collect_comment_image_urls(comment: dict) -> list[str]:
    return _image_collect_comment_image_urls(comment)


def _dedup_image_urls(urls: list[str]) -> list[str]:
    return _image_dedup_image_urls(urls)


def _image_signature(url: str) -> str:
    return _image_image_signature(url)


def _extract_urls_from_data_node(node) -> list[str]:
    return _image_extract_urls_from_data_node(node)


def _looks_like_image_url(url: str) -> bool:
    return _image_looks_like_image_url(url)


def _html_to_text(text: str) -> str:
    return strip_html_text(text)


def _html_to_text_preserve(text: str) -> str:
    return strip_html_text(text, preserve_newlines=True)


def _strip_url_like_text(text: str) -> str:
    return _report_strip_url_like_text(text)


def _strip_specific_topic_tags(text: str) -> str:
    return clean_topic_tags(text)


def _strip_specific_topic_tags_preserve(text: str) -> str:
    return clean_topic_tags(text, preserve_newlines=True)


def _clean_report_text(text: str) -> str:
    return _report_clean_report_text(text)


def _replace_weibo_emoticons(text: str) -> str:
    return _report_replace_weibo_emoticons(text)


def _replace_unicode_emoji(text: str) -> str:
    return _report_replace_unicode_emoji(text)


def _first_text(elements: list) -> str:
    if not elements:
        return ""
    return elements[0].get_text(" ", strip=True)


def _clean_text(text: str) -> str:
    return normalize_weibo_text(text)


def _clean_text_preserve(text: str) -> str:
    return collapse_blank_lines(text)

