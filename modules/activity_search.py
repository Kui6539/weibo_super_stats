"""Day-by-day activity search with auditable completion and restart checkpoints."""
from __future__ import annotations

from datetime import datetime, timedelta
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
import hashlib
import threading
import time

from core.crawl_types import CrawlError
from modules.activity_rules import merge_activity_posts
from modules.weibo_search import (WEIBO_SEARCH_URL, SEARCH_RESULT_PAGE_LIMIT,
                                  activity_search_params, parse_search_posts, search_page_state)


class ActivityTagSearch:
    def __init__(self, crawler, config, cache=None, cancel_checker=None):
        self.crawler, self.config, self.cache = crawler, config, cache
        self.check = cancel_checker or (lambda: None)
        self.audit: list[dict] = []
        self.blocked = False
        self._request_lock = threading.Lock()
        self._next_request_at = 0.0

    def _pace_request(self):
        interval = max(0.0, float(self.config.pause_seconds))
        if not interval:
            return
        with self._request_lock:
            now = time.monotonic()
            delay = max(0.0, self._next_request_at - now)
            self._next_request_at = max(now, self._next_request_at) + interval
        if delay:
            time.sleep(delay)

    def collect(self) -> list[dict]:
        intervals = []
        for tag in self.config.activity_tags:
            start = self.config.window_start
            # A large query can omit indexed posts even below the 50-page cap.
            # Search each day independently, with both standard and time order.
            while start < self.config.window_end:
                end = min(start + timedelta(days=1), self.config.window_end)
                for order in ("default", "time"):
                    intervals.append((tag, start, end, order))
                start = end
            # The platform can show different items in broad and narrow queries.
            for order in ("default", "time"):
                intervals.append((tag, self.config.window_start, self.config.window_end, order))
        intervals = list(dict.fromkeys(intervals))
        posts = []
        workers = max(1, min(4, int(getattr(self.config, "text_workers", 4))))
        pending = {}
        iterator = iter(intervals)
        with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="activity-search") as pool:
            exhausted = False
            while pending or not exhausted:
                self.check()
                while not exhausted and len(pending) < workers:
                    spec = next(iterator, None)
                    if spec is None:
                        exhausted = True
                        break
                    pending[pool.submit(self._collect_interval, spec)] = spec
                if pending:
                    done, _ = wait(pending, timeout=.5, return_when=FIRST_COMPLETED)
                    for future in done:
                        pending.pop(future)
                        posts.extend(future.result())
        return merge_activity_posts(posts)

    def _collect_interval(self, spec):
        # A requests.Session must not be shared by concurrent workers.
        if self.blocked:
            return self.interval(*spec)
        session = self.crawler._new_session()
        try:
            return self.interval(*spec, session=session)
        finally:
            session.close()

    def interval(self, tag, start, end, order, depth=0, session=None, return_status=False):
        key = hashlib.sha256(f"v2|{tag}|{start}|{end}|{order}".encode()).hexdigest()
        saved = self.cache.read_json(key) if self.cache else None
        if isinstance(saved, dict) and saved.get("status") == "complete":
            try:
                age = datetime.now() - datetime.fromisoformat(saved["fetched_at"])
                if timedelta(0) <= age < timedelta(hours=12) and not self.config.activity_force_refresh:
                    self.audit.append({**saved["audit"], "cached": True})
                    rows = saved.get("posts") or []
                    return (rows, "complete") if return_status else rows
            except (KeyError, ValueError):
                pass
        if self.blocked:
            self.audit.append(dict(tag=tag, start=str(start), end=str(end), order=order, status="blocked", pages=0))
            rows = (saved or {}).get("posts") or []
            return (rows, "blocked") if return_status else rows

        self.crawler._log(f"活动逐日检索：{tag} {start:%m-%d %H:%M} / {'最新' if order == 'time' else '综合'}")
        rows, seen_pages = [], set()
        status, reason, page, split = "partial", "", 0, False
        for page in range(1, SEARCH_RESULT_PAGE_LIMIT + 1):
            self.check()
            if self.blocked:
                reason = "标签搜索登录态受限，停止后续网络请求"
                break
            self._pace_request()
            self.check()
            if self.blocked:
                reason = "标签搜索登录态受限，停止后续网络请求"
                break
            params = activity_search_params(tag, start, end, page)
            # Reposts containing an activity tag are retained for manual eligibility review.
            params.pop("scope", None)
            if order == "time":
                params["xsort"] = "time"
            try:
                response = self.crawler._request_with_retries(
                    session or self.crawler.session, WEIBO_SEARCH_URL, params=params, timeout=25,
                    headers={"Referer": "https://s.weibo.com/", "Accept": "text/html"},
                    retry_label="活动逐日搜索",
                )
                state = search_page_state(response.text)
                if response.status_code in (401, 403, 429) or state["blocked"] or "passport.weibo" in response.url:
                    self.blocked = True
                    raise CrawlError("微博标签搜索需要重新登录或验证")
                response.raise_for_status()
                parsed = parse_search_posts(response.text, tag, require_tag=False)
                signature = tuple(sorted(str(p.get("post_id")) for p in parsed))
                rows.extend(parsed)
                if state["no_results"]:
                    status = "complete"
                    break
                if not state["valid_feed"]:
                    reason = "搜索页面结构异常；缩小时间范围无法修复"
                    break
                if state["card_count"] > len(parsed):
                    reason = "部分搜索卡片无法解析；已保留可解析帖子，不再重复拆分时间"
                    break
                if parsed and not state["has_next"]:
                    status = "complete"
                    break
                if not parsed:
                    reason = "未确认正常结束：空页；缩小时间范围无法修复"
                    break
                if signature in seen_pages:
                    reason = "分页返回重复内容"
                    split = True
                    break
                seen_pages.add(signature)
                reason = "达到搜索平台页数上限"
                split = True
            except CrawlError as err:
                reason = str(err)
                break
            except Exception as err:
                from core.errors import JobCancelled
                if isinstance(err, JobCancelled):
                    raise
                reason = f"搜索请求失败：{type(err).__name__}"
                break

        # Only a pagination boundary can be resolved by narrowing the time
        # range. A malformed page yielded 8,814 futile subqueries in one run.
        if split and status != "complete" and not self.blocked and end - start > timedelta(hours=1):
            hours = int((end - start).total_seconds() // 3600)
            mid = start + timedelta(hours=max(1, hours // 2))
            first, first_status = self.interval(tag, start, mid, order, depth + 1, session, True)
            second, second_status = self.interval(tag, mid, end, order, depth + 1, session, True)
            rows.extend(first)
            rows.extend(second)
            if first_status == second_status == "complete":
                status, reason = "complete", "拆分小时片后完成"
        rows = merge_activity_posts([*((saved or {}).get("posts") or []), *rows])
        record = dict(tag=tag, start=str(start), end=str(end), order=order, status=status,
                      pages=page, post_count=len(rows), reason=reason)
        self.audit.append(record)
        if self.cache:
            self.cache.write_json(key, dict(status=status, fetched_at=datetime.now().isoformat(timespec="seconds"),
                                            audit=record, posts=rows))
        return (rows, status) if return_status else rows
