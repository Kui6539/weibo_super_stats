from __future__ import annotations

import json
import tempfile
import threading
import time
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from core.cache import CacheStore
from core.crawl_types import CrawlConfig
from crawler import WeiboSuperTopicCrawler
from modules.activity_comments import ActivityCommentCollector, author_reply_rounds, reusable_activity_cache
from modules.activity_rules import ACTIVITY_TAGS, ACTIVITY_START, ACTIVITY_END, apply_activity_scores
from modules.activity_pipeline import ActivityPipeline
from modules.activity_search import ActivityTagSearch
from modules.activity_stats import build_activity_comment_leaderboards
from modules.weibo_search import parse_search_posts
from export.activity_exporter import export_activity_package


def api_comment(cid, uid="reader", **extra):
    return {"id": str(cid), "user": {"id": uid, "screen_name": uid}, "text": "reply", **extra}


def fake_crawler(handler):
    c = WeiboSuperTopicCrawler("SUB=test")
    c._new_session = Mock(return_value=SimpleNamespace(close=lambda: None))
    c._fetch_comment_page_for_flow = Mock(side_effect=handler)
    c._request_with_retries = Mock(side_effect=RuntimeError("mobile unavailable"))
    return c


class ActivityCommentsRegressionTests(unittest.TestCase):
    def test_follows_all_cursors_even_when_each_page_has_only_one_row(self):
        def handler(_s, _id, _uid, cursor, flow, _url, _reply):
            n = int(cursor)
            return {"ok": 1, "data": [api_comment(n + 1)], "total_number": 5, "max_id": n + 1 if n < 4 else 0}, ""
        c = fake_crawler(handler)
        result = ActivityCommentCollector(c).collect({"post_id": "p", "author_id": "author", "comments": 5})
        self.assertEqual(result["current_count"], 5)
        self.assertEqual(result["status"], "complete")
        self.assertEqual(c._fetch_comment_page_for_flow.call_count, 5)

    def test_empty_page_with_advancing_cursor_does_not_end_collection(self):
        def handler(_s, _id, _uid, cursor, flow, _url, _reply):
            return ({"ok": 1, "data": [], "max_id": 4} if cursor == "0" else
                    {"ok": 1, "data": [api_comment(5)], "max_id": 0}), ""
        result = ActivityCommentCollector(fake_crawler(handler)).collect({"post_id": "p", "author_id": "a", "comments": 1})
        self.assertEqual(result["current_count"], 1)
        self.assertEqual(result["status"], "complete")

    def test_hot_flow_is_used_only_when_chronological_flow_has_a_gap(self):
        def handler(_s, _id, _uid, _cursor, flow, _url, _reply):
            row = api_comment(1 if flow == "1" else 2)
            return {"ok": 1, "data": [row], "total_number": 2, "max_id": 0}, ""
        c = fake_crawler(handler)
        result = ActivityCommentCollector(c).collect({"post_id": "p", "author_id": "a", "comments": 2})
        self.assertEqual(result["status"], "complete")
        self.assertEqual(result["current_count"], 2)
        self.assertEqual([call.args[4] for call in c._fetch_comment_page_for_flow.call_args_list], ["1", "0"])

    def test_contest_entry_crosschecks_hot_flow_even_when_count_matches(self):
        def handler(_s, _id, _uid, _cursor, flow, _url, _reply):
            return {"ok": 1, "data": [api_comment(1)], "total_number": 1, "max_id": 0}, ""
        c = fake_crawler(handler)
        result = ActivityCommentCollector(c).collect({"post_id": "p", "comments": 1,
            "activity_tags": [ACTIVITY_TAGS[0]]})
        self.assertEqual(result["status"], "complete")
        self.assertEqual([call.args[4] for call in c._fetch_comment_page_for_flow.call_args_list], ["1", "0"])

    def test_reply_cursor_is_not_limited_by_expected_reply_page_size(self):
        def handler(_s, oid, _uid, cursor, flow, _url, reply):
            if not reply:
                return {"ok": 1, "data": [api_comment(1, total_number=3)], "max_id": 0}, ""
            n = int(cursor)
            return {"ok": 1, "data": [api_comment(10 + n, rootid="1")], "max_id": n + 1 if n < 2 else 0}, ""
        result = ActivityCommentCollector(fake_crawler(handler)).collect({"post_id": "p", "author_id": "a", "comments": 4})
        self.assertEqual(result["current_count"], 4)
        self.assertEqual(result["missing_reply_roots"], {})

    def test_loop_and_historical_cache_do_not_become_false_complete(self):
        def handler(*args):
            return {"ok": 1, "data": [api_comment(1)], "max_id": 9}, ""
        seed = {"all_comments": [{"comment_id": "2", "user_id": "reader", "text": "old"}]}
        result = ActivityCommentCollector(fake_crawler(handler)).collect({"post_id": "p", "author_id": "a", "comments": 2}, seed)
        self.assertEqual(result["captured_count"], 2)
        self.assertEqual(result["current_count"], 1)
        self.assertEqual(result["unresolved_comment_count"], 1)
        self.assertEqual(result["status"], "partial")
        self.assertFalse(reusable_activity_cache(result, 2))
        self.assertEqual(result["non_author_comments"], 1)

    def test_cache_expiry_and_incomplete_cache_are_refetched(self):
        from modules.activity_comments import ACTIVITY_COMMENT_SCHEMA
        data = dict(activity_schema=ACTIVITY_COMMENT_SCHEMA, status="complete", declared_total=2,
                    fetched_at=datetime.now().isoformat())
        self.assertTrue(reusable_activity_cache(data, 2))
        self.assertFalse(reusable_activity_cache({**data, "status": "partial"}, 2))
        self.assertFalse(reusable_activity_cache({**data, "fetched_at": (datetime.now() - timedelta(days=1)).isoformat()}, 2))
        self.assertFalse(reusable_activity_cache({**data, "schema_version": 3, "activity_schema": 0}, 2))

    def test_author_rounds_require_reply_back_and_cap_at_three(self):
        rows = [dict(comment_id=str(i), root_id="root", is_reply=True, user_id="a") for i in range(1, 6)]
        self.assertEqual(author_reply_rounds(rows, "a"), 1)
        rows.extend([dict(comment_id="6", root_id="root", is_reply=True, user_id="r", reply_to_comment_id="5"),
                     dict(comment_id="7", root_id="root", is_reply=True, user_id="a")])
        self.assertEqual(author_reply_rounds(rows, "a"), 2)
        for n in range(8, 16, 2):
            rows.extend([dict(comment_id=str(n), root_id="root", is_reply=True, user_id="r", reply_to_comment_id=str(n-1)),
                         dict(comment_id=str(n+1), root_id="root", is_reply=True, user_id="a")])
        self.assertEqual(author_reply_rounds(rows, "a"), 3)

    def test_mobile_like_count_alias_is_preserved(self):
        def handler(*args):
            return {"ok": 1, "data": [api_comment(1, like_count=7)], "max_id": 0}, ""
        result = ActivityCommentCollector(fake_crawler(handler)).collect({"post_id": "p", "comments": 1})
        self.assertEqual(result["all_comments"][0]["like_counts"], 7)

    def test_auth_failure_stops_mobile_fallback(self):
        from crawler import CommentAuthError
        c = fake_crawler(lambda *args: (_ for _ in ()).throw(CommentAuthError("blocked")))
        result = ActivityCommentCollector(c).collect({"post_id": "p", "comments": 2})
        self.assertTrue(result["auth_blocked"])
        self.assertEqual(result["status"], "partial")
        c._request_with_retries.assert_not_called()

    def test_nested_reply_gap_remains_visible_when_post_total_is_stale(self):
        def handler(_s, _id, _uid, cursor, flow, _url, reply):
            return {"ok": 1, "data": [] if reply else [api_comment(1, total_number=3)], "max_id": 0}, ""
        result = ActivityCommentCollector(fake_crawler(handler)).collect({"post_id": "p", "comments": 1})
        self.assertEqual(result["unresolved_comment_count"], 3)
        self.assertEqual(result["declared_comment_gap"], 0)
        self.assertEqual(result["missing_reply_roots"], {"1": 3})


class ActivityScopeRegressionTests(unittest.TestCase):
    def test_inaccessible_author_profile_is_excluded_from_source_gaps(self):
        import requests
        c = WeiboSuperTopicCrawler("SUB=test")
        def forbidden(*args, **kwargs):
            raise requests.HTTPError("forbidden", response=SimpleNamespace(status_code=403))
        c._request_with_retries = Mock(side_effect=forbidden)
        pipeline = ActivityPipeline(c)
        pipeline.cfg = CrawlConfig("100808abc", "SUB=test", pause_seconds=0,
                                   window_start=ACTIVITY_START, window_end=ACTIVITY_END)
        pipeline.topic_id = "100808abc"
        rows = pipeline.profile_entries([dict(author_id="a", activity_tags=[ACTIVITY_TAGS[0]])])
        self.assertEqual(rows, [])
        self.assertEqual(pipeline.audit[0]["status"], "inaccessible")
        self.assertEqual(c._request_with_retries.call_count, 1)

    def test_repeated_window_post_does_not_keep_community_feed_alive(self):
        c = WeiboSuperTopicCrawler("SUB=test")
        cfg = CrawlConfig("100808abc", "SUB=test", pause_seconds=0,
                          window_start=ACTIVITY_START, window_end=ACTIVITY_END)
        def fetch(_topic, params):
            page = int(params.get("page", 1))
            return {"posts": [dict(post_id="repeated", publish_time="2026-08-01 00:00"),
                    dict(post_id=f"outside{page}", publish_time="2026-09-20 00:00")],
                    "moreInfo": {"params": {"page": page + 1}}}
        c._fetch_chaohua_page = Mock(side_effect=fetch)
        c._apply_chaohua_topic_name = Mock()
        with tempfile.TemporaryDirectory() as tmp:
            pipeline = ActivityPipeline(c, Path(tmp))
            pipeline.cfg, pipeline.topic_id = cfg, "100808abc"
            with patch("modules.activity_pipeline.iter_chaohua_statuses", side_effect=lambda p: iter(p["posts"])), \
                 patch("modules.activity_pipeline.parse_chaohua_status", side_effect=lambda p: dict(p)):
                rows = pipeline.community_posts()
            checkpoint = CacheStore(Path(tmp) / pipeline.topic_id / "discovery")
            self.assertEqual(checkpoint.read_json("community_posts"), rows)
        self.assertEqual([p["post_id"] for p in rows], ["repeated"])
        self.assertEqual(c._fetch_chaohua_page.call_count, 12)
        self.assertEqual([r["flow"] for r in c.page_timings], ["活动最新流"] * 6 + ["活动推荐补充流"] * 6)
        self.assertTrue(all(a["pages"] == 6 and a["status"] == "complete" for a in pipeline.audit))

    def test_community_safety_limit_is_reported_as_incomplete(self):
        c = WeiboSuperTopicCrawler("SUB=test")
        cfg = CrawlConfig("100808abc", "SUB=test", pause_seconds=0,
                          window_start=ACTIVITY_START, window_end=ACTIVITY_END)
        def fetch(_topic, params):
            page = int(params.get("page", 1))
            return {"posts": [dict(post_id=f"p{page}", publish_time="2026-08-01 00:00")],
                    "moreInfo": {"params": {"page": page + 1}}}
        c._fetch_chaohua_page = Mock(side_effect=fetch)
        c._apply_chaohua_topic_name = Mock()
        with tempfile.TemporaryDirectory() as tmp:
            pipeline = ActivityPipeline(c, Path(tmp))
            pipeline.cfg, pipeline.topic_id = cfg, "100808abc"
            with patch("modules.activity_pipeline.ACTIVITY_DISCOVERY_SAFETY_PAGES", 8), \
                 patch("modules.activity_pipeline.iter_chaohua_statuses", side_effect=lambda p: iter(p["posts"])), \
                 patch("modules.activity_pipeline.parse_chaohua_status", side_effect=lambda p: dict(p)):
                rows = pipeline.community_posts()
        self.assertEqual(len(rows), 8)
        self.assertEqual(c._fetch_chaohua_page.call_count, 16)
        self.assertTrue(all(a["status"] == "partial" and a["pages"] == 8 for a in pipeline.audit))

    def test_repeated_window_post_does_not_keep_author_profile_alive(self):
        c = WeiboSuperTopicCrawler("SUB=test")
        cfg = CrawlConfig("100808abc", "SUB=test", pause_seconds=0,
                          window_start=ACTIVITY_START, window_end=ACTIVITY_END)
        def fetch(_session, _url, **kwargs):
            page = kwargs["params"]["page"]
            rows = [dict(post_id="repeated", idstr="repeated", publish_time="2026-08-01 00:00",
                         activity_tags=[ACTIVITY_TAGS[0]]),
                    dict(post_id=f"outside{page}", idstr=f"outside{page}", publish_time="2026-09-20 00:00")]
            return SimpleNamespace(raise_for_status=lambda: None, json=lambda: {"data": {"list": rows}})
        c._request_with_retries = Mock(side_effect=fetch)
        with tempfile.TemporaryDirectory() as tmp:
            pipeline = ActivityPipeline(c, Path(tmp))
            pipeline.cfg, pipeline.topic_id = cfg, "100808abc"
            with patch("modules.activity_pipeline.parse_chaohua_status", side_effect=lambda p: dict(p)):
                rows = pipeline.profile_entries([dict(author_id="author", activity_tags=[ACTIVITY_TAGS[0]])])
        self.assertEqual([p["post_id"] for p in rows], ["repeated"])
        self.assertEqual(c._request_with_retries.call_count, 6)
        self.assertEqual(pipeline.audit[0]["status"], "complete")

    def test_old_pinned_post_does_not_stop_before_reaching_window(self):
        c = WeiboSuperTopicCrawler("SUB=test")
        cfg = CrawlConfig("100808abc", "SUB=test", pause_seconds=0,
                          window_start=ACTIVITY_START, window_end=ACTIVITY_END)
        def fetch(_topic, params):
            page = int(params.get("page", 1))
            rows = [dict(post_id="pinned", publish_time="2026-06-01 00:00")]
            if page <= 6:
                rows.append(dict(post_id=f"new{page}", publish_time="2026-09-20 00:00"))
            elif page == 7:
                rows.append(dict(post_id="entry", publish_time="2026-08-01 00:00"))
            return {"posts": rows, "moreInfo": {"params": {"page": page + 1}}}
        c._fetch_chaohua_page = Mock(side_effect=fetch)
        c._apply_chaohua_topic_name = Mock()
        with tempfile.TemporaryDirectory() as tmp:
            pipeline = ActivityPipeline(c, Path(tmp))
            pipeline.cfg, pipeline.topic_id = cfg, "100808abc"
            with patch("modules.activity_pipeline.iter_chaohua_statuses", side_effect=lambda p: iter(p["posts"])), \
                 patch("modules.activity_pipeline.parse_chaohua_status", side_effect=lambda p: dict(p)):
                rows = pipeline.community_posts()
        self.assertEqual([p["post_id"] for p in rows], ["entry"])
        self.assertEqual(c._fetch_chaohua_page.call_count, 24)
        self.assertTrue(all(a["pages"] == 12 for a in pipeline.audit))

    def test_full_text_tag_survives_report_text_cleaning(self):
        c = WeiboSuperTopicCrawler("SUB=test")
        c._request_with_retries = Mock(return_value=SimpleNamespace(raise_for_status=lambda: None,
            json=lambda: dict(id="1", text_raw="预览截断", user={"id": "a"})))
        c._fetch_post_full_text = Mock(return_value=("展开后的完整正文 #" + ACTIVITY_TAGS[1] + "#", []))
        p = {"post_id": "1"}
        pipeline = ActivityPipeline(c)
        pipeline.topic_id = "100808abc"
        pipeline.hydrate([p])
        self.assertEqual(p["activity_tags"], [ACTIVITY_TAGS[1]])
        self.assertEqual(p["detail_status"], "fetched")

    def test_activity_and_birthday_detail_workers_reuse_sessions_and_return_levels(self):
        crawler = WeiboSuperTopicCrawler("fixture")
        self.addCleanup(crawler.session.close)
        session = Mock()
        crawler._new_session = Mock(return_value=session)
        pipeline = ActivityPipeline(crawler)
        pipeline.cfg = CrawlConfig("100808abc", "fixture", text_workers=1)
        pipeline._hydrate_one = Mock(return_value=(7, "fixture"))
        pipeline.hydrate([{"author_id": str(n)} for n in range(8)])
        crawler._new_session.assert_called_once()
        self.assertEqual(pipeline._hydrate_one.call_count, 8)
        self.assertEqual(len(crawler._topic_level_by_author), 8)
        self.assertEqual(session.cookies.clear.call_count, 7)
        session.close.assert_called_once()

    def test_same_author_can_win_each_division_and_ties_share_rank(self):
        posts = [dict(post_id="a", author_id="one", activity_tags=[ACTIVITY_TAGS[0]], base_score=5),
                 dict(post_id="b", author_id="one", activity_tags=[ACTIVITY_TAGS[1]], base_score=8),
                 dict(post_id="c", author_id="two", activity_tags=[ACTIVITY_TAGS[0]], base_score=5),
                 dict(post_id="d", author_id="one", activity_tags=list(ACTIVITY_TAGS), base_score=99)]
        apply_activity_scores(posts)
        self.assertEqual([p["activity_rank"] for p in posts], [1, 1, 1, ""])
        self.assertTrue(posts[0]["author_composite_best"])
        self.assertTrue(posts[1]["author_composite_best"])
        self.assertEqual(posts[0]["author_entry_count"], 1)

    def test_comment_board_counts_ordinary_posts_and_separates_own_replies(self):
        posts = [dict(post_id="ordinary", author_id="reader", all_comments_data=[
            dict(comment_id="1", user_id="reader", user_name="same", like_counts=3, created_at="2026-08-01 00:00"),
            dict(comment_id="2", user_id="reader", user_name="renamed", like_counts=1, created_at="2026-09-20 00:00")]),
            dict(post_id="entry", author_id="author", all_comments_data=[
            dict(comment_id="3", user_id="reader", user_name="renamed", like_counts=4)])]
        result = build_activity_comment_leaderboards(posts)
        row = result["all_stats"][0]
        self.assertEqual(row["comment_count"], 3)
        self.assertEqual(row["own_post_comment_count"], 2)
        self.assertEqual(row["other_post_comment_count"], 1)
        self.assertEqual(row["in_window_comment_count"], 1)
        self.assertEqual(row["commented_post_count"], 2)

    def test_pipeline_collects_comments_before_restricting_to_contest_entries(self):
        cfg = CrawlConfig("100808abc", "SUB=test", report_mode="activity", pause_seconds=0,
                          window_start=ACTIVITY_START, window_end=ACTIVITY_END, activity_tags=ACTIVITY_TAGS)
        c = WeiboSuperTopicCrawler("SUB=test")
        c._enrich_activity_author_levels = Mock()
        entry = dict(post_id="entry", author_id="a", publish_time="2026-08-01 00:00", activity_tags=[ACTIVITY_TAGS[0]], likes=2)
        ordinary = dict(post_id="ordinary", author_id="b", publish_time="2026-08-01 00:00", likes=0)
        with tempfile.TemporaryDirectory() as tmp:
            pipeline = ActivityPipeline(c, Path(tmp))
            pipeline.community_posts = Mock(return_value=[ordinary, entry])
            pipeline.hydrate = Mock()
            pipeline.profile_entries = Mock(return_value=[])
            with patch("modules.activity_pipeline.ActivityTagSearch") as search, patch("modules.activity_pipeline.ActivityCommentCollector") as collector:
                search.return_value.collect.return_value = []
                search.return_value.audit = []
                collector.return_value.collect.return_value = {"status": "complete", "all_comments": [dict(comment_id="c", user_id="r")], "current_count": 1}
                entries = pipeline.crawl(cfg)
            self.assertEqual([p["post_id"] for p in entries], ["entry"])
            self.assertEqual(len(c.activity_comment_posts), 2)
            self.assertEqual(c.activity_leaderboards["all_stats"][0]["comment_count"], 2)

    def test_snapshot_age_uses_collection_date_when_provided(self):
        post = dict(base_score=100, publish_time="2026-09-10 23:59", activity_tags=[ACTIVITY_TAGS[0]])
        apply_activity_scores([post], reference_time=datetime(2026, 9, 21))
        self.assertLess(post["activity_score"], 104)
        self.assertGreater(post["activity_age_days"], 10)

    def test_export_separates_divisions_and_keeps_ordinary_post_comments(self):
        entry = dict(post_id="1", author_id="a", content="=1+1", raw_content="#warma# =1+1 #其他[超话]#",
                     activity_tags=[ACTIVITY_TAGS[0]], base_score=5)
        apply_activity_scores([entry])
        ordinary = dict(post_id="2", user_name="ordinary", all_comments_data=[dict(comment_id="c", text="normal-post-comment", user_id="r")])
        with tempfile.TemporaryDirectory() as tmp:
            files = export_activity_package([entry], Path(tmp), comment_posts=[entry, ordinary])
            data = json.loads(files["activity_data_json"].read_text(encoding="utf-8"))
            self.assertEqual(len(data["comment_scope_posts"]), 2)
            html = files["activity_html"].read_text(encoding="utf-8")
            self.assertIn("normal-post-comment", html)
            self.assertNotIn("#其他[超话]#", html)
            self.assertIn("#其他[超话]#", data["comment_scope_posts"][0]["raw_content"])
            from openpyxl import load_workbook
            book = load_workbook(files["activity_review"])
            try:
                self.assertEqual(book["二创区作品"].max_row, 2)
                self.assertEqual(book["非二创区作品"].max_row, 1)
                values = list(book["二创区作品"].iter_rows(min_row=2))[0]
                formula_text = next(cell for cell in values if cell.value == "=1+1")
                self.assertEqual(formula_text.data_type, "s")
            finally:
                book.close()


class ActivitySearchRegressionTests(unittest.TestCase):
    def test_nested_repost_card_does_not_trigger_false_parse_gap(self):
        from modules.weibo_search import search_page_state
        html = ('<div id="pl_feedlist_index"><div action-type="feed_list_item" mid="1">'
                '<a class="name" href="//weibo.com/2">A</a>'
                '<p node-type="feed_list_content">hello</p>'
                '<div class="from"><a href="//weibo.com/2/Abc">08月01日</a></div>'
                '<div action-type="feed_list_item" mid="2"></div></div></div>')
        self.assertEqual(search_page_state(html)["card_count"], 1)

    def test_unparseable_search_card_is_not_split_into_hourly_requests(self):
        html = '<div id="pl_feedlist_index"><div action-type="feed_list_item" mid="1"></div></div>'
        c = Mock()
        c._request_with_retries.return_value = SimpleNamespace(status_code=200, text=html,
            url="https://s.weibo.com/weibo", raise_for_status=lambda: None)
        cfg = CrawlConfig("100808abc", "c", window_start=ACTIVITY_START,
                          window_end=ACTIVITY_START + timedelta(days=1), activity_tags=ACTIVITY_TAGS)
        search = ActivityTagSearch(c, cfg)
        search.interval(ACTIVITY_TAGS[0], cfg.window_start, cfg.window_end, "time")
        self.assertEqual(c._request_with_retries.call_count, 1)
        self.assertEqual(len(search.audit), 1)
        self.assertEqual(search.audit[0]["status"], "partial")

    def test_parallel_unrelated_audit_does_not_change_split_result(self):
        card = ('<div id="pl_feedlist_index"><div action-type="feed_list_item" mid="1">'
                '<a class="name" href="//weibo.com/2">A</a>'
                '<p node-type="feed_list_content">hello</p>'
                '<div class="from"><a href="//weibo.com/2/Abc">08月01日</a></div></div></div>')
        c = Mock()
        cfg = CrawlConfig("100808abc", "c", pause_seconds=0, window_start=ACTIVITY_START,
                          window_end=ACTIVITY_START + timedelta(hours=2), activity_tags=ACTIVITY_TAGS)
        search = ActivityTagSearch(c, cfg)
        injected = False
        def respond(_session, _url, **kwargs):
            nonlocal injected
            broad = kwargs["params"]["timescope"] == "custom:2026-07-11-0:2026-07-11-2"
            if not broad and not injected:
                search.audit.append({"status": "partial", "source": "other_parallel_day"})
                injected = True
            return SimpleNamespace(status_code=200, text=card + ('<a class="next">next</a>' if broad else ''),
                                   url="https://s.weibo.com/weibo", raise_for_status=lambda: None)
        c._request_with_retries.side_effect = respond
        search.interval(ACTIVITY_TAGS[0], cfg.window_start, cfg.window_end, "time")
        self.assertEqual(search.audit[-1]["status"], "complete")

    def test_independent_days_use_bounded_parallel_sessions(self):
        cfg = CrawlConfig("100808abc", "c", window_start=ACTIVITY_START,
                          window_end=ACTIVITY_START + timedelta(days=2), activity_tags=ACTIVITY_TAGS)
        c = Mock()
        c._new_session.side_effect = lambda: SimpleNamespace(close=lambda: None)
        search = ActivityTagSearch(c, cfg)
        lock = threading.Lock()
        inflight = peak = 0
        def interval(*args, **kwargs):
            nonlocal inflight, peak
            self.assertIsNotNone(kwargs.get("session"))
            with lock:
                inflight += 1
                peak = max(peak, inflight)
            time.sleep(.01)
            with lock:
                inflight -= 1
            return []
        search.interval = Mock(side_effect=interval)
        search.collect()
        self.assertGreaterEqual(peak, 2)
        self.assertLessEqual(peak, 4)
        self.assertEqual(c._new_session.call_count, 12)

    def test_truncated_card_is_kept_for_detail_verification(self):
        html = '<div id="pl_feedlist_index"><div action-type="feed_list_item" mid="1"><a class="name" href="//weibo.com/2">A</a><p node-type="feed_list_content">truncated</p><div class="from"><a href="//weibo.com/2/Abc">08月01日</a></div></div></div>'
        rows = parse_search_posts(html, ACTIVITY_TAGS[0], require_tag=False)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["activity_tags"], [])
        self.assertFalse(rows[0]["activity_tag"])

    def test_search_checks_each_day_and_sort_even_without_50_pages(self):
        cfg = CrawlConfig("100808abc", "c", window_start=ACTIVITY_START,
                          window_end=ACTIVITY_START + timedelta(days=2), activity_tags=ACTIVITY_TAGS)
        search = ActivityTagSearch(Mock(), cfg)
        search.interval = Mock(return_value=[])
        search.collect()
        self.assertEqual(search.interval.call_count, 12)

    def test_unknown_empty_page_is_partial_not_success(self):
        c = Mock()
        c._request_with_retries.return_value = SimpleNamespace(status_code=200, text="<html>unexpected</html>", url="https://s.weibo.com", raise_for_status=lambda: None)
        search = ActivityTagSearch(c, CrawlConfig("100808abc", "c"))
        search.interval(ACTIVITY_TAGS[0], ACTIVITY_START, ACTIVITY_START + timedelta(hours=1), "time")
        self.assertEqual(search.audit[0]["status"], "partial")


if __name__ == "__main__":
    unittest.main()
