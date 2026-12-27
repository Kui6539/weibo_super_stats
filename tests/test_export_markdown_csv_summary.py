from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from export.csv_exporter import export_posts_csv
from export.markdown_exporter import export_weekly_report_md
from export.summary_exporter import build_summary, write_summary_txt


class ExportMarkdownCsvSummaryTests(unittest.TestCase):
    def test_markdown_csv_summary_export(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            run_dir = Path(tmp)
            posts = [
                {
                    "post_id": "1",
                    "user_name": "作者",
                    "publish_time": "2026-05-01 12:00",
                    "content": "正文",
                    "post_url": "https://weibo.com/detail/1",
                    "likes": 3,
                    "comments": 2,
                    "reposts": 1,
                    "engagement_total": 6,
                    "score": 1.5,
                    "top_comments_data": [],
                }
            ]
            md_path = run_dir / "weekly_report.md"
            csv_path = run_dir / "weibo_posts.csv"
            summary_path = run_dir / "weibo_summary.txt"

            export_weekly_report_md(posts, md_path, title="测试超话周报", preselected=True)
            export_posts_csv(posts, csv_path, [("post_id", "帖子ID"), ("content", "帖子内容")])
            summary = build_summary(posts)
            write_summary_txt(summary, summary_path)

            md_text = md_path.read_text(encoding="utf-8")
            self.assertIn("# 测试超话周报", md_text)
            self.assertIn("## 1. 本周概览", md_text)
            self.assertIn("### 2.1 评论数量榜 Top3", md_text)
            self.assertIn("### No. 01", md_text)
            self.assertIn("#### 正文", md_text)
            self.assertIn("帖子ID", csv_path.read_text(encoding="utf-8-sig"))
            self.assertIn("入选帖子数", summary_path.read_text(encoding="utf-8"))
            self.assertEqual(json.loads(json.dumps(summary, ensure_ascii=False))["total_posts"], 1)

    def test_monthly_markdown_keeps_all_30_preselected_posts(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            md_path = Path(tmp) / "weekly_report.md"
            summary_path = Path(tmp) / "weibo_summary.txt"
            posts = [
                {
                    "post_id": str(index),
                    "user_name": f"作者{index}",
                    "publish_time": f"2026-07-{index:02d} 12:00",
                    "content": f"月刊正文{index}",
                    "post_url": f"https://weibo.com/detail/{index}",
                    "score": 100 - index,
                }
                for index in range(1, 31)
            ]

            export_weekly_report_md(
                posts,
                md_path,
                title="测试超话月刊",
                preselected=True,
                report_mode="monthly",
            )

            text = md_path.read_text(encoding="utf-8")
            self.assertIn("入选帖子**：30 条", text)
            self.assertIn("## 1. 本月概览", text)
            self.assertIn("## 3. 本月热帖 Top30", text)
            self.assertIn("### No. 30", text)

            summary = build_summary(posts)
            write_summary_txt(
                summary,
                summary_path,
                all_posts_summary=summary,
                report_mode="monthly",
            )
            summary_text = summary_path.read_text(encoding="utf-8")
            self.assertIn("当月入选帖子（Top30）", summary_text)
            self.assertNotIn("当周入选帖子", summary_text)


if __name__ == "__main__":
    unittest.main()
