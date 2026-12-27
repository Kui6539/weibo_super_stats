from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

try:
    from docx import Document
except ImportError:  # pragma: no cover
    Document = None

from export.context import ExportContext
from export.docx_exporter import export_docx, export_weekly_report_sum_docx


FIXTURE_DIR = Path(__file__).parent / "fixtures"


@unittest.skipIf(Document is None, "python-docx 未安装，跳过 DOCX 导出测试")
class ExportDocxTests(unittest.TestCase):
    def test_undersized_limit_keeps_posts_intact_and_warns_once_per_missing_image(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            posts = [dict(post_id=str(i), user_name="作者", content=f"文章{i}",
                          image_local_paths=str(root / f"{i}.png")) for i in range(5)]
            ctx = ExportContext(root, posts, posts, {}, {})
            parts = export_docx(ctx, max_bytes=1)
            self.assertEqual(len(parts), 5)
            texts = ["\n".join(p.text for p in Document(path).paragraphs) for path in parts]
            for i, text in enumerate(texts):
                self.assertEqual(text.count("文章"), 1)
                self.assertIn(f"文章{i}", text)
                self.assertEqual("社区互动榜" in text, i == 0)
            self.assertEqual(len([w for w in ctx.warnings if "图片缺失" in w]), 5)

    def test_export_docx_from_context_with_missing_image_warning(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            run_dir = Path(tmp)
            posts = json.loads((FIXTURE_DIR / "sample_selected_posts.json").read_text(encoding="utf-8"))
            posts[0]["image_local_paths"] = str(run_dir / "missing.jpg")
            ctx = ExportContext(
                run_dir=run_dir,
                selected_posts=posts,
                all_posts=posts,
                config={"report_title": "测试超话周报"},
                stats={},
            )
            paths = export_docx(ctx)
            self.assertTrue(paths)
            self.assertTrue(paths[0].exists())
            self.assertTrue(any("图片缺失" in item for item in ctx.warnings))

    def test_monthly_sum_docx_keeps_all_30_preselected_posts(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "weekly_report_sum.docx"
            posts = [
                {
                    "post_id": str(index),
                    "user_name": f"作者{index}",
                    "publish_time": f"2026-07-{index:02d} 12:00",
                    "content": f"月刊正文{index}",
                    "post_url": f"https://weibo.com/detail/{index}",
                }
                for index in range(1, 31)
            ]

            export_weekly_report_sum_docx(
                posts,
                path,
                title="测试超话月刊",
                preselected=True,
                report_mode="monthly",
            )

            document = Document(path)
            text = "\n".join(paragraph.text for paragraph in document.paragraphs)
            self.assertIn("本月热帖Top30", text)
            self.assertIn("月刊正文30", text)


if __name__ == "__main__":
    unittest.main()
