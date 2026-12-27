from __future__ import annotations

import json
import unittest
from datetime import datetime
from unittest.mock import patch

from PIL import Image

from export.image_report import ImageReportConfig, export_image_report
from export.image_report.adapter import calculate_weekly_issue
from export.image_report.exporter import _render_jpg_pages
from export.publish import publish_files
from export.image_report.models import ImageReportData, PageBlock, PostBlock
from export.image_report.paginator import paginate_posts
from export.image_report.renderer import render_preview_html
from export.reexport import reexport_from_cache
from tests.helpers import build_export_context_from_fixtures, make_temp_run_dir, write_cache_fixture


class ImageReportExportTests(unittest.TestCase):
    def test_last_short_fragment_keeps_its_own_content(self) -> None:
        with make_temp_run_dir() as run_dir:
            preview = run_dir / "preview.html"
            preview.write_text(
                '<style>body{margin:0}.report-page{width:720px;margin:0 auto}</style>'
                '<section class="report-page" data-page="1">'
                '<div style="height:8000px;background:green"></div>'
                '<div style="height:300px;background:red"></div></section>',
                encoding="utf-8",
            )
            for limit in (8500, 2400):
                with self.subTest(max_page_height=limit):
                    cfg = ImageReportConfig(width=720, max_page_height=limit)
                    paths, warnings = _render_jpg_pages(preview, [PageBlock(1, [], 0)], cfg, run_dir)
                    if not paths and any("未安装 Playwright" in w or "浏览器启动失败" in w for w in warnings):
                        self.skipTest("本地未安装截图浏览器")
                    self.assertEqual(len(paths), 1, warnings)
                    with Image.open(paths[0]) as image:
                        self.assertEqual(image.size, (720, 8300))
                        self.assertLess(image.getpixel((100, 7900))[0], 5)
                        self.assertGreater(image.getpixel((100, 8100))[0], 250)
                        self.assertLess(image.getpixel((100, 8100))[1], 5)

    def test_interrupted_render_preserves_last_complete_jpg_set(self) -> None:
        with make_temp_run_dir() as run_dir:
            previous = run_dir / "page_01.jpg"
            previous.write_bytes(b"last completed page")

            async def fail_on_second_page(preview, pages, config, output_dir):
                (output_dir / previous.name).write_bytes(b"new page")
                raise RuntimeError("second page interrupted")

            with patch("export.image_report.exporter._render_jpg_pages_async", fail_on_second_page):
                pages = [PageBlock(1, [], 0), PageBlock(2, [], 0)]
                paths, warnings = _render_jpg_pages(run_dir / "preview.html", pages, ImageReportConfig(), run_dir)
            self.assertFalse(paths)
            self.assertIn("second page interrupted", warnings[0])
            self.assertEqual(previous.read_bytes(), b"last completed page")
            self.assertFalse(list(run_dir.glob(".render-*")))

    def test_publish_failure_restores_earlier_pages_and_preserves_unrelated_files(self) -> None:
        with make_temp_run_dir() as run_dir:
            new_dir = run_dir / "staged"
            new_dir.mkdir()
            previous = run_dir / "page_01.jpg"
            previous.write_bytes(b"original")
            conflict = run_dir / "page_02.jpg"
            conflict.mkdir()
            staged = [new_dir / f"page_{n:02d}.jpg" for n in (1, 2)]
            for path in staged:
                path.write_bytes(b"replacement")
            with self.assertRaises(OSError):
                publish_files(staged, run_dir)
            self.assertTrue(conflict.is_dir())
            self.assertEqual(previous.read_bytes(), b"original")

    def test_export_image_report_writes_preview_and_metadata_without_jpg(self) -> None:
        with make_temp_run_dir() as run_dir:
            ctx = build_export_context_from_fixtures(run_dir)
            result = export_image_report(ctx, config={"render_jpg": False})

            self.assertTrue(result.preview.exists())
            self.assertTrue(result.metadata.exists())
            self.assertEqual(result.pages, [])
            html = result.preview.read_text(encoding="utf-8")
            self.assertIn("report-page", html)
            self.assertIn("Warma超话周报 第3期", html)
            self.assertIn("热评", html)
            self.assertNotIn("打开原帖", html)

            metadata = json.loads(result.metadata.read_text(encoding="utf-8"))
            self.assertGreaterEqual(metadata["page_count"], 1)
            self.assertLessEqual(metadata["page_count"], 9)
            for page in metadata["pages"]:
                self.assertLessEqual(page["post_count"], 5)

    def test_issue_calculator_uses_upcoming_saturday(self) -> None:
        self.assertEqual(calculate_weekly_issue(datetime(2026, 5, 28, 12, 0)), 6)
        self.assertEqual(calculate_weekly_issue(datetime(2026, 5, 30, 12, 0)), 6)

    def test_monthly_image_report_uses_month_label_without_weekly_issue(self) -> None:
        with make_temp_run_dir() as run_dir:
            ctx = build_export_context_from_fixtures(run_dir)
            ctx.config.update(
                {
                    "report_mode": "monthly",
                    "report_month": "2026-07",
                    "report_title": "Warma超话月刊",
                    "window_start": "2026-07-01 00:00:00",
                    "window_end": "2026-08-01 00:00:00",
                }
            )

            result = export_image_report(ctx, config={"render_jpg": False})
            html = result.preview.read_text(encoding="utf-8")

            self.assertIn("Warma超话月刊 2026年7月", html)
            self.assertIn("2026.07.01 - 2026.07.31", html)
            self.assertNotIn("第2026年7月期", html)

    def test_renderer_turns_weibo_emoticon_tokens_into_inline_images(self) -> None:
        with make_temp_run_dir() as run_dir:
            post = PostBlock(
                rank=1,
                post_id="1",
                author="作者",
                publish_time="2026-05-01 12:00",
                content="你好[哈哈]",
            )
            data = ImageReportData(
                title="Warma超话周报",
                issue="1",
                date_range="2026.05.01 - 2026.05.08",
                posts=[post],
                emoticons={"哈哈": "emoticons/d_haha.png"},
            )
            html = render_preview_html(
                data,
                [PageBlock(number=1, posts=[post], estimated_height=1200)],
                ImageReportConfig(render_jpg=False),
                run_dir,
            )

            self.assertIn('class="weibo-emoticon"', html)
            self.assertIn("emoticons/d_haha.png", html)

    def test_paginator_prefers_balanced_social_page_counts(self) -> None:
        posts = [
            PostBlock(
                rank=index,
                post_id=str(index),
                author=f"作者{index}",
                publish_time="2026-05-01 12:00",
                content="这是一条用于分页估算的测试正文。" * (6 + index % 3),
            )
            for index in range(1, 16)
        ]
        pages = paginate_posts(posts, ImageReportConfig(max_page_height=3200))

        self.assertIn(len(pages), {3, 4, 6, 9})
        self.assertEqual(sum(len(page.posts) for page in pages), 15)
        self.assertTrue(all(len(page.posts) <= 5 for page in pages))

    def test_monthly_30_posts_are_split_into_6_or_9_social_images(self) -> None:
        posts = [
            PostBlock(
                rank=index,
                post_id=str(index),
                author=f"作者{index}",
                publish_time="2026-07-01 12:00",
                content="这是一条用于月刊分页估算的测试正文。" * (6 + index % 3),
            )
            for index in range(1, 31)
        ]

        pages = paginate_posts(posts, ImageReportConfig(max_page_height=3200))

        self.assertIn(len(pages), {6, 9})
        self.assertEqual(sum(len(page.posts) for page in pages), 30)
        self.assertTrue(all(len(page.posts) <= 5 for page in pages))

    def test_social_image_count_is_a_hard_constraint_for_regular_reports(self) -> None:
        for post_count in (5, 10, 15, 20, 25, 30):
            with self.subTest(post_count=post_count):
                posts = [
                    PostBlock(
                        rank=index,
                        post_id=str(index),
                        author=f"作者{index}",
                        publish_time="2026-07-01 12:00",
                        content="长图张数硬约束测试正文。" * (5 + index % 4),
                    )
                    for index in range(1, post_count + 1)
                ]
                pages = paginate_posts(posts, ImageReportConfig(max_page_height=2600))

                self.assertIn(len(pages), {3, 4, 6, 9})
                self.assertEqual(sum(len(page.posts) for page in pages), post_count)

    def test_reexport_can_generate_image_report_preview_from_cache(self) -> None:
        with make_temp_run_dir() as run_dir:
            write_cache_fixture(run_dir)
            result = reexport_from_cache(run_dir, export_types=["long_images"])
            manifest = result["manifest"]
            preview_rel = manifest["files"]["image_report_preview"]
            metadata_rel = manifest["files"]["image_report_metadata"]

            self.assertTrue((run_dir / preview_rel).exists())
            self.assertTrue((run_dir / metadata_rel).exists())
            self.assertIn("image_report_pages", manifest["files"])


if __name__ == "__main__":
    unittest.main()
