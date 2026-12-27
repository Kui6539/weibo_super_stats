"""Summer activity pipeline, separate from weekly/monthly selection and exports."""
from __future__ import annotations

from datetime import datetime
from pathlib import Path
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
import re
import time

from core.cache import CacheStore
from core.crawl_types import CrawlError
from modules.activity_rules import (ACTIVITY_REPORT_MODE, ACTIVITY_NAME, annotate_activity_post,
                                    apply_activity_scores, is_activity_post, merge_activity_posts,
                                    extract_super_topic_level)
from modules.activity_comments import ActivityCommentCollector, reusable_activity_cache
from modules.activity_search import ActivityTagSearch
from modules.activity_stats import build_activity_comment_leaderboards
from modules.weibo_chaohua_api import (initial_chaohua_params, next_chaohua_params,
                                      iter_chaohua_statuses, parse_chaohua_status)
from modules.weibo_url import parse_super_topic_id
from modules.time_utils import parse_weibo_time as parse_publish_datetime
from modules.images.media_policy import sanitize_still_media
from modules.images.url_extract import dedup_image_urls
from modules.text_cleaning import clean_post_text


ACTIVITY_DISCOVERY_SAFETY_PAGES = 300


class ActivityPipeline:
    def __init__(self, crawler, cache_root: Path | None = None):
        self.c = crawler
        self.collection_label = "活动"
        self.check = getattr(crawler, "cancel_checker", None) or (lambda: None)
        self.root = cache_root or Path(__file__).resolve().parents[1] / "cache" / "activity_v2"
        self.audit: list[dict] = []
        self.comment_posts: list[dict] = []

    def _progress(self, stage, current, total, message):
        if getattr(self.c, "stage_progress", None):
            self.c.stage_progress(stage, current, total, message)
        self.c._log(message)

    def in_window(self, post):
        dt = parse_publish_datetime(str(post.get("publish_time") or ""))
        return dt is not None and self.cfg.window_start <= dt < self.cfg.window_end

    def crawl(self, config):
        self.cfg = config
        self.topic_id = parse_super_topic_id(config.super_topic)
        if not self.topic_id or not self.c.cookie:
            raise CrawlError("活动抓取需要有效的超话链接和 Cookie。")
        self.c.report_mode, self.c.report_title = ACTIVITY_REPORT_MODE, ACTIVITY_NAME
        self.c.activity_audit = self.audit
        comments_cache = CacheStore(self.root / self.topic_id / "comments")
        search_cache = CacheStore(self.root / self.topic_id / "search")
        self.c._log("活动独立流程：采集全超话评论底稿，二创区与非二创区分别计分。")
        community = self.community_posts()
        self.c._emit_stage_cache("activity_community_raw", community)
        search = ActivityTagSearch(self.c, config, search_cache, self.check)
        candidates = search.collect()
        self.audit.extend(search.audit)
        manual = []
        for url in config.activity_extra_urls:
            token = re.search(r"(?:detail/|/\d+/)([A-Za-z0-9]+)(?:[/?#]|$)", url)
            if token or url.isdigit():
                manual.append(dict(post_id=token.group(1) if token else url, post_url=url,
                                   crawl_sources=["manual_link"], manual_submission=True))
        # Retain every search card before hydration: a collapsed preview may hide the tag.
        candidates = merge_activity_posts([*community, *candidates, *manual])
        entry_candidates = [p for p in candidates if is_activity_post(p) or
                            "tag_search" in (p.get("crawl_sources") or []) or p.get("manual_submission")]
        self.c._emit_stage_cache("activity_discovery", entry_candidates)
        self.hydrate(entry_candidates)
        extra = self.profile_entries(entry_candidates)
        self.hydrate(extra)
        candidates = merge_activity_posts([*candidates, *entry_candidates, *extra])
        by_id = {str(p.get("post_id")): p for p in candidates}
        # Preserve authoritative detail metrics even when older archives had higher counters.
        for post in [*entry_candidates, *extra]:
            if post.get("detail_status") == "fetched":
                by_id[str(post.get("post_id"))].update(post)
        entries, review = [], []
        for post in by_id.values():
            annotate_activity_post(post)
            if is_activity_post(post) and self.in_window(post):
                entries.append(post)
            elif "tag_search" in (post.get("crawl_sources") or []) or post.get("manual_submission"):
                post["eligibility_review"] = "时间窗口或活动标签未确认；保留原始记录供人工复核"
                review.append(post)
        # All supertopic posts in the window, plus contest entries absent from that feed.
        community_ids = {str(p.get("post_id")) for p in community}
        community_scope = [p for pid, p in by_id.items() if pid in community_ids and self.in_window(p)]
        # Persist entrant comments first if a long full-topic collection is cancelled.
        self.comment_posts = merge_activity_posts([*entries, *community_scope])
        comment_by_id = {str(p.get("post_id")): p for p in self.comment_posts}
        entries = [comment_by_id[str(p["post_id"])] for p in entries]
        self.c.activity_comment_posts = self.comment_posts
        self.c.activity_review_candidates = review
        self.c._emit_stage_cache("activity_review_candidates", review)
        self.c._emit_stage_cache("activity_comment_posts", self.comment_posts)
        self.c._emit_stage_cache("posts_raw", entries)
        self.c._log(f"作品待评分 {len(entries)} 条；评论统计覆盖 {len(self.comment_posts)} 条帖子；资格待核验 {len(review)} 条。")

        self.collect_comments(comments_cache)

        # Generic post parsers may see a badge for a different supertopic.
        # Only trust evidence explicitly matched to this activity's topic.
        for post in entries:
            post["super_topic_level"] = ""
            post["super_topic_level_source"] = ""
        self.c._enrich_activity_author_levels(entries, self.topic_id, config)
        now = datetime.now()
        for post in entries:
            self.score(post)
        apply_activity_scores(entries, reference_time=now)
        entries.sort(key=lambda p: (p.get("activity_zone", ""), -float(p.get("activity_score") or 0)))
        self.c.activity_leaderboards = build_activity_comment_leaderboards(self.comment_posts)
        bad_search = sum(item.get("status") not in {"complete", "inaccessible"} for item in self.audit)
        inaccessible_profiles = sum(item.get("source") == "author_profile" and item.get("status") == "inaccessible" for item in self.audit)
        partial = sum(p.get("comment_status") != "complete" for p in self.comment_posts)
        missing = sum(int(p.get("unresolved_comment_count") or 0) for p in self.comment_posts)
        ambiguous = sum(p.get("activity_zone_status") != "confirmed" for p in entries)
        provisional = sum(p.get("score_status") != "verified_counts" for p in entries)
        unknown_levels = sum(p.get("super_topic_level") in (None, "") for p in entries)
        self.c.activity_coverage = dict(
            status="needs_review" if bad_search or partial or review or ambiguous or provisional else "collected",
            entry_count=len(entries), community_post_count=len(community), comment_scope_post_count=len(self.comment_posts),
            captured_comment_count=sum(len(p.get("all_comments_data") or []) for p in self.comment_posts),
            current_comment_count=sum(int(p.get("current_comment_count") or 0) for p in self.comment_posts),
            declared_comment_count=sum(int(p.get("comments") or 0) for p in self.comment_posts),
            missing_comment_count=missing, partial_comment_posts=partial, incomplete_sources=bad_search,
            eligibility_review_count=len(review) + ambiguous, provisional_score_count=provisional,
            unknown_level_post_count=unknown_levels,
            inaccessible_profile_author_count=inaccessible_profiles,
            observed_at=now.isoformat(timespec="seconds"),
        )
        if bad_search:
            self.c.warnings.append(f"{bad_search} 个发现来源/时间片未完成，已保留实抓底稿；作品清单需补抓核验。")
        if partial:
            self.c.warnings.append(f"{partial} 条帖子的评论未确认完整，接口总数与本次可见评论相差 {missing} 条；榜单为待复核结果。")
        if inaccessible_profiles:
            self.c.warnings.append(f"{inaccessible_profiles} 位作者主页拒绝访问，主页查漏不计入未完成来源；未核验等级的作者不自动列入新人候选。")
        if ambiguous:
            self.c.warnings.append(f"{ambiguous} 条双标签作品尚未确定分区，不进入分区排名。")
        self.c._emit_stage_cache("activity_audit", {"coverage": self.c.activity_coverage, "sources": self.audit})
        self.c._emit_stage_cache("posts_hydrated", entries)
        self.c._emit_stage_cache("posts_scored", entries)
        return entries

    def collect_comments(self, cache):
        """Bound in-flight work so cancellation/auth failure does not leave a huge queue."""
        import json
        collector = ActivityCommentCollector(self.c, pause_seconds=self.cfg.pause_seconds, cancel_checker=self.check)
        blocked, completed = False, 0
        pending = {}
        iterator = iter(self.comment_posts)
        workers = max(1, min(3, int(self.cfg.comment_workers)))

        def seed_for(post):
            pid = str(post.get("post_id") or "")
            saved = cache.read_json(pid)
            if not saved and self.c.comment_cache_reader:
                saved = self.c.comment_cache_reader(pid)
            if not saved:
                legacy = Path(__file__).resolve().parents[1] / "cache" / "weibo_comments" / f"post_{pid}.json"
                if pid.isdigit() and legacy.is_file():
                    try:
                        saved = json.loads(legacy.read_text(encoding="utf-8"))
                    except (OSError, ValueError):
                        pass
            return saved or {"all_comments": post.get("all_comments_data") or []}

        def accept(post, result, persist=False):
            nonlocal blocked, completed
            pid = str(post.get("post_id") or "")
            blocked |= bool(result.get("auth_blocked"))
            if persist:
                cache.write_json(pid, result)
            if self.c.comment_cache_writer:
                self.c.comment_cache_writer(pid, result)
            self.apply_comments(post, result)
            completed += 1
            self._progress("score", completed, len(self.comment_posts), f"活动评论 {completed}/{len(self.comment_posts)}：{pid} 实抓 {len(post['all_comments_data'])}/{post.get('comments', 0)}，状态 {post['comment_status']}")
            # Every post already has its own durable cache; avoid repeatedly
            # serializing the growing full-topic corpus every twenty posts.
            if completed % 100 == 0 or completed == len(self.comment_posts):
                self.c._emit_stage_cache("activity_comment_posts", self.comment_posts)

        with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="activity-comments") as pool:
            exhausted = False
            while pending or not exhausted:
                self.check()
                while not exhausted and len(pending) < workers:
                    post = next(iterator, None)
                    if post is None:
                        exhausted = True
                        break
                    saved = seed_for(post)
                    if reusable_activity_cache(saved, int(post.get("comments") or 0)) and not self.cfg.activity_force_refresh:
                        accept(post, saved)
                    elif blocked:
                        for row in saved.get("all_comments") or []:
                            row["current_capture"] = False
                        accept(post, {**saved, "status": "blocked", "errors": ["本次评论登录受限，需更新 Cookie 后续抓"],
                            "current_count": 0, "coverage": 0, "non_author_comments": 0, "author_replies": 0,
                            "unresolved_comment_count": int(post.get("comments") or 0)})
                    else:
                        pending[pool.submit(collector.collect, post, saved)] = post
                if pending:
                    done, _ = wait(pending, timeout=.5, return_when=FIRST_COMPLETED)
                    for future in done:
                        post = pending.pop(future)
                        try:
                            result = future.result()
                        except Exception as err:
                            from core.errors import JobCancelled
                            if isinstance(err, JobCancelled):
                                raise
                            saved = seed_for(post)
                            for row in saved.get("all_comments") or []:
                                row["current_capture"] = False
                            result = {**saved, "status": "partial", "current_count": 0, "coverage": 0,
                                "non_author_comments": 0, "author_replies": 0,
                                "fetched_at": datetime.now().isoformat(timespec="seconds"),
                                "errors": [f"单帖评论采集异常：{type(err).__name__}，需重试"],
                                "unresolved_comment_count": int(post.get("comments") or 0)}
                        accept(post, result, persist=True)

    def community_posts(self):
        rows = []
        checkpoint = CacheStore(self.root / self.topic_id / "discovery")
        saved = checkpoint.read_json("community_posts") or []
        for flow in ("feed", "recommend"):
            params = initial_chaohua_params(self.topic_id, flow)
            cursors, seen_window_ids, reached, empty, pages = set(), set(), False, 0, 0
            status, reason = "complete", "接口游标结束"
            try:
                while params:
                    self.check()
                    signature = repr(sorted(params.items()))
                    if signature in cursors:
                        status, reason = "partial", "超话游标重复，需补抓"
                        break
                    cursors.add(signature)
                    pages += 1
                    page_started = time.monotonic()
                    timed = getattr(self.c, "_timed_page", None)
                    if timed:
                        label = self.collection_label + ("最新流" if flow == "feed" else "推荐补充流")
                        payload = timed(label, pages, self.c._fetch_chaohua_page, self.topic_id, params)
                    else:
                        payload = self.c._fetch_chaohua_page(self.topic_id, params)
                    self.c._apply_chaohua_topic_name(payload, self.cfg.super_topic)
                    raw_statuses = list(iter_chaohua_statuses(payload))
                    # Different IDs with identical text are distinct submissions.
                    posts = merge_activity_posts(parse_chaohua_status(raw) for raw in raw_statuses)
                    for raw in raw_statuses:
                        level, source = extract_super_topic_level({k:v for k,v in raw.items() if k != "retweeted_status"}, self.topic_id)
                        author = str((raw.get("user") or {}).get("idstr") or (raw.get("user") or {}).get("id") or "")
                        if level is not None and author:
                            self.c._topic_level_by_author[author] = (level, source)
                    hits = [p for p in posts if self.in_window(p)]
                    fresh = [p for p in hits if p.get("post_id") and str(p["post_id"]) not in seen_window_ids]
                    seen_window_ids.update(str(p["post_id"]) for p in fresh)
                    for p in fresh:
                        p["crawl_sources"] = [f"super_topic_{flow}"]
                    rows.extend(fresh)
                    if pages % 20 == 0:
                        checkpoint.write_json("community_posts", merge_activity_posts([*saved, *rows]))
                    times = [parse_publish_datetime(str(p.get("publish_time") or "")) for p in posts]
                    times = [dt for dt in times if dt is not None]
                    # A lone old pinned post must not start the stop counter while
                    # the normal feed is still newer than the activity window.
                    reached |= bool(hits) or bool(times and max(times) < self.cfg.window_end)
                    # Recommendation pages can repeat a pinned/in-window post
                    # forever while advancing their cursors. Only a new ID
                    # proves that this page extended the activity corpus.
                    empty = empty + 1 if reached and not fresh else 0
                    self._progress("crawl", pages, 0, f"{self.collection_label}超话{flow}第 {pages} 页：窗口内 {len(hits)}，新增 {len(fresh)}，连续无新增 {empty}/5")
                    if empty >= 5:
                        reason = "连续五页无新增窗口内帖子（重复帖不重置计数）"
                        break
                    if pages >= ACTIVITY_DISCOVERY_SAFETY_PAGES:
                        status, reason = "partial", f"达到异常翻页保护阈值 {ACTIVITY_DISCOVERY_SAFETY_PAGES} 页；清单需复核"
                        break
                    params = next_chaohua_params(self.topic_id, payload, flow)
                    if params:
                        remaining = self.cfg.pause_seconds - (time.monotonic() - page_started)
                        if remaining > 0:
                            getattr(self.c, "_wait", time.sleep)(remaining)
            except Exception as err:
                from core.errors import JobCancelled
                if isinstance(err, JobCancelled):
                    raise
                status, reason = "partial", f"{type(err).__name__}: {err}"
            self.audit.append(dict(source=f"super_topic_{flow}", pages=pages, status=status, reason=reason))
        if self.c.post_archive_reader:
            archived = self.c.post_archive_reader(self.topic_id)
            for p in archived:
                if self.in_window(p):
                    p = dict(p)
                    p["crawl_sources"] = list(dict.fromkeys([*p.get("crawl_sources", []), "local_archive"]))
                    rows.append(p)
        rows = merge_activity_posts([*[p for p in saved if self.in_window(p)], *rows])
        checkpoint.write_json("community_posts", rows)
        if self.c.post_archive_writer and rows:
            self.c.post_archive_writer(self.topic_id, rows, {"report_mode": "activity_community", "combined_count": len(rows)})
        return rows

    def hydrate(self, posts):
        workers = max(1, min(4, int(getattr(getattr(self, "cfg", None), "text_workers", 4))))
        pending, iterator, completed = {}, iter(posts), 0
        with self.c._post_request_workers(workers, "activity-detail", self._hydrate_one) as submit:
            exhausted = False
            while pending or not exhausted:
                self.check()
                while not exhausted and len(pending) < workers:
                    post = next(iterator, None)
                    if post is None:
                        exhausted = True
                        break
                    pending[submit(post)] = post
                if pending:
                    done, _ = wait(pending, timeout=.5, return_when=FIRST_COMPLETED)
                    for future in done:
                        post = pending.pop(future)
                        level, source = future.result()
                        if level is not None and post.get("author_id"):
                            uid = str(post["author_id"])
                            previous = self.c._topic_level_by_author.get(uid)
                            if previous is None or level > previous[0]:
                                self.c._topic_level_by_author[uid] = (level, source)
                        completed += 1
                        if completed % 10 == 0 or completed == len(posts):
                            self._progress("hydrate", completed, len(posts), f"{self.collection_label}详情补全 {completed}/{len(posts)}")

    def _hydrate_one(self, post, session=None):
        own_session = session is None
        if own_session:
            session = self.c._new_session()
        try:
            self.check()
            try:
                response = self.c._request_with_retries(
                    session, "https://weibo.com/ajax/statuses/show", params={"id": post["post_id"]},
                    headers={"Referer": post.get("post_url") or f"https://weibo.com/detail/{post['post_id']}", "Origin": "https://weibo.com"},
                    timeout=20, retry_label="活动原帖详情",
                )
                response.raise_for_status()
                raw = response.json()
                if not isinstance(raw, dict) or not (raw.get("id") or raw.get("idstr")):
                    raise ValueError("帖子不可见或详情格式异常")
                detail = parse_chaohua_status(raw)
                sources = list(dict.fromkeys([*post.get("crawl_sources", []), "status_detail"]))
                # The detail endpoint is the authoritative current snapshot, not max(old,new).
                post.update(detail, crawl_sources=sources, detail_status="fetched",
                            detail_fetched_at=datetime.now().isoformat(timespec="seconds"))
                post["activity_tags"] = []
                post["activity_tag"] = ""
                # Keep the unstripped long text for tag verification. The shared
                # report hydrator removes topic prefixes, including warma超话.
                full_text, image_urls = self.c._fetch_post_full_text(post, session=session, detail_data=raw)
                if full_text and (post.get("full_text_status") == "complete" or len(full_text) >= len(str(post.get("raw_content") or ""))):
                    post["raw_content"] = full_text
                    post["content"] = clean_post_text(full_text)
                urls = [x.strip() for x in str(post.get("original_image_urls") or "").split("|") if x.strip()]
                urls = dedup_image_urls([*urls, *image_urls])
                post.update(original_image_urls=" | ".join(urls), image_count=len(urls))
                sanitize_still_media(post)
                annotate_activity_post(post)
                level, source = extract_super_topic_level({k: v for k, v in raw.items() if k != "retweeted_status"}, self.topic_id)
                return level, source
            except Exception as err:
                from core.errors import JobCancelled
                if isinstance(err, JobCancelled):
                    raise
                response = getattr(err, "response", None)
                code = getattr(response, "status_code", None)
                inaccessible = code in (403, 404)
                post.update(detail_status="inaccessible" if inaccessible else "failed",
                            detail_error=f"HTTP {code}" if code else type(err).__name__)
                # Birthday keyword matching still needs the long-text fallbacks
                # even when the metrics/detail endpoint is unavailable.
                self.c._hydrate_one_post(post, session=session)
                return None, ""
        finally:
            if own_session:
                session.close()

    def profile_entries(self, posts):
        found = []
        authors = sorted({str(p.get("author_id")) for p in posts if p.get("author_id") and is_activity_post(p)})
        workers = max(1, min(4, int(getattr(getattr(self, "cfg", None), "text_workers", 4))))
        pending, iterator = {}, iter(authors)
        with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="activity-profile") as pool:
            exhausted = False
            while pending or not exhausted:
                self.check()
                while not exhausted and len(pending) < workers:
                    uid = next(iterator, None)
                    if uid is None:
                        exhausted = True
                        break
                    pending[pool.submit(self._scan_profile, uid)] = uid
                if pending:
                    done, _ = wait(pending, timeout=.5, return_when=FIRST_COMPLETED)
                    for future in done:
                        uid = pending.pop(future)
                        rows, record, levels = future.result()
                        found.extend(rows)
                        self.audit.append(record)
                        for level, source in levels:
                            previous = self.c._topic_level_by_author.get(uid)
                            if previous is None or level > previous[0]:
                                self.c._topic_level_by_author[uid] = (level, source)
                        self._progress("crawl", 0, 0, f"参赛者主页查漏 {uid}：{record['pages']} 页，{record['status']}")
        return merge_activity_posts(found)

    def _scan_profile(self, uid):
        found, levels = [], []
        session = self.c._new_session()
        try:
            pages, empty, reached, seen, seen_window_ids = 0, 0, False, set(), set()
            status, reason = "complete", "主页结束"
            try:
                while True:
                    self.check()
                    pages += 1
                    response = self.c._request_with_retries(session, "https://weibo.com/ajax/statuses/mymblog",
                        params={"uid": uid, "page": pages, "feature": 0}, timeout=20, retry_label="参赛者主页查漏")
                    response.raise_for_status()
                    payload = response.json()
                    data = payload.get("data") or {}
                    if not isinstance(data, dict) or "list" not in data:
                        raise ValueError("作者主页接口不可见")
                    statuses = data.get("list") or []
                    if not statuses:
                        break
                    signature = tuple(str(p.get("idstr") or p.get("id")) for p in statuses)
                    if signature in seen:
                        status, reason = "partial", "作者主页返回重复页"
                        break
                    seen.add(signature)
                    hits, fresh, times = 0, 0, []
                    for raw in statuses:
                        level, source = extract_super_topic_level({k:v for k,v in raw.items() if k != "retweeted_status"}, self.topic_id)
                        if level is not None:
                            levels.append((level, source))
                        p = parse_chaohua_status(raw)
                        dt = parse_publish_datetime(str(p.get("publish_time") or ""))
                        if dt is not None:
                            times.append(dt)
                        if self.in_window(p):
                            hits += 1
                            post_id = str(p.get("post_id") or "")
                            is_fresh = bool(post_id and post_id not in seen_window_ids)
                            if is_fresh:
                                seen_window_ids.add(post_id)
                                fresh += 1
                            if is_fresh and is_activity_post(p):
                                p["crawl_sources"] = ["author_profile"]
                                found.append(p)
                    reached |= bool(hits) or bool(times and max(times) < self.cfg.window_end)
                    empty = empty + 1 if reached and not fresh else 0
                    if empty >= 5:
                        reason = "连续五页无新增窗口内帖子（重复帖不重置计数）"
                        break
                    if pages >= ACTIVITY_DISCOVERY_SAFETY_PAGES:
                        status, reason = "partial", f"达到异常翻页保护阈值 {ACTIVITY_DISCOVERY_SAFETY_PAGES} 页；主页查漏需复核"
                        break
                    time.sleep(max(self.cfg.pause_seconds, 0))
            except Exception as err:
                from core.errors import JobCancelled
                if isinstance(err, JobCancelled):
                    raise
                response = getattr(err, "response", None)
                code = getattr(response, "status_code", None)
                status = "inaccessible" if code in (403, 404) else "partial"
                reason = f"HTTP {code}" if code else type(err).__name__
            return found, dict(source="author_profile", author_id=uid, pages=pages, status=status, reason=reason), levels
        finally:
            session.close()

    @staticmethod
    def apply_comments(post, result):
        post.update(all_comments_data=result.get("all_comments") or [], top_comments_data=result.get("top_comments") or [],
            comment_status=result.get("status", "partial"), comment_analysis_done=result.get("status") == "complete",
            comment_coverage=result.get("coverage", 0), current_comment_count=result.get("current_count", 0),
            unresolved_comment_count=result.get("unresolved_comment_count", 0),
            missing_reply_roots=result.get("missing_reply_roots") or {},
            non_author_comments=result.get("non_author_comments", 0), author_replies=result.get("author_replies", 0),
            non_author_comments_captured=result.get("non_author_comments", 0),
            comment_errors=result.get("errors") or [], comment_pagination_audit=result.get("pagination_audit") or [],
            comment_fetched_at=result.get("fetched_at", ""), unknown_comment_user_count=result.get("unknown_user_count", 0))
        post["comments"] = max(int(post.get("comments") or 0), int(result.get("declared_total") or 0))

    @staticmethod
    def score(post):
        # Missing comments are not invented and then presented as official points.
        value = (int(post.get("likes") or 0) * .3 + int(post.get("non_author_comments") or 0) * .5 +
                 int(post.get("author_replies") or 0) * .2 + int(post.get("reposts") or 0) * .1)
        post["base_score"] = round(value, 4)
        post["score_status"] = "verified_counts" if post.get("comment_status") == "complete" and not post.get("unknown_comment_user_count") and post.get("detail_status") == "fetched" else "provisional"
        post["score_missing_comment_upper_bound"] = round(value +
            (int(post.get("unresolved_comment_count") or 0) + int(post.get("unknown_comment_user_count") or 0)) * .7, 4)
