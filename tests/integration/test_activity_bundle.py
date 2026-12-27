from __future__ import annotations

import json
import tempfile
import unittest
from zipfile import ZipFile
from pathlib import Path
from unittest.mock import Mock, patch

from core.cache import CacheStore
from core.crawl_types import CrawlConfig
from core.job import CrawlJob
from core.output_cleanup import _manifest_output_paths
from export.reexport import reexport_from_cache
from modules.activity_rules import ACTIVITY_TAGS, ACTIVITY_START, ACTIVITY_END, apply_activity_scores
from modules.activity_stats import build_activity_comment_leaderboards


class ActivityBundleTests(unittest.TestCase):
    def test_activity_image_restore_includes_comments_beyond_top_three(self):
        from export.reexport import _restore_image_paths_from_manifest
        post = dict(post_id="p", download_all_comment_images=True, all_comments_data=[
            dict(comment_id=str(i), image_urls=f"https://example.com/{i}.jpg") for i in range(6)])
        manifest = {"success": [dict(post_id="p", type="comment_image", url=f"https://example.com/{i}.jpg",
            local_path=f"images/comment_{i}.jpg") for i in range(6)]}
        with tempfile.TemporaryDirectory() as tmp:
            restored = _restore_image_paths_from_manifest(Path(tmp), [post], manifest)[0]
            self.assertEqual(restored["downloaded_comment_image_count"], 6)
            self.assertTrue(restored["all_comments_data"][5]["image_local_paths"].endswith("comment_5.jpg"))

    def test_activity_job_and_offline_reexport_preserve_full_scope_and_both_divisions(self):
        entries = [dict(post_id="1", author_id="a", user_name="甲", activity_tags=[ACTIVITY_TAGS[0]], base_score=5),
                   dict(post_id="2", author_id="a", user_name="甲", activity_tags=[ACTIVITY_TAGS[1]], base_score=9)]
        apply_activity_scores(entries)
        ordinary = dict(post_id="3", author_id="b", all_comments_data=[dict(comment_id="11", user_id="r", text="普通超话帖的评论")])
        c = Mock()
        c.crawl.return_value = entries
        c.topic_name = "warma"
        c.report_title = "暑期活动"
        c.warnings = ["测试覆盖提示"]
        c.activity_comment_posts = [*entries, ordinary]
        c.activity_review_candidates = []
        c.activity_coverage = {"status": "needs_review", "entry_count": 2, "comment_scope_post_count": 3}
        c.activity_audit = []
        c.activity_leaderboards = build_activity_comment_leaderboards(c.activity_comment_posts)
        config = CrawlConfig("100808abc", "SUB=test", report_mode="activity", window_start=ACTIVITY_START, window_end=ACTIVITY_END)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "activity"
            cache = CacheStore(root)
            job = CrawlJob(config, root)
            # Mimic the pipeline checkpoints; the real export runs without network.
            cache.write_stage("activity_comment_posts", c.activity_comment_posts)
            cache.write_stage("activity_audit", {"coverage": c.activity_coverage, "sources": []})
            with patch("core.job.WeiboSuperTopicCrawler", return_value=c), patch("core.job.download_post_images"), \
                 patch("core.job.add_history_item_from_manifest"), patch("core.job.console_log"):
                job._run_activity(root, cache, Mock())
            self.assertEqual(job.status, "completed")
            archive = Path(job.result["zip_path"])
            with ZipFile(archive) as package:
                self.assertIn("activity/activity_review.html", package.namelist())
                self.assertIsNone(package.testzip())
            self.assertTrue((root / "activity_review.html").exists())
            self.assertFalse((root / "weekly_report.md").exists())
            self.assertFalse(list(root.glob("*.docx")))
            outputs = _manifest_output_paths(job.result["manifest"]["files"])
            self.assertIn("activity_review.html", outputs)
            # Passing one selected ID cannot truncate an activity audit package.
            result = reexport_from_cache(root, selected_post_ids=["1"])
            self.assertEqual(archive, Path(result["result"]["zip_path"]))
            with ZipFile(archive) as package:
                self.assertEqual(json.loads(package.read("activity/manifest.json"))["reexport_count"], 1)
            data = json.loads((root / "activity_data.json").read_text(encoding="utf-8"))
            self.assertEqual(len(data["posts"]), 2)
            self.assertEqual(len(data["comment_scope_posts"]), 3)
            self.assertEqual(data["comment_leaderboards"]["all_stats"][0]["comment_count"], 1)
            self.assertIn("activity_html", result["result"])

    def test_zero_entry_activity_can_still_reexport_community_comments(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "empty"
            cache = CacheStore(root)
            cache.write_stage("run_config", {"report_mode": "activity", "activity_pipeline_version": 2})
            cache.write_stage("posts_scored", [])
            cache.write_stage("posts_hydrated", [])
            cache.write_stage("selected_posts", [])
            cache.write_stage("activity_comment_posts", [{"post_id": "ordinary", "all_comments_data": []}])
            result = reexport_from_cache(root)
            self.assertEqual(result["result"]["total_posts"], 0)
            self.assertTrue((root / "activity_review.xlsx").exists())


if __name__ == "__main__":
    unittest.main()
