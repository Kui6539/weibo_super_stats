from __future__ import annotations

import unittest
from datetime import datetime
from unittest.mock import patch

from core.crawl_types import CrawlConfig
from crawler import WeiboSuperTopicCrawler
from modules.weibo_chaohua_api import (
    initial_chaohua_params,
    is_latest_chaohua_flow,
    next_chaohua_params,
    parse_chaohua_posts_from_json,
    parse_chaohua_status,
)


class FakeResponse:
    def __init__(self, text: str = "", json_data: dict | None = None, status_code: int = 200) -> None:
        self.text = text
        self._json_data = json_data
        self.status_code = status_code
        self.url = "https://weibo.com/fake"

    def json(self) -> dict:
        if self._json_data is None:
            raise ValueError("no json")
        return self._json_data


class FakeSession:
    def __init__(self, api_payload: dict | list[dict]) -> None:
        self.headers: dict[str, str] = {}
        self.api_payloads = api_payload if isinstance(api_payload, list) else [api_payload]
        self.api_index = 0
        self.calls: list[tuple[str, dict | None]] = []

    def get(self, url: str, params=None, headers=None, timeout=None):
        self.calls.append((url, params))
        if "ajax_proxy/chaohua/page" in url:
            payload = self.api_payloads[min(self.api_index, len(self.api_payloads) - 1)]
            self.api_index += 1
            return FakeResponse(json_data=payload)
        return FakeResponse("<!doctype html><html><title>Weibo</title><div id='app'></div></html>")


class NoopCrawler(WeiboSuperTopicCrawler):
    def hydrate_full_text_posts(self, posts, max_workers=1):
        return None

    def enrich_score_fields(self, posts, config):
        return None

    def _recalibrate_time_weight(self, posts, config):
        return None

    def _ensure_candidate_comment_analysis(self, posts, config):
        return False

    def _collect_secondary_chaohua_posts(self, *args, **kwargs):
        return []


class MultiFlowNoopCrawler(NoopCrawler):
    def _collect_secondary_chaohua_posts(self, *args, **kwargs):
        return WeiboSuperTopicCrawler._collect_secondary_chaohua_posts(self, *args, **kwargs)


class DiscoveryRegressionTests(unittest.TestCase):
    def test_monthly_detects_repeating_cursor_cycles_but_allows_duplicate_items_with_new_cursors(self):
        post = chaohua_status("1001", "Mon May 25 00:02:31 +0800 2026")
        cfg = CrawlConfig("100808abc", "SUB=fixture", pause_seconds=0, report_mode="monthly",
                          window_start=datetime(2026, 5, 1), window_end=datetime(2026, 6, 1))
        for loop in (False, True):
            pages = []
            for number in range(12):
                page = chaohua_payload_for_statuses([post])
                page["moreInfo"]["params"]["since_id"] = str(number % 2 if loop else number)
                pages.append(page)
            pages.append(chaohua_payload_for_statuses([post], has_more=False))
            crawler = NoopCrawler("fixture")
            crawler.session = FakeSession(pages)
            result = crawler.crawl(cfg)
            self.assertEqual(len(result), 1)
            self.assertEqual(any("翻页参数" in message for message in crawler.warnings), loop)
            self.assertEqual(crawler.session.api_index, 7 if loop else 13)

    def test_paging_counts_network_time_toward_the_user_interval_in_both_flows(self):
        crawler = MultiFlowNoopCrawler("SUB=fixture")
        clock = 0.0
        starts = {"feed": [], "recommend": []}

        def advance(seconds):
            nonlocal clock
            clock += seconds

        def fetch(_topic_id, params):
            flow = params["flowId"].split("_-_")[-1]
            starts[flow].append(clock)
            page = len(starts[flow])
            advance(0.4 if page == 1 else 1.2)
            post = chaohua_status(f"{flow}{page}", "Mon May 25 00:02:31 +0800 2026")
            return chaohua_payload_for_statuses([post], has_more=page < 3, flow=flow)

        config = CrawlConfig("100808abc", "SUB=fixture", pause_seconds=1,
                             window_start=datetime(2026, 5, 24), window_end=datetime(2026, 5, 26))
        with (
            patch.object(crawler, "_fetch_super_index_page", return_value="<html></html>"),
            patch.object(crawler, "_fetch_chaohua_page", side_effect=fetch),
            patch("crawler.time.monotonic", side_effect=lambda: clock),
            patch("crawler.time.sleep", side_effect=advance),
        ):
            rows = crawler.crawl(config)
        self.assertEqual(len(rows), 6)
        for times in starts.values():
            self.assertAlmostEqual(times[1] - times[0], 1.0)
            self.assertAlmostEqual(times[2] - times[1], 1.2)

        self.assertEqual([r["page"] for r in crawler.page_timings], [1, 1, 2, 3, 1, 2, 3])
        self.assertEqual([r["seconds"] for r in crawler.page_timings[-3:]], [0.4, 1.2, 1.2])
        self.assertEqual(crawler.page_timings[-1]["flow"], "推荐补充流")

    def test_page_retry_and_failure_are_diagnosable_without_request_parameters(self):
        import requests
        from core.errors import JobCancelled
        from unittest.mock import Mock
        crawler = WeiboSuperTopicCrawler("fixture")
        self.addCleanup(crawler.session.close)
        crawler.stage_progress = Mock()
        with (
            patch.object(crawler.session, "get", side_effect=[
                requests.Timeout("private-value"), FakeResponse(status_code=503), FakeResponse(json_data={}),
                JobCancelled(),
            ]),
            patch("crawler.time.sleep"),
        ):
            crawler._timed_page("推荐补充流", 7, crawler._fetch_chaohua_page, "private-value", {})
            with self.assertRaises(JobCancelled):
                crawler._timed_page("推荐补充流", 8, crawler._fetch_chaohua_page, "private-value", {})
        first, second = crawler.page_timings
        self.assertEqual(first["retries"], 2)
        self.assertEqual([r["outcome"] for r in first["attempts"]], ["Timeout", "HTTP 503", "HTTP 200"])
        self.assertEqual(second["error"], "JobCancelled")
        self.assertNotIn("private-value", str(crawler.page_timings))
        self.assertIn("推荐补充流第 7 页", crawler.stage_progress.call_args.args[3])
        self.assertIsNone(crawler._active_page)
        import tempfile
        from pathlib import Path
        from core.cache import CacheStore
        from core.job import CrawlJob
        with tempfile.TemporaryDirectory() as tmp:
            store = CacheStore(Path(tmp))
            job = CrawlJob(CrawlConfig("100808abc", "fixture"), Path(tmp))
            job._finish_crawl(crawler, store)
            self.assertEqual(store.read_stage("page_timings"), crawler.page_timings)

    def test_media_metadata_is_not_itself_video_evidence(self):
        for raw in ({"mix_media_info": {"items": [{"type": "pic"}]}},
                    {"mix_media_info": {}}, {"page_info": {"media_info": {}}}):
            self.assertFalse(parse_chaohua_status(raw)["has_video"])
        mixed = parse_chaohua_status({"mix_media_info": {"items": [{"type": "video"}, {"type": "pic"}]}})
        self.assertTrue(mixed["has_video"])
        self.assertEqual(mixed["standalone_image_count"], 1)

    def test_recommendation_overlap_does_not_stop_before_new_posts(self):
        from modules.post_normalizer import post_identity_keys
        statuses = [chaohua_status(str(i), "Mon May 25 00:02:31 +0800 2026") for i in range(1, 27)]
        payloads = [chaohua_payload_for_statuses([s], flow="recommend") for s in statuses]
        payloads[-1].pop("moreInfo", None)
        c = MultiFlowNoopCrawler("SUB=fixture")
        c.session = FakeSession(payloads)
        known = {k for s in statuses[:-1] for k in post_identity_keys(parse_chaohua_status(s))}
        cfg = CrawlConfig("100808abc", "SUB=fixture", pause_seconds=0)
        rows = c._collect_secondary_chaohua_posts("100808abc", cfg, datetime(2026, 5, 24),
                                                 datetime(2026, 5, 26), 0, known, 30)
        self.assertEqual([p["post_id"] for p in rows], ["26"])

    def test_weekly_respects_page_limit_above_eighty(self):
        payloads = [chaohua_payload_for_statuses([chaohua_status(str(i), "Mon May 25 00:02:31 +0800 2026")])
                    for i in range(1, 83)]
        payloads[-1].pop("moreInfo", None)
        c = NoopCrawler("SUB=fixture")
        c.session = FakeSession(payloads)
        rows = c.crawl(CrawlConfig("100808abc", "SUB=fixture", max_pages=100, pause_seconds=0,
                                  window_start=datetime(2026, 5, 24), window_end=datetime(2026, 5, 26)))
        self.assertEqual(len(rows), 82)


class FlowAwareFakeSession(FakeSession):
    def __init__(self, latest_payload: dict, recommend_payload: dict) -> None:
        super().__init__([])
        self.latest_payload = latest_payload
        self.recommend_payload = recommend_payload

    def get(self, url: str, params=None, headers=None, timeout=None):
        self.calls.append((url, params))
        if "ajax_proxy/chaohua/page" in url:
            self.api_index += 1
            flow_id = str((params or {}).get("flowId") or "")
            payload = self.recommend_payload if flow_id.endswith("_-_recommend") else self.latest_payload
            return FakeResponse(json_data=payload)
        return FakeResponse("<!doctype html><html><title>Weibo</title><div id='app'></div></html>")


def chaohua_payload() -> dict:
    return {
        "header": {"data": {"nick": "warma"}},
        "items": [
            {
                "category": "feed",
                "data": {
                    "mid": "5302250743532814",
                    "idstr": "5302250743532814",
                    "mblogid": "R0WyeeP2S",
                    "created_at": "Mon May 25 00:02:31 +0800 2026",
                    "text": "hello from chaohua",
                    "reposts_count": 1,
                    "comments_count": 2,
                    "attitudes_count": 3,
                    "pic_infos": {
                        "abc": {
                            "large": {"url": "https://wx1.sinaimg.cn/large/abc.jpg"},
                        }
                    },
                    "user": {"id": 10001, "screen_name": "tester"},
                },
            }
        ],
        "moreInfo": {"params": {"since_id": '{"max_id":1}', "count": 15}},
    }


def chaohua_payload_for_statuses(statuses: list[dict], has_more: bool = True, flow: str = "feed") -> dict:
    payload = {
        "header": {"data": {"nick": "warma"}},
        "pageData": {"flowId": f"100808abc_-_{flow}"},
        "items": [{"category": "feed", "data": status} for status in statuses],
    }
    if has_more:
        payload["moreInfo"] = {
            "params": {
                "since_id": '{"max_id":1}',
                "count": 15,
                "page_common_ext": f"topicPrompt:1|page:{flow}=1|hide_page:1",
            }
        }
    return payload


def chaohua_status(post_id: str, created_at: str, text: str = "hello") -> dict:
    return {
        "mid": post_id,
        "idstr": post_id,
        "mblogid": f"R{post_id}",
        "created_at": created_at,
        "text": text,
        "reposts_count": 1,
        "comments_count": 2,
        "attitudes_count": 3,
        "user": {"id": 10001, "screen_name": "tester"},
    }


class ChaohuaApiFallbackTests(unittest.TestCase):
    def test_parse_chaohua_json_posts(self) -> None:
        posts = parse_chaohua_posts_from_json(chaohua_payload())

        self.assertEqual(len(posts), 1)
        post = posts[0]
        self.assertEqual(post["post_id"], "5302250743532814")
        self.assertEqual(post["author_id"], "10001")
        self.assertEqual(post["user_name"], "tester")
        self.assertEqual(post["publish_time"], "2026-05-25 00:02")
        self.assertEqual(post["post_url"], "https://weibo.com/10001/R0WyeeP2S")
        self.assertEqual(post["engagement_total"], 6)
        self.assertIn("abc.jpg", post["original_image_urls"])

    def test_parse_chaohua_json_deduplicates_by_mblogid(self) -> None:
        first = chaohua_status("1001", "Mon May 25 00:02:31 +0800 2026")
        second = chaohua_status("1002", "Mon May 25 00:02:31 +0800 2026")
        second["mblogid"] = first["mblogid"]

        posts = parse_chaohua_posts_from_json(chaohua_payload_for_statuses([first, second]))

        self.assertEqual(len(posts), 1)
        self.assertEqual(posts[0]["post_id"], "1001")

    def test_next_params_force_latest_flow_id(self) -> None:
        payload = chaohua_payload()
        payload["moreInfo"]["params"]["flowId"] = "100808abc_-_recommend"

        params = next_chaohua_params("100808abc", payload)

        self.assertEqual(params["flowId"], "100808abc_-_feed")
        self.assertEqual(params["count"], 15)

    def test_initial_params_request_latest_flow(self) -> None:
        self.assertEqual(initial_chaohua_params("100808abc"), {"flowId": "100808abc_-_feed"})

    def test_params_can_request_recommend_supplement_flow(self) -> None:
        self.assertEqual(
            initial_chaohua_params("100808abc", flow="recommend"),
            {"flowId": "100808abc_-_recommend"},
        )
        params = next_chaohua_params("100808abc", chaohua_payload(), flow="recommend")
        self.assertEqual(params["flowId"], "100808abc_-_recommend")

    def test_crawl_unions_latest_and_recommend_flows(self) -> None:
        latest = chaohua_payload_for_statuses(
            [chaohua_status("1001", "Mon May 25 00:02:31 +0800 2026")],
            has_more=False,
        )
        recommend = chaohua_payload_for_statuses(
            [chaohua_status("1002", "Mon May 25 00:03:31 +0800 2026")],
            has_more=False,
            flow="recommend",
        )
        crawler = MultiFlowNoopCrawler(cookie="SUB=abc")
        crawler.session = FlowAwareFakeSession(latest, recommend)  # type: ignore[assignment]
        config = CrawlConfig(
            super_topic="https://weibo.com/p/100808abc/super_index",
            cookie="SUB=abc",
            max_pages=3,
            pause_seconds=0,
            window_start=datetime(2026, 5, 24),
            window_end=datetime(2026, 5, 26),
        )

        posts = crawler.crawl(config)

        self.assertEqual({post["post_id"] for post in posts}, {"1001", "1002"})

    def test_latest_flow_detection_uses_page_data_or_cursor_metadata(self) -> None:
        self.assertTrue(is_latest_chaohua_flow({"pageData": {"flowId": "100808abc_-_feed"}}))
        self.assertTrue(
            is_latest_chaohua_flow(
                {"moreInfo": {"params": {"page_common_ext": "topicPrompt:1|page:feed=2|hide_page:2"}}}
            )
        )
        self.assertFalse(is_latest_chaohua_flow({"pageData": {"flowId": "100808abc_-_recommend"}}))

    def test_crawl_falls_back_to_chaohua_api_when_fm_view_missing(self) -> None:
        crawler = NoopCrawler(cookie="SUB=abc")
        fake_session = FakeSession(chaohua_payload())
        crawler.session = fake_session  # type: ignore[assignment]
        config = CrawlConfig(
            super_topic="https://weibo.com/p/100808abc/super_index",
            cookie="SUB=abc",
            max_pages=1,
            pause_seconds=0,
            window_start=datetime(2026, 5, 24),
            window_end=datetime(2026, 5, 26),
        )

        posts = crawler.crawl(config)

        self.assertEqual(len(posts), 1)
        self.assertEqual(posts[0]["post_id"], "5302250743532814")
        self.assertTrue(any("ajax_proxy/chaohua/page" in url for url, _params in fake_session.calls))

    def test_crawl_deduplicates_repeated_pages_without_early_stop(self) -> None:
        payload = chaohua_payload_for_statuses(
            [chaohua_status("5302250743532814", "Mon May 25 00:02:31 +0800 2026")]
        )
        crawler = NoopCrawler(cookie="SUB=abc")
        fake_session = FakeSession([payload])
        crawler.session = fake_session  # type: ignore[assignment]
        config = CrawlConfig(
            super_topic="https://weibo.com/p/100808abc/super_index",
            cookie="SUB=abc",
            max_pages=3,
            pause_seconds=0,
            window_start=datetime(2026, 5, 24),
            window_end=datetime(2026, 5, 26),
        )

        posts = crawler.crawl(config)

        self.assertEqual(len(posts), 1)
        self.assertEqual(fake_session.api_index, 3)

    def test_crawl_deduplicates_repeated_posts_with_different_mid(self) -> None:
        first = chaohua_payload_for_statuses([chaohua_status("1001", "Mon May 25 00:02:31 +0800 2026")])
        duplicate = chaohua_status("1002", "Mon May 25 00:02:31 +0800 2026")
        duplicate["mblogid"] = "R1001"
        second = chaohua_payload_for_statuses([duplicate], has_more=False)
        crawler = NoopCrawler(cookie="SUB=abc")
        fake_session = FakeSession([first, second])
        crawler.session = fake_session  # type: ignore[assignment]
        config = CrawlConfig(
            super_topic="https://weibo.com/p/100808abc/super_index",
            cookie="SUB=abc",
            max_pages=2,
            pause_seconds=0,
            window_start=datetime(2026, 5, 24),
            window_end=datetime(2026, 5, 26),
        )

        posts = crawler.crawl(config)

        self.assertEqual(len(posts), 1)

    def test_latest_flow_does_not_treat_duplicate_window_posts_as_empty_pages(self) -> None:
        payload = chaohua_payload_for_statuses(
            [chaohua_status("5302250743532814", "Mon May 25 00:02:31 +0800 2026")]
        )
        crawler = NoopCrawler(cookie="SUB=abc")
        fake_session = FakeSession([payload])
        crawler.session = fake_session  # type: ignore[assignment]
        config = CrawlConfig(
            super_topic="https://weibo.com/p/100808abc/super_index",
            cookie="SUB=abc",
            max_pages=80,
            pause_seconds=0,
            window_start=datetime(2026, 5, 24),
            window_end=datetime(2026, 5, 26),
        )

        posts = crawler.crawl(config)

        self.assertEqual(len(posts), 1)
        self.assertEqual(fake_session.api_index, 80)

    def test_crawl_keeps_low_hit_pages_until_max_pages(self) -> None:
        payloads = []
        for page in range(1, 30):
            statuses = [
                chaohua_status(f"{page}001", "Mon May 25 00:02:31 +0800 2026"),
                chaohua_status(f"{page}002", "Mon May 25 00:03:31 +0800 2026"),
            ]
            statuses.extend(
                chaohua_status(f"{page}{index:03d}", "Wed May 27 00:02:31 +0800 2026")
                for index in range(3, 16)
            )
            payloads.append(chaohua_payload_for_statuses(statuses))
        crawler = NoopCrawler(cookie="SUB=abc")
        fake_session = FakeSession(payloads)
        crawler.session = fake_session  # type: ignore[assignment]
        config = CrawlConfig(
            super_topic="https://weibo.com/p/100808abc/super_index",
            cookie="SUB=abc",
            max_pages=12,
            pause_seconds=0,
            window_start=datetime(2026, 5, 24),
            window_end=datetime(2026, 5, 26),
        )

        posts = crawler.crawl(config)

        self.assertEqual(fake_session.api_index, 12)
        self.assertEqual(len(posts), 24)

    def test_crawl_latest_flow_stops_after_five_pages_without_window_hits(self) -> None:
        payloads = [chaohua_payload_for_statuses([chaohua_status("1001", "Mon May 25 00:02:31 +0800 2026")])]
        for page in range(2, 7):
            payloads.append(
                chaohua_payload_for_statuses(
                    [chaohua_status(f"{page}{index:03d}", "Mon May 18 00:02:31 +0800 2026") for index in range(15)]
                )
            )
        crawler = NoopCrawler(cookie="SUB=abc")
        fake_session = FakeSession(payloads)
        crawler.session = fake_session  # type: ignore[assignment]
        config = CrawlConfig(
            super_topic="https://weibo.com/p/100808abc/super_index",
            cookie="SUB=abc",
            max_pages=80,
            pause_seconds=0,
            window_start=datetime(2026, 5, 24),
            window_end=datetime(2026, 5, 26),
        )

        posts = crawler.crawl(config)

        self.assertEqual(fake_session.api_index, 6)
        self.assertEqual(len(posts), 1)

    def test_crawl_latest_flow_does_not_stop_before_historical_window(self) -> None:
        payloads = []
        for page in range(1, 7):
            payloads.append(
                chaohua_payload_for_statuses(
                    [chaohua_status(f"{page}001", "Wed May 27 00:02:31 +0800 2026")]
                )
            )
        payloads.append(
            chaohua_payload_for_statuses(
                [chaohua_status("7001", "Mon May 25 00:02:31 +0800 2026")],
                has_more=False,
            )
        )
        crawler = NoopCrawler(cookie="SUB=abc")
        fake_session = FakeSession(payloads)
        crawler.session = fake_session  # type: ignore[assignment]
        config = CrawlConfig(
            super_topic="https://weibo.com/p/100808abc/super_index",
            cookie="SUB=abc",
            max_pages=20,
            pause_seconds=0,
            window_start=datetime(2026, 5, 24),
            window_end=datetime(2026, 5, 26),
        )

        posts = crawler.crawl(config)

        self.assertEqual(fake_session.api_index, 7)
        self.assertEqual([post["post_id"] for post in posts], ["7001"])

    def test_monthly_crawl_has_no_page_cap_and_stops_after_month_start(self) -> None:
        payloads = [
            chaohua_payload_for_statuses(
                [chaohua_status(f"{page:04d}", "Wed Jul 15 00:02:31 +0800 2026")]
            )
            for page in range(1, 82)
        ]
        payloads.extend(
            chaohua_payload_for_statuses(
                [chaohua_status(f"{offset}001", f"{day} Jun {30 - offset:02d} 00:02:31 +0800 2026")]
            )
            for offset, day in enumerate(("Tue", "Mon", "Sun", "Sat", "Fri"), start=1)
        )
        crawler = NoopCrawler(cookie="SUB=abc")
        fake_session = FakeSession(payloads)
        crawler.session = fake_session  # type: ignore[assignment]
        config = CrawlConfig(
            super_topic="https://weibo.com/p/100808abc/super_index",
            cookie="SUB=abc",
            max_pages=0,
            pause_seconds=0,
            window_start=datetime(2026, 7, 1),
            window_end=datetime(2026, 8, 1),
            report_mode="monthly",
            report_month="2026-07",
        )

        posts = crawler.crawl(config)

        self.assertEqual(fake_session.api_index, 86)
        self.assertEqual(len(posts), 81)


if __name__ == "__main__":
    unittest.main()
