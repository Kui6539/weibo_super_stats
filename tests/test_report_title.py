from __future__ import annotations

import unittest

from crawler import build_report_title, extract_super_topic_name, normalize_super_topic_name
from modules.topic import format_report_title_with_issue, normalize_issue_value, normalize_report_title


class ReportTitleTests(unittest.TestCase):
    def test_build_report_title_uses_topic_name(self) -> None:
        self.assertEqual(build_report_title("原神超话"), "原神超话周报")
        self.assertEqual(build_report_title("Warma"), "Warma超话周报")

    def test_build_report_title_falls_back_to_generic(self) -> None:
        self.assertEqual(build_report_title("", "100808abcdef"), "微博超话周报")

    def test_build_report_title_supports_monthly_mode(self) -> None:
        self.assertEqual(build_report_title("Warma", report_mode="monthly"), "Warma超话月刊")

    def test_birthday_without_explicit_title_keeps_publication_mode(self) -> None:
        from pathlib import Path
        from export.context import ExportContext
        from export.image_report.adapter import build_image_report_data
        from export.reexport import _report_title_from_config

        config = {"report_mode": "birthday", "issue": "7"}
        self.assertEqual(build_report_title(report_mode="birthday"), "Warma超话生贺特辑")
        self.assertEqual(_report_title_from_config(config), "Warma超话生贺特辑")
        data = build_image_report_data(ExportContext(Path("."), [], [], config, {}))
        self.assertEqual((data.title, data.issue), ("Warma超话生贺特辑", "生贺特辑"))

    def test_extract_super_topic_name_from_html_title(self) -> None:
        html = "<html><head><title>原神超话 - 微博</title></head></html>"
        self.assertEqual(extract_super_topic_name(html), "原神")

    def test_normalize_super_topic_name_strips_suffix(self) -> None:
        self.assertEqual(normalize_super_topic_name("#明日方舟超话#"), "明日方舟")
        self.assertEqual(normalize_super_topic_name("明日方舟超话——新浪超话"), "明日方舟")

    def test_normalize_report_title_strips_sina_suffix(self) -> None:
        self.assertEqual(normalize_report_title("明日方舟超话——新浪超话周报"), "明日方舟超话周报")
        self.assertEqual(normalize_report_title("明日方舟超话——新浪微博超话社区周报"), "明日方舟超话周报")

    def test_normalize_report_title_collapses_weibo_seo_keywords(self) -> None:
        raw = "warma，warma超话，游戏、游戏主播，超话社区、微博超话、兴趣社区。超话周报"
        self.assertEqual(normalize_report_title(raw), "Warma超话周报")
        self.assertEqual(build_report_title(raw), "Warma超话周报")

    def test_format_report_title_with_issue_replaces_trailing_issue(self) -> None:
        self.assertEqual(format_report_title_with_issue("明日方舟超话周报", "7"), "明日方舟超话周报 第7期")
        self.assertEqual(format_report_title_with_issue("明日方舟超话周报 第6期", "7"), "明日方舟超话周报 第7期")
        self.assertEqual(normalize_issue_value("第007期"), "7")

    def test_weekly_issue_survives_reexport_and_is_not_repeated(self):
        from export.reexport import _report_title_from_config
        from export.weibo_body_exporter import build_weibo_body_text
        from export.image_report.adapter import build_image_report_data
        from export.context import ExportContext
        from pathlib import Path
        config = {"report_title": "明日方舟超话——新浪超话周报 第6期", "issue": "第007期"}
        for expected in ("7", "6"):
            ctx = ExportContext(Path("."), [], [], config, {})
            title = f"明日方舟超话周报 第{expected}期"
            self.assertEqual(_report_title_from_config(config), title)
            self.assertIn(f"『{title}』", build_weibo_body_text(ctx))
            data = build_image_report_data(ctx)
            self.assertEqual((data.title, data.issue), ("明日方舟超话周报", expected))
            config.pop("issue", None)
        config.update(report_mode="monthly", report_month="2026-06", issue="7")
        data = build_image_report_data(ctx)
        self.assertEqual((data.title, data.issue), ("明日方舟超话月刊", "2026年6月"))
        self.assertEqual(_report_title_from_config(config), "明日方舟超话月刊")
        self.assertIn("『明日方舟超话月刊 2026年6月』", build_weibo_body_text(ctx))

    def test_normalize_super_topic_name_picks_topic_from_description(self) -> None:
        text = "warma，warma超话，游戏、游戏主播，超话社区、微博超话、兴趣社区。"
        self.assertEqual(normalize_super_topic_name(text), "Warma")


if __name__ == "__main__":
    unittest.main()
