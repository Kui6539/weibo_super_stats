from __future__ import annotations

import unittest

from export.weibo_body_exporter import build_weibo_body_text, export_weibo_body
from tests.helpers import build_export_context_from_fixtures, make_temp_run_dir


class WeiboBodyExporterTests(unittest.TestCase):
    def test_build_weibo_body_contains_leaderboards_and_clickable_links(self) -> None:
        with make_temp_run_dir() as run_dir:
            ctx = build_export_context_from_fixtures(run_dir)
            text = build_weibo_body_text(ctx)

            self.assertIn("🌟 『测试超话周报", text)
            self.assertIn("📅 2026.05.01 - 2026.05.08", text)
            self.assertIn("评论数量榜", text)
            self.assertIn("评论质量榜", text)
            self.assertIn("Top15 原帖", text)
            self.assertIn("🥇", text)
            self.assertIn("@", text)
            self.assertIn("https://weibo.com/", text)
            self.assertIn("原帖链接：https://weibo.com/", text)
            self.assertNotIn("](", text)

    def test_export_weibo_body_writes_txt(self) -> None:
        with make_temp_run_dir() as run_dir:
            ctx = build_export_context_from_fixtures(run_dir)
            path = export_weibo_body(ctx)

            self.assertEqual(path.name, "weibo_body.txt")
            self.assertTrue(path.exists())

    def test_build_weibo_body_normalizes_seo_topic_title(self) -> None:
        with make_temp_run_dir() as run_dir:
            ctx = build_export_context_from_fixtures(run_dir)
            ctx.config["report_title"] = "warma，warma超话，游戏、游戏主播，超话社区、微博超话、兴趣社区。超话周报"
            ctx.config["super_topic_name"] = "warma，warma超话，游戏、游戏主播，超话社区、微博超话、兴趣社区。"

            text = build_weibo_body_text(ctx)

            self.assertIn("🌟 『Warma超话周报 第3期』 🌟", text)
            self.assertIn("原帖链接：https://weibo.com/", text)

    def test_build_monthly_body_uses_calendar_month_label(self) -> None:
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
            template = dict(ctx.selected_posts[0])
            ctx.selected_posts = [
                template
                | {
                    "post_id": str(index),
                    "user_name": f"作者{index}",
                    "post_url": f"https://weibo.com/detail/{index}",
                }
                for index in range(1, 31)
            ]

            text = build_weibo_body_text(ctx)

            self.assertIn("🌟 『Warma超话月刊 2026年7月』 🌟", text)
            self.assertIn("📅 2026.07.01 - 2026.07.31", text)
            self.assertIn("Top30 原帖", text)
            self.assertIn("30. @作者30 原帖链接", text)
            self.assertNotIn("第3期", text)


if __name__ == "__main__":
    unittest.main()
