from __future__ import annotations

import unittest
from pathlib import Path

from core.job import report_selection_policy


ROOT = Path(__file__).resolve().parents[1]


class MonthlyUiTests(unittest.TestCase):
    def test_monthly_collects_30_from_40_candidates(self) -> None:
        self.assertEqual(report_selection_policy("monthly"), (40, 30))
        self.assertEqual(report_selection_policy("weekly"), (25, 15))

    def test_monthly_controls_and_payload_are_wired(self) -> None:
        html = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
        form_js = (ROOT / "web" / "js" / "form.js").read_text(encoding="utf-8")
        progress_js = (ROOT / "web" / "js" / "progress.js").read_text(encoding="utf-8")

        self.assertIn('id="reportMode"', html)
        self.assertIn('id="reportMonth"', html)
        self.assertIn("report_mode: fields.reportMode.value", form_js)
        self.assertIn("report_month: fields.reportMonth.value", form_js)
        self.assertIn("不设页数上限", form_js)
        self.assertIn("连续 5 页无窗口内帖子后停止", progress_js)

    def test_progress_and_help_ui_keep_the_compact_flow(self) -> None:
        html = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
        main_js = (ROOT / "web" / "js" / "main.js").read_text(encoding="utf-8")
        help_js = (ROOT / "web" / "js" / "help.js").read_text(encoding="utf-8")
        progress_js = (ROOT / "web" / "js" / "progress.js").read_text(encoding="utf-8")
        progress_css = (ROOT / "web" / "css" / "progress.css").read_text(encoding="utf-8")
        comments_js = (ROOT / "web" / "js" / "comment_review.js").read_text(encoding="utf-8")

        self.assertIn('id="helpOverlay" class="help-overlay" aria-hidden="true"', html)
        self.assertIn('role="complementary"', html)
        self.assertNotIn("await helpController.load()", main_js)
        self.assertIn("loadingPromise", help_js)
        self.assertIn("progress-item.pending .progress-track", progress_css)
        self.assertIn("const PAGE_SIZE = 40", comments_js)
        self.assertNotIn("阶段 1/6", progress_js)


if __name__ == "__main__":
    unittest.main()
