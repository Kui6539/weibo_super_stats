"""Offline behavioral and work-count regression tests for the optimized pipeline."""

from __future__ import annotations

import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile

from PIL import Image

from core import output_cleanup
from core.cache import CacheStore
from core.config import normalize_preset
from core.crawl_types import CrawlConfig
from core.errors import ReexportError
from core.formats import DEFAULT_EXPORT_TYPES
from core.run_guard import reserve_runs
from core.history import history_item_from_manifest
from core.job import CrawlJob
from core.paths import make_run_dir
from core.resume import prepare_resume
from crawler import WeiboSuperTopicCrawler
from export.reexport import reexport_from_cache
from modules.comments import ranking
from modules.comments.selection import build_comment_review
from modules.images.pipeline import download_post_images
from tests.helpers import load_fixture, make_temp_run_dir, write_cache_fixture


class OptimizationTests(unittest.TestCase):
    def test_output_traversal_once_per_directory(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name in ("20261216_095812", "20261217_080101"):
                folder = root / name / "cache"
                folder.mkdir(parents=True)
                (folder / "test.json").write_bytes(b"12345")
            with (
                patch.object(output_cleanup, "resolve_output_root", return_value=root),
                patch.object(output_cleanup, "_dir_size", wraps=output_cleanup._dir_size) as size,
            ):
                report = output_cleanup.output_summary()
            self.assertEqual(report["total_size"], 10)
            self.assertEqual(size.call_count, 2)
            self.assertEqual(sum(i["size"] for i in report["items"]), 10)

    def test_shared_records_validated_before_promotion(self):
        with make_temp_run_dir() as root:
            shared = root.parent / "shared"
            source = CacheStore(root, shared_comments_dir=shared)
            current = CacheStore(root.parent / "current", shared_comments_dir=shared)
            c = WeiboSuperTopicCrawler("fixture", comment_cache_reader=current.read_comment_cache)
            valid = dict(
                schema_version=4,
                status="complete",
                declared_total=1,
                author_replies=0,
                top_comments=[],
                all_comments=[{}],
                fetched_at=datetime.now().isoformat(),
            )
            for i, override in enumerate(
                [
                    dict(status="partial"),
                    dict(schema_version=3),
                    dict(fetched_at=(datetime.now() - timedelta(hours=13)).isoformat()),
                    dict(declared_total=2),
                    dict(all_comments=[]),
                ]
            ):
                source.write_comment_cache(str(i), valid | override)
                self.assertIsNone(c._read_comment_cache(str(i), 1))
                self.assertFalse((current.comments_dir / f"post_{i}.json").exists())
            source.write_comment_cache("good", valid)
            self.assertEqual(c._read_comment_cache("good", 1), valid)
            self.assertTrue((current.comments_dir / "post_good.json").exists())
            self.assertIsNone(current._legacy_index)

    def test_legacy_index_shared_by_workers(self):
        with make_temp_run_dir() as root:
            old = CacheStore(root)
            for i in range(12):
                old.write_comment_cache(str(i), {"n": i})
            new = CacheStore(root.parent / "current", shared_comments_dir=root.parent / "shared")
            with ThreadPoolExecutor(6) as pool:
                values = list(pool.map(new.read_comment_cache, map(str, range(12))))
            self.assertEqual(values, [{"n": i} for i in range(12)])
            index = new._legacy_index
            self.assertEqual(len(index), 12)
            self.assertIsNone(new.read_comment_cache("missing"))
            self.assertIs(new._legacy_index, index)

    def test_calibration_updates_details_without_losing_initial_values(self):
        for mode in ("monthly", "weekly"):
            c = WeiboSuperTopicCrawler("fixture")
            cfg = CrawlConfig(
                "100808abc",
                "fixture",
                report_mode=mode,
                window_start=datetime(2026, 5, 1),
                window_end=datetime(2026, 6, 1),
            )
            rows = [
                dict(
                    post_id=str(i),
                    publish_time=f"2026-05-{i:02} 12:00",
                    base_score=i * 2,
                    score_detail={"final_score": 0.5, "time_weight": 1},
                )
                for i in range(1, 27)
            ]
            c._recalibrate_time_weight(rows, cfg)
            for row in rows:
                self.assertEqual(row["score"], row["score_detail"]["final_score"])
                self.assertEqual(row["time_weight"], row["score_detail"]["time_weight"])
                self.assertEqual(row["score_detail"]["initial_final_score"], 0.5)

    def test_leaderboard_single_scan_and_same_ranks(self):
        posts = load_fixture("sample_posts_scored.json")
        expected = build_comment_review(posts)
        with patch.object(ranking, "_collect_user_stats", wraps=ranking._collect_user_stats) as collect:
            boards = ranking.build_comment_leaderboards(posts, top_n=None)
            self.assertEqual(build_comment_review(posts, boards=boards), expected)
            default = ranking.top_boards(boards)
            collect.assert_called_once()
        self.assertEqual(default, ranking.build_comment_leaderboards(posts))

    def test_old_history_and_partial_reexport(self):
        with make_temp_run_dir() as root:
            store = write_cache_fixture(root)
            store.write_stage("community_stats", {"all_posts_summary": {"total_posts": 133}})
            row = history_item_from_manifest(root, {"total_posts": 15, "selected_count": 15})
            self.assertEqual(row["total_posts"], 133)
            first = reexport_from_cache(root, export_types=["csv"])
            self.assertFalse(first["result"]["md"])
            self.assertFalse(first["result"]["docx_sum"])
            second = reexport_from_cache(root, export_types=["summary"])
            self.assertTrue(Path(second["result"]["csv"]).exists())
            self.assertEqual(second["manifest"]["total_posts"], 3)
            self.assertEqual(second["manifest"]["selected_count"], 2)
            self.assertEqual(second["manifest"]["integrity"]["total"], 3)

    def test_new_job_format_selection_and_structured_progress(self):
        with make_temp_run_dir() as root:
            job = CrawlJob(CrawlConfig("100808abc", "fixture", report_exports=("csv",)), root)
            posts = load_fixture("sample_posts_scored.json")
            with (
                patch("core.job.console_log"),
                patch("core.job.add_history_item_from_manifest"),
                patch("core.job.WeiboSuperTopicCrawler") as factory,
                patch("core.job.download_post_images"),
                patch("core.job.export_image_report") as render,
            ):
                job._stage_progress("hydrate", 1, 4, "arbitrary")
                job._crawler_log("评分进度 3/4")
                self.assertEqual((job.stage, job.progress["percent"]), ("hydrate", 25))
                factory.return_value.crawl.return_value = posts
                factory.return_value.report_title = "测试"
                factory.return_value.topic_name = "测试"
                factory.return_value.warnings = []
                self.run_review(job)
                render.assert_not_called()
            self.assertEqual(job.result["total_posts"], len(posts))
            self.assertIn("export", job.result["stage_seconds"])
            with ZipFile(job.result["zip_path"]) as archive:
                self.assertTrue(any(n.endswith("weibo_posts.csv") for n in archive.namelist()))
                self.assertFalse(any(n.endswith((".docx", ".md", ".xlsx")) for n in archive.namelist()))

    @staticmethod
    def run_review(job):
        def choose(timeout):
            job.submit_selection(
                list(range(job.required_pick_count)), {k: [] for k in job.comment_candidates}
            )
            return True

        with patch.object(job._selection_event, "wait", choose):
            job._run()
        if job.status != "completed":
            raise AssertionError(job.error)

    def test_new_run_cannot_reuse_old_folder(self):
        with make_temp_run_dir() as root:
            self.assertNotEqual(make_run_dir(root), make_run_dir(root))

    def test_restore_scored_source_and_empty_manual_boards(self):
        with make_temp_run_dir() as root:
            store = write_cache_fixture(root)
            cfg = store.read_stage("run_config")
            store.write_stage("run_config", dict(cfg, report_mode="weekly", report_exports=["csv"]))
            store.write_stage(
                "comment_selection", {"selected": {"comment_count_top3": [], "comment_quality_top3": []}}
            )
            original = {p: p.read_bytes() for p in root.rglob("*.json")}
            config, plan = prepare_resume(root, dict(run_id=root.name, cookie="fixture", repair=["text"]))
            with (
                patch("core.job.console_log"),
                patch("core.job.add_history_item_from_manifest"),
                patch("requests.sessions.Session.request", side_effect=AssertionError("network")) as network,
            ):
                job = CrawlJob(config, root.parent, plan)
                self.run_review(job)
                network.assert_not_called()
            self.assertNotEqual(Path(job.result["run_dir"]), root)
            self.assertTrue(job.saved_selection["indexes"])
            self.assertEqual(job.saved_selection["comments"]["comment_count_top3"], [])
            self.assertEqual(original, {p: p.read_bytes() for p in root.rglob("*.json")})

    def test_only_missing_pictures_download_and_correct_order(self):
        with make_temp_run_dir() as root:
            first, second = ["https://wx1.sinaimg.cn/large/" + name + ".jpg" for name in ("one", "two")]
            previous = root / "source.png"
            Image.new("RGB", (7, 7)).save(previous)
            post = dict(post_id="123", image_media_version=1, attached_image_urls=[first, second])
            with patch(
                "modules.images.reliable_download.fetch_image",
                return_value=dict(ok=False, attempts=[], error="test"),
            ) as fetch:
                download_post_images([post], root / "images", "fixture", reuse={("123", first): previous})
                self.assertEqual(fetch.call_count, 1)
                self.assertEqual(fetch.call_args.args[1], second)
                self.assertEqual([x["url"] for x in post["image_download_results"]], [first, second])
                self.assertTrue(post["image_download_results"][0]["cached"])
                self.assertEqual(Path(post["image_local_paths"]).read_bytes(), previous.read_bytes())

    def test_existing_presets_keep_all_formats_until_explicit_choice(self):
        old = normalize_preset({"export_types": ["docx", "excel", "csv", "summary", "markdown"]})
        self.assertEqual(set(old["report_exports"]), DEFAULT_EXPORT_TYPES)
        self.assertEqual(len(old["report_exports"]), 7)
        custom = normalize_preset(dict(old, report_exports=["csv", "jpg"]))
        self.assertEqual(custom["report_exports"], ["csv", "long_images"])
        self.assertEqual(normalize_preset(custom), custom)

    def test_active_run_prevents_cleanup_before_any_deletion(self):
        with make_temp_run_dir() as root:
            other = make_run_dir(root.parent)
            preview = {"items": [{"report_dir": str(folder)} for folder in (other, root)]}
            with (
                patch.object(output_cleanup, "cleanup_preview", return_value=preview),
                patch.object(output_cleanup, "resolve_output_root", return_value=root.parent),
                patch.object(output_cleanup.shutil, "rmtree") as remove,
            ):
                with reserve_runs(root):
                    with self.assertRaises(ReexportError):
                        output_cleanup.cleanup_output(confirm=True)
                    with self.assertRaises(ReexportError):
                        reexport_from_cache(root)
                    remove.assert_not_called()
                output_cleanup.cleanup_output(confirm=True)
                self.assertEqual(remove.call_count, 2)

    @staticmethod
    def recovery_config(source, **extra):
        store = CacheStore(source)
        raw = dict(
            super_topic="100808abc",
            report_mode="weekly",
            super_topic_name="示例",
            window_start="2026-05-01 04:00",
            window_end="2026-05-08 04:00",
            likes_weight=0.37,
            comment_weight=0.52,
            author_reply_weight=0.22,
            repost_weight=0.1,
        )
        store.write_stage("run_config", raw | extra)
        return store

    def test_resume_starts_at_first_unfinished_stage(self):
        with make_temp_run_dir() as root:
            store = self.recovery_config(root)
            payload = dict(run_id=root.name, cookie="fixture")
            with self.assertRaises(ValueError):
                prepare_resume(root, payload)
            for stage in ("posts_raw", "posts_hydrated"):
                store.write_stage(stage, [dict(post_id="1", comments=0)])
                with self.assertRaises(ValueError):
                    prepare_resume(root, dict(payload, repair=["images"]))
                config, plan = prepare_resume(root, payload)
                self.assertEqual(plan.stage, stage)
                self.assertEqual(config.likes_weight, 0.37)
                self.assertEqual(config.window_end, datetime(2026, 5, 8, 4))
                new = CacheStore(make_run_dir(root.parent))
                c = WeiboSuperTopicCrawler("fixture", stage_callback=new.write_stage)
                with patch.object(c, "hydrate_full_text_posts") as hydrate, patch.object(c, "crawl") as crawl:
                    rows = plan.restore(c, config, new)
                    self.assertEqual(hydrate.call_count, int(stage == "posts_raw"))
                    self.assertIn("score", rows[0])
                    self.assertEqual(c.topic_name, "示例")
                    self.assertTrue(new.read_stage("posts_raw"))
                    crawl.assert_not_called()
            self.recovery_config(root, report_mode="activity")
            with self.assertRaises(ValueError):
                prepare_resume(root, payload)

    def test_targeted_repairs_limit_network_and_keep_better_snapshot(self):
        with make_temp_run_dir() as root:
            store = self.recovery_config(root)
            complete = dict(
                post_id="1",
                author_id="a",
                comments=1,
                comment_status="complete",
                all_comments_data=[{"text": "保留"}],
                full_text_status="complete",
                score=5,
                base_score=5,
            )
            partial = dict(
                complete, post_id="2", comments=2, comment_status="partial", full_text_status="partial"
            )
            store.write_stage("posts_scored", [complete, partial])
            old = {"all_comments": partial["all_comments_data"], "fetched_at": "2000-01-01T11:11:11"}
            store.write_comment_cache("2", old)
            for repair in ("comments", "text", "images"):
                config, plan = prepare_resume(root, dict(run_id=root.name, cookie="fixture", repair=[repair]))
                new = CacheStore(make_run_dir(root.parent), shared_comments_dir=root.parent / "shared")
                c = WeiboSuperTopicCrawler("fixture", comment_cache_writer=new.write_comment_cache)
                with (
                    patch.object(c, "hydrate_full_text_posts") as hydrate,
                    patch.object(
                        c, "_analyze_comments", return_value={"all_comments": [], "status": "partial"}
                    ) as comments,
                    patch.object(c, "finalize_scores") as finalize,
                ):
                    rows = plan.restore(c, config, new)
                    self.assertEqual(hydrate.call_count, int(repair == "text"))
                    self.assertEqual(comments.call_count, int(repair == "comments"))
                    if repair == "text":
                        self.assertEqual([r["post_id"] for r in hydrate.call_args.args[0]], ["2"])
                    if repair == "comments":
                        self.assertEqual(comments.call_args.kwargs["post_id"], "2")
                    self.assertEqual(rows[1]["all_comments_data"], partial["all_comments_data"])
                    self.assertEqual(new.read_comment_cache("2"), old)
                    self.assertFalse(new.shared_comments_dir.exists())
                    finalize.assert_not_called()

    def test_successful_comment_retry_does_not_expand_scope(self):
        with make_temp_run_dir() as root:
            store = self.recovery_config(root)
            store.write_stage(
                "posts_scored", [dict(post_id="1", author_id="a", comments=1, comment_status="partial")]
            )
            cfg, plan = prepare_resume(root, dict(run_id=root.name, cookie="fixture", repair=["comments"]))
            new = CacheStore(make_run_dir(root.parent))
            c = WeiboSuperTopicCrawler("fixture", comment_cache_writer=new.write_comment_cache)
            data = dict(all_comments=[{"text": "新增"}], status="complete", declared_total=1)
            with (
                patch.object(c, "_analyze_comments", return_value=data),
                patch.object(c, "_ensure_candidate_comment_analysis") as ensure,
            ):
                rows = plan.restore(c, cfg, new)
                ensure.assert_not_called()
                self.assertEqual(rows[0]["comment_status"], "complete")
                self.assertEqual(rows[0]["score_detail"]["final_score"], rows[0]["score"])
                self.assertEqual(new.read_comment_cache("1"), data)

    def test_interrupted_download_recognizes_only_matching_image(self):
        with make_temp_run_dir() as root:
            store = self.recovery_config(root)
            url = "https://wx1.sinaimg.cn/large/a.jpg"
            post = dict(post_id="17", original_image_urls=url)
            store.write_stage("posts_scored", [post])
            previous = root / "source.jpg"
            Image.new("RGB", (6, 6)).save(previous)
            download_post_images([post], root / "images", "fixture", reuse={("17", url): previous})
            _, plan = prepare_resume(root, dict(run_id=root.name, cookie="fixture", repair=["images"]))
            sources = plan.image_sources(
                [post, dict(post, post_id="18"), dict(post, original_image_urls=url + "?other")]
            )
            self.assertEqual(list(sources), [("17", url)])
            self.assertEqual(sources["17", url].read_bytes(), previous.read_bytes())

    def test_driver_retry_uses_new_staging_and_preserves_old_pages_on_failure(self):
        from export.image_report import ImageReportConfig
        from export.image_report.exporter import _render_jpg_pages
        from export.image_report.models import PageBlock

        with make_temp_run_dir() as root:
            page = root / "page_01.jpg"
            for recover in (True, False):
                page.write_bytes(b"old")
                attempts = []

                async def render(preview, pages, config, folder):
                    attempts.append(folder)
                    staged = folder / page.name
                    staged.write_bytes(b"new")
                    if len(attempts) == 1 or not recover:
                        raise RuntimeError("Connection closed while reading from the driver")
                    return [staged], []

                with patch("export.image_report.exporter._render_jpg_pages_async", render):
                    paths, warnings = _render_jpg_pages(
                        root / "preview.html", [PageBlock(1, [], 0)], ImageReportConfig(), root
                    )
                self.assertEqual(len(set(attempts)), 2)
                self.assertEqual(page.read_bytes(), b"new" if recover else b"old")
                self.assertEqual(bool(paths), recover)
                self.assertEqual(bool(warnings), not recover)
                self.assertFalse(list(root.glob(".render-*")))
