from __future__ import annotations

import json
import os
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import Mock, patch
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipFile

from PIL import Image

from core.cache import CACHE_ROOT_ENV, CacheStore
from core.crawl_types import CrawlConfig
from core.job import CrawlJob
from export.archive import export_zip
from export.image_report import export_image_report
from export.reexport import reexport_from_cache
from modules.birthday import collect, export_selected, write_json
from tests.helpers import load_fixture, make_temp_run_dir, write_cache_fixture


class ExportArchiveTests(unittest.TestCase):
    def test_new_weekly_and_monthly_job_publish_after_selection(self):
        for mode in ("weekly", "monthly"):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as tmp:
                crawler = Mock(topic_name="测试", report_title="测试刊物", warnings=[])
                posts = load_fixture("sample_posts_scored.json")
                crawler.crawl.return_value = posts
                job = CrawlJob(CrawlConfig("100808abc", "SUB=fake", report_mode=mode), Path(tmp))

                def review(timeout):
                    job.submit_selection(list(range(job.required_pick_count)),
                                         {key: [] for key in job.comment_candidates})
                    return True

                def preview(ctx):
                    return export_image_report(ctx, config={"render_jpg": False, "render_weibo_emoticons": False})

                with patch.dict(os.environ, {CACHE_ROOT_ENV: str(Path(tmp) / "cache-root")}), \
                     patch("core.job.WeiboSuperTopicCrawler", return_value=crawler), \
                     patch("core.job.download_post_images"), patch("core.job.console_log"), \
                     patch("core.job.add_history_item_from_manifest"), patch("core.job.export_image_report", preview), \
                     patch.object(job._selection_event, "wait", review):
                    job._run()
                self.assertEqual(job.status, "completed", job.error)
                root = Path(job.result["run_dir"])
                self.assertEqual(Path(job.result["zip_path"]), root.with_suffix(".zip"))
                with ZipFile(job.result["zip_path"]) as package:
                    self.assertIsNone(package.testzip())
                    live = json.loads((root / "manifest.json").read_text("utf8"))
                    portable = json.loads(package.read(f"{root.name}/manifest.json"))
                    self.assertEqual(live["cache"]["location"], "project_root")
                    self.assertEqual(portable, live | {"cache": CacheStore(root).manifest_paths(portable=True)})
                    self.assertEqual(portable["cache"]["selection_audit"], "cache/selection_audit.json")
                    self.assertIn(f"{root.name}/cache/selection_audit.json", package.namelist())
                    self.assertIn(f"{root.name}/image_report/preview.html", package.namelist())
                    self.assertNotIn(b"SUB=fake", package.read(f"{root.name}/cache/run_config.json"))
                    self.assertEqual(package.getinfo(f"{root.name}/weekly_report_sum.docx").compress_type, ZIP_STORED)
                    self.assertEqual(package.getinfo(f"{root.name}/weibo_body.txt").compress_type, ZIP_DEFLATED)

    def test_reexport_keeps_user_zip_and_refreshes_cache_without_stale_files(self):
        with make_temp_run_dir() as root:
            store = write_cache_fixture(root)
            manual = root.with_suffix(".zip")
            with ZipFile(manual, "w") as package:
                package.writestr("original.txt", "user backup")
            original = manual.read_bytes()
            for name in ("old.zip", "weibo_stats_config.json", "weekly_report_99.docx",
                         "cache/.pending.json", "cache/run_config.json.tmp", "image_report/page_99.jpg"):
                path = store.cache_dir / Path(name).name if name.startswith("cache/") else root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(b"not an output")
            store.write_comment_cache("test", {"comment": "included"})
            thumbs = store.cache_dir / "candidate_thumbnails"
            thumbs.mkdir()
            (thumbs / "index.json").write_text("{}", encoding="utf-8")
            old = reexport_from_cache(root, export_types=["markdown"])
            archive = Path(old["result"]["zip_path"])
            self.assertNotEqual(archive, manual)
            selected = [store.read_stage("posts_scored")[-1]["post_id"]]
            new = reexport_from_cache(root, selected_post_ids=selected, export_types=["summary"])
            self.assertEqual(Path(new["result"]["zip_path"]), archive)
            self.assertEqual(manual.read_bytes(), original)
            with ZipFile(archive) as package:
                self.assertIsNone(package.testzip())
                names = package.namelist()
                self.assertEqual(len(names), len(set(names)))
                self.assertTrue(all(name.startswith(root.name + "/") for name in names))
                self.assertIn(f"{root.name}/weekly_report.md", names)
                self.assertIn(f"{root.name}/weibo_summary.txt", names)
                self.assertFalse(any(name.endswith(("old.zip", "config.json.tmp", "weibo_stats_config.json",
                                                    "_99.docx", "_99.jpg", ".pending.json")) for name in names))
                captured = json.loads(package.read(f"{root.name}/cache/selected_posts.json"))
                self.assertEqual([row["post_id"] for row in captured], selected)
                portable = json.loads(package.read(f"{root.name}/manifest.json"))
                self.assertEqual(portable, new["manifest"] | {"cache": store.manifest_paths(portable=True)})
                self.assertFalse(any("candidate_thumbnails" in name for name in names))
                package.extractall(root.parent / "portable")
            restored = CacheStore(root.parent / "portable" / root.name)
            self.assertEqual(restored.cache_dir, restored.run_dir / "cache")
            self.assertEqual(restored.read_stage("selected_posts"), captured)
            self.assertEqual(restored.read_comment_cache("test"), {"comment": "included"})

    def test_failed_zip_keeps_previous_snapshot_and_publishes_warning(self):
        with make_temp_run_dir() as root:
            write_cache_fixture(root)
            reexport_from_cache(root, export_types=["csv"])
            previous = root.with_suffix(".zip").read_bytes()
            with patch("export.archive._write_zip", side_effect=PermissionError("busy")):
                result = reexport_from_cache(root, export_types=["summary"])
            self.assertFalse(result["result"]["zip_path"])
            self.assertNotIn("zip_name", result["manifest"])
            self.assertIn("ZIP", result["result"]["warnings"][-1])
            self.assertEqual(json.loads((root / "manifest.json").read_text("utf8")), result["manifest"])
            self.assertTrue((root / "weibo_summary.txt").is_file())
            self.assertEqual(root.with_suffix(".zip").read_bytes(), previous)
            self.assertFalse(list(root.parent.glob(".weibo-*.tmp")))

    def test_portable_preview_includes_only_used_emoticons_and_rejects_outside_files(self):
        with make_temp_run_dir() as root:
            preview = root / "image_report" / "preview.html"
            preview.parent.mkdir()
            assets = root.parent / "emoji"
            assets.mkdir()
            for name in ("used.png", "other.png"):
                (assets / name).write_bytes(b"fake png")
            outside = root.parent / "outside.png"
            outside.write_bytes(b"not allowed")
            (root / "images").mkdir()
            (root / "images" / "作品.jpg").write_bytes(b"jpg")
            contents = ('<img class="weibo-emoticon" src="../../emoji/used.png">' * 2
                        + f'<img class="weibo-emoticon" src="{outside.as_uri()}">')
            preview.write_text(contents, encoding="utf8")
            with patch("export.archive.DEFAULT_EMOTICON_CACHE_DIR", assets):
                archive = export_zip(root, ["images", "image_report/preview.html", "../outside.png", outside], [])
            self.assertEqual(contents, preview.read_text("utf8"))
            with ZipFile(archive) as package:
                names = package.namelist()
                self.assertEqual(names.count(f"{root.name}/image_report/emoticons/used.png"), 1)
                self.assertFalse(any(name.endswith(("outside.png", "other.png")) for name in names))
                self.assertIn(f"{root.name}/images/作品.jpg", names)
                html = package.read(f"{root.name}/image_report/preview.html").decode()
                self.assertEqual(html.count('src="emoticons/used.png"'), 2)
                package.extractall(root.parent / "restored")
            restored = root.parent / "restored" / root.name
            repacked = export_zip(restored, ["image_report/preview.html"], [])
            with ZipFile(repacked) as package:
                self.assertIn(f"{root.name}/image_report/emoticons/used.png", package.namelist())

    def test_birthday_review_and_final_are_independent(self):
        with make_temp_run_dir() as root:
            config = CrawlConfig("100808abc", "SUB=fake", report_mode="birthday",
                                 window_start=datetime(2026, 10, 20), window_end=datetime(2026, 11, 1))
            (root / "images").mkdir()
            for name in ("贺图 1.jpg", "未选.jpg"):
                Image.new("RGB", (2, 2)).save(root / "images" / name)
            (root / "final_old").mkdir()
            (root / "final_old/preview.html").write_text("old", encoding="utf8")
            with patch("modules.birthday.ActivityPipeline") as pipeline, patch("crawler.download_post_images"):
                pipeline.return_value.community_posts.return_value = []
                pipeline.return_value.audit = []
                bundle = collect(Mock(cookie=config.cookie), config, root)
            with ZipFile(bundle["zip_path"]) as package:
                self.assertIn(f"{root.name}/birthday_review.html", package.namelist())
                self.assertIn(f"{root.name}/images/未选.jpg", package.namelist())
                self.assertFalse(any("final_old" in name for name in package.namelist()))
            bundle["posts"] = [dict(post_id="1", user_name="画手", content="生贺", image_local_paths="images/贺图 1.jpg")]
            write_json(root / "birthday_candidates.json", bundle)
            result = export_selected(root, {"selected_post_ids": ["1"]}, render_jpg=False)
            with ZipFile(result.zip_path) as package:
                prefix = result.preview.parent.name
                self.assertIn(f"{prefix}/images/贺图 1.jpg", package.namelist())
                self.assertFalse(any("未选" in name or "birthday_candidates" in name for name in package.namelist()))
                self.assertNotIn(b"../images", package.read(f"{prefix}/preview.html"))
