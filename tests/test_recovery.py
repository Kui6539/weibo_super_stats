from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from core.cache import CACHE_ROOT_ENV, CacheStore
from core.recovery import build_recovery_suggestions, classify_error, recovery_suggestions_for_status
from core.crawl_types import CrawlConfig, CrawlError
from core.job import CrawlJob


class RecoveryTests(unittest.TestCase):
    def test_failed_job_records_stage_and_location_without_raw_request_data(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, patch("core.job.console_log"), \
                patch.dict("os.environ", {CACHE_ROOT_ENV: str(Path(tmp) / ".project_cache")}), \
                patch("core.job.WeiboSuperTopicCrawler") as factory:
            factory.return_value.crawl.side_effect = CrawlError("HTTP 414 cookie=fixture_secret 私人正文")
            job = CrawlJob(CrawlConfig("100808abc", "fixture_secret"), Path(tmp))
            job._run()
            self.assertEqual(job.status, "failed")
            self.assertIsNotNone(job.run_dir)
            raw = (CacheStore(job.run_dir).cache_dir / "run_failure.json").read_text(encoding="utf-8")
            self.assertNotIn("fixture_secret", raw)
            self.assertNotIn("私人正文", raw)
            detail = json.loads(raw)
            self.assertEqual(detail["stage"], "crawl")
            self.assertEqual(detail["http_status"], 414)
            self.assertEqual(detail["type"], "CrawlError")
            self.assertTrue(detail["locations"])

    def test_cookie_error_suggestion(self) -> None:
        self.assertEqual(classify_error("Cookie 失效"), "cookie")
        suggestions = build_recovery_suggestions("Cookie 失效")
        self.assertTrue(any("Cookie" in item["title"] for item in suggestions))

    def test_visitor_network_file_and_cache_suggestions(self) -> None:
        self.assertEqual(classify_error("微博返回访客验证页面"), "visitor")
        self.assertEqual(classify_error("timeout 网络超时"), "network")
        self.assertEqual(classify_error("Word 文件被占用 PermissionError"), "file_locked")
        self.assertEqual(classify_error("cache 缓存缺失"), "cache")

    def test_status_suggestions(self) -> None:
        failed = recovery_suggestions_for_status({"status": "failed", "error": "Excel 文件被占用"})
        self.assertTrue(failed)
        cancelled = recovery_suggestions_for_status({"status": "cancelled"})
        self.assertEqual(cancelled[0]["title"], "任务已取消")


if __name__ == "__main__":
    unittest.main()
