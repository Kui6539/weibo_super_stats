from __future__ import annotations

import unittest
from threading import Barrier, get_ident
from unittest.mock import patch

import requests

from core.crawl_types import CrawlConfig, CrawlError
from core.errors import JobCancelled
from crawler import CommentAuthError, WeiboSuperTopicCrawler


class FakeResponse:
    def __init__(self, payload: dict, status_code: int = 200, text: str | None = None) -> None:
        self._payload = payload
        self.status_code = status_code
        self.text = text if text is not None else str(payload)
        self.url = "https://weibo.com/fake"

    def json(self) -> dict:
        return self._payload


class FakeCommentSession:
    def __init__(self) -> None:
        self.calls: list[dict] = []

    def get(self, _url: str, params=None, headers=None, timeout=None):
        self.calls.append(dict(params or {}))
        if params and params.get("flow") == "0":
            return FakeResponse({"ok": 1, "data": [], "max_id": 0})
        return FakeResponse(
            {
                "ok": 1,
                "data": [
                    {
                        "id": "c1",
                        "like_counts": 8,
                        "created_at": "Mon May 25 00:02:31 +0800 2026",
                        "text": "<span>好耶</span>",
                        "user": {"id": "200", "screen_name": "评论者"},
                        "comments": [
                            {
                                "id": "c2",
                                "like_count": 3,
                                "text_raw": "回复",
                                "user": {"id": "42", "screen_name": "作者"},
                            }
                        ],
                    }
                ],
                "max_id": 0,
            }
        )


class FakeResetThenOkSession:
    def __init__(self) -> None:
        self.calls = 0
        self.closed = 0

    def get(self, _url: str, params=None, headers=None, timeout=None):
        self.calls += 1
        if self.calls == 1:
            raise requests.ConnectionError("connection reset")
        return FakeResponse({"ok": 1}, status_code=200, text="<html>ok</html>")

    def close(self) -> None:
        self.closed += 1


class FakeCommentAuthFailureSession:
    def get(self, _url: str, params=None, headers=None, timeout=None):
        return FakeResponse({"ok": -100})


class FakeNestedReplySession:
    def __init__(self) -> None:
        self.calls: list[dict] = []

    def get(self, _url: str, params=None, headers=None, timeout=None):
        params = dict(params or {})
        self.calls.append(params)
        if params.get("is_mix") == "1":
            return FakeResponse(
                {
                    "ok": 1,
                    "data": [
                        {"id": "c2", "rootid": "c1", "user": {"id": "42", "screen_name": "作者"}},
                        {"id": "c3", "rootid": "c1", "user": {"id": "201", "screen_name": "读者"}},
                    ],
                    "max_id": 0,
                }
            )
        return FakeResponse(
            {
                "ok": 1,
                "data": [
                    {
                        "id": "c1",
                        "user": {"id": "200", "screen_name": "评论者"},
                        "total_number": 2,
                        "comments": [
                            {"id": "c2", "rootid": "c1", "user": {"id": "42", "screen_name": "作者"}}
                        ],
                    }
                ],
                "max_id": 0,
            }
        )


class FakeDualFlowSession:
    def __init__(self) -> None:
        self.calls: list[dict] = []

    def get(self, _url: str, params=None, headers=None, timeout=None):
        params = dict(params or {})
        self.calls.append(params)
        comment_id = "chronological" if params.get("flow") == "1" else "hot"
        return FakeResponse(
            {
                "ok": 1,
                "data": [{"id": comment_id, "user": {"id": comment_id, "screen_name": comment_id}}],
                "max_id": 0,
            }
        )


class CrawlerCommentsTests(unittest.TestCase):
    def test_http_414_retries_same_cursor_before_falling_back(self) -> None:
        crawler = WeiboSuperTopicCrawler("fixture")
        first = FakeResponse({"ok": 1, "data": [{"id": "c1"}], "max_id_str": "next"})
        final = FakeResponse({"ok": 1, "data": [{"id": "c2"}], "max_id": 0})
        with (
            patch.object(crawler.session, "get", side_effect=[first, FakeResponse({}, 414), final]) as get,
            patch("crawler.time.sleep") as sleep,
        ):
            result = crawler._analyze_comments("post", "author", 0, 2)
        self.assertEqual(result["status"], "complete")
        self.assertEqual(result["captured_count"], 2)
        self.assertEqual([c.kwargs["params"].get("max_id") for c in get.call_args_list], [None, "next", "next"])
        self.assertEqual(result["flows_used"], ["1"])
        sleep.assert_called_once()
        self.assertGreater(sleep.call_args.args[0], 0)

    def test_persistent_http_414_is_bounded_and_audited_even_when_no_comments_return(self) -> None:
        stages = {}
        crawler = WeiboSuperTopicCrawler("fixture", stage_callback=stages.__setitem__)
        post = {"post_id": "post", "author_id": "author", "comments": 1}
        with (
            patch.object(crawler.session, "get", return_value=FakeResponse({}, 414)) as get,
            patch("crawler.time.sleep"),
        ):
            crawler.enrich_score_fields([post], CrawlConfig("topic", "fixture"))
        self.assertEqual(get.call_count, 6)
        with self.assertRaises(CrawlError):
            crawler._validate_comment_analysis_health([post])
        audit = stages["comment_coverage"][0]
        self.assertEqual(audit["status"], "not_collected")
        self.assertIn("HTTP 414", audit["errors"][0])
        other = {"post_id": "ok", "author_id": "u", "comments": 20, "all_comments_data": [{}] * 20}
        crawler._validate_comment_analysis_health([post, other])
        self.assertTrue(any("1 条帖子的评论未能采集" in warning for warning in crawler.warnings))

    def test_414_burst_deduplicates_only_failing_fallback_retries_and_expires(self):
        from core.quality import integrity
        crawler = WeiboSuperTopicCrawler("fixture")
        self.addCleanup(crawler.session.close)
        posts = [dict(post_id=str(i), author_id="a", comments=1) for i in range(4)]
        cfg = CrawlConfig("topic", "fixture", comment_workers=1)
        with (
            patch.object(crawler.session, "get", return_value=FakeResponse({}, 414)) as get,
            patch("crawler.time.sleep"),
            patch("crawler.time.monotonic", return_value=10) as clock,
        ):
            crawler.enrich_score_fields(posts, cfg)
            calls = [c.kwargs["params"] for c in get.call_args_list]
            self.assertEqual(len(calls), 6 + 6 + 4 + 4)
            for i in range(4):
                expected = ["1", "1", "0", "0", "", ""] if i < 2 else ["1", "1", "0", ""]
                self.assertEqual([p.get("flow", "") for p in calls if p["id"] == str(i)], expected)
            self.assertEqual(integrity(posts)["comment_http_414"], 4)
            self.assertTrue(all("HTTP 414" in post["comment_analysis_error"] for post in posts))
            for reply, cursor in ((True, "0"), (False, "42")):
                get.reset_mock()
                crawler._fetch_comment_page_for_flow(crawler.session, "3", "a", cursor, "0", "", reply)
                self.assertEqual(get.call_count, 2)
            clock.return_value = 41
            get.reset_mock()
            crawler.enrich_score_fields([posts[0]], cfg)
            self.assertEqual(get.call_count, 6)

    def test_single_scoring_pass_preserves_zero_comment_and_missing_id_fallbacks(self):
        from modules.crawler_scoring import calculate_score_values
        crawler = WeiboSuperTopicCrawler("fixture")
        self.addCleanup(crawler.session.close)
        posts = [dict(post_id="a", author_id="u", comments=1, likes=10),
                 dict(post_id="b", comments=1, likes=10), dict(post_id="c", comments=0, likes=10)]
        with (
            patch.object(crawler.session, "get", return_value=FakeResponse(
                {"ok": 1, "data": [{"id": "c1", "user": {"id": "person"}}], "max_id": 0})),
            patch("crawler.calculate_score_values", wraps=calculate_score_values) as score,
        ):
            crawler.enrich_score_fields(posts, CrawlConfig("topic", "fixture"))
        self.assertEqual(score.call_count, len(posts))
        self.assertTrue(posts[0]["comment_analysis_done"])
        self.assertFalse(posts[1]["comment_analysis_done"])
        self.assertTrue(posts[2]["comment_analysis_done"])
        self.assertEqual(posts[0]["score"], posts[1]["score"])
        self.assertGreater(posts[1]["score"], posts[2]["score"])

    def test_cancel_during_backoff_interrupts_workers_and_skips_fallback(self) -> None:
        crawler = WeiboSuperTopicCrawler("fixture")
        cancelled = False

        def check_cancelled():
            if cancelled:
                raise JobCancelled()

        def cancel(_seconds):
            nonlocal cancelled
            cancelled = True

        crawler.cancel_checker = check_cancelled
        posts = [{"post_id": str(n), "author_id": "a", "comments": 1} for n in range(20)]
        with (
            patch("crawler.requests.Session.get", return_value=FakeResponse({}, 414)) as get,
            patch("crawler.time.sleep", side_effect=cancel),
            self.assertRaises(JobCancelled),
        ):
            crawler.enrich_score_fields(posts, CrawlConfig("topic", "fixture", comment_workers=2))
        self.assertLessEqual(get.call_count, 2)
        self.assertTrue(all(not p.get("comment_analysis_attempted") for p in posts))

    def test_parallel_comment_posts_reuse_connections_and_isolate_cookies(self) -> None:
        crawler = WeiboSuperTopicCrawler(cookie="SUB=abc")
        self.addCleanup(crawler.session.close)
        sessions = []
        first_pair = Barrier(2)
        test = self

        class Session(FakeCommentSession):
            def __init__(self) -> None:
                super().__init__()
                self.cookies = requests.cookies.RequestsCookieJar()
                self.closed = False
                self.owner = get_ident()
                sessions.append(self)

            def get(self, _url, params=None, headers=None, timeout=None):
                test.assertEqual(self.owner, get_ident())
                if not self.calls:
                    first_pair.wait(timeout=5)
                test.assertIsNone(self.cookies.get("response"))
                self.cookies.set("response", params["id"])
                return super().get(_url, params, headers, timeout)

            def close(self) -> None:
                self.closed = True

        posts = [{"post_id": str(n), "author_id": "42", "comments": 2} for n in range(1, 9)]
        with patch.object(crawler, "_new_session", side_effect=Session):
            crawler.enrich_score_fields(posts, CrawlConfig("topic", "fixture", comment_workers=2))

        self.assertEqual(len(sessions), 2)
        self.assertEqual({call["id"] for session in sessions for call in session.calls}, {p["post_id"] for p in posts})
        self.assertEqual(sum(len(session.calls) for session in sessions), len(posts))
        self.assertTrue(all(session.closed for session in sessions))
        self.assertTrue(all(post["comment_analysis_done"] and len(post["all_comments_data"]) == 2 for post in posts))

    def test_super_index_fetch_retries_connection_reset(self) -> None:
        crawler = WeiboSuperTopicCrawler(cookie="SUB=abc")
        session = FakeResetThenOkSession()
        crawler.session = session  # type: ignore[assignment]

        html = crawler._fetch_super_index_page("https://weibo.com/p/100808abc/super_index", 1)

        self.assertEqual(html, "<html>ok</html>")
        self.assertEqual(session.calls, 2)
        self.assertEqual(session.closed, 1)

    def test_empty_comment_cache_is_invalid_when_post_has_comments(self) -> None:
        crawler = WeiboSuperTopicCrawler(
            cookie="SUB=abc",
            comment_cache_reader=lambda _post_id: {"author_replies": 0, "top_comments": [], "all_comments": []},
        )

        self.assertIsNone(crawler._read_comment_cache("123", expected_total_comments=5))

    def test_legacy_comment_cache_is_refetched(self) -> None:
        crawler = WeiboSuperTopicCrawler(
            cookie="SUB=abc",
            comment_cache_reader=lambda _post_id: {
                "author_replies": 0,
                "top_comments": [{"comment_id": "1"}],
                "all_comments": [{"comment_id": "1"}],
            },
        )

        self.assertIsNone(crawler._read_comment_cache("123", expected_total_comments=1))

    def test_analyze_comments_prefers_full_flow_and_parses_comments(self) -> None:
        crawler = WeiboSuperTopicCrawler(cookie="SUB=abc")
        session = FakeCommentSession()

        result = crawler._analyze_comments(
            post_id="123",
            author_id="42",
            page_limit=1,
            expected_total_comments=2,
            referer_url="https://weibo.com/42/Rabc",
            session=session,  # type: ignore[arg-type]
        )

        self.assertEqual(len(session.calls), 1)
        self.assertEqual(session.calls[0]["flow"], "1")
        self.assertEqual(session.calls[0]["uid"], "42")
        self.assertEqual(session.calls[0]["fetch_level"], "0")
        self.assertEqual(result["author_replies"], 1)
        self.assertEqual(result["top_comments"][0]["user_name"], "评论者")
        self.assertEqual(result["top_comments"][0]["text"], "好耶")
        self.assertEqual(result["schema_version"], 4)
        self.assertEqual(result["captured_count"], 2)
        self.assertEqual(result["author_comment_count"], 1)
        self.assertEqual(result["non_author_comments"], 1)

    def test_analyze_comments_fetches_hidden_nested_replies(self) -> None:
        crawler = WeiboSuperTopicCrawler(cookie="SUB=abc")
        session = FakeNestedReplySession()

        result = crawler._analyze_comments(
            post_id="123",
            author_id="42",
            page_limit=2,
            expected_total_comments=3,
            session=session,  # type: ignore[arg-type]
        )

        self.assertEqual(result["captured_count"], 3)
        self.assertEqual(result["author_replies"], 1)
        self.assertTrue(any(call.get("is_mix") == "1" for call in session.calls))

    def test_analyze_comments_unions_full_and_hot_flows_when_needed(self) -> None:
        crawler = WeiboSuperTopicCrawler(cookie="SUB=abc")
        session = FakeDualFlowSession()

        result = crawler._analyze_comments(
            post_id="123",
            author_id="42",
            page_limit=1,
            expected_total_comments=2,
            session=session,  # type: ignore[arg-type]
        )

        self.assertEqual(result["captured_count"], 2)
        self.assertEqual(result["flows_used"], ["1", "0"])

    def test_comment_auth_failure_is_reported_immediately(self) -> None:
        crawler = WeiboSuperTopicCrawler(cookie="SUB=abc")

        with self.assertRaises(CommentAuthError):
            crawler._analyze_comments(
                post_id="123",
                author_id="42",
                page_limit=3,
                expected_total_comments=2,
                referer_url="https://weibo.com/42/Rabc",
                session=FakeCommentAuthFailureSession(),  # type: ignore[arg-type]
            )

    def test_empty_comment_analysis_cannot_silently_generate_empty_board(self) -> None:
        crawler = WeiboSuperTopicCrawler(cookie="SUB=abc")
        crawler._comment_auth_failed.set()

        with self.assertRaisesRegex(CrawlError, "ok=-100"):
            crawler._validate_comment_analysis_health(
                [
                    {
                        "post_id": "123",
                        "author_id": "42",
                        "comments": 2,
                        "comment_analysis_done": False,
                        "comment_analysis_error": "评论接口返回 ok=-100",
                    }
                ]
            )


if __name__ == "__main__":
    unittest.main()
