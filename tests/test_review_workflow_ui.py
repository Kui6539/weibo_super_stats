"""Offline browser check of the full web app. No live account or server needed."""

from __future__ import annotations

import unittest
from pathlib import Path
from urllib.parse import parse_qs, urlsplit


class ReviewWorkflowUI(unittest.TestCase):
    def test_lazy_start_repair_and_review(self):
        try:
            from playwright.sync_api import sync_playwright, Error
        except ImportError:
            self.skipTest("本地未安装 Playwright")

        web = Path(__file__).resolve().parents[1] / "web"
        calls, errors, submitted = [], [], []
        item = dict(
            run_id="20261222_165912",
            status="completed",
            checkpoint="posts_scored",
            total_posts=133,
            candidate_count=25,
            selected_count=15,
            can_reexport=True,
        )
        people = [dict(key=str(i), rank=i, user_name=f"评论者{i}", user_id=str(i), comment_count=4,
                       comment_likes_total=20, commented_post_count=2, samples=[dict(text="样本")])
                  for i in range(1, 51)]
        job = dict(
            id="review",
            status="awaiting_selection",
            stage="selection",
            required_pick_count=1,
            integrity=dict(
                total=133, text_partial=1, comment_partial=8, comment_missing=0, comment_http_414=2, captured=833, declared=844
            ),
            candidates=[
                dict(
                    index=0, rank=1, user_name="测试", score=5, score_detail=dict(base_score=5, final_score=5)
                )
            ],
            comment_candidates=dict(comment_count_top3=people, comment_quality_top3=people),
            saved_selection=dict(indexes=[0]),
            revision="review:1",
        )

        job["candidates"].extend(dict(index=i, rank=i+1, user_name=f"作者{i}", score=1, content="正文")
                                 for i in range(1, 25))

        defaults = dict(report_mode="weekly", report_exports=["csv"], super_topic="测试超话")
        completed = None

        def answer(route):
            request = route.request
            path = urlsplit(request.url).path
            calls.append(path)
            if path.startswith("/api/"):
                result = {"ok": True}
                if path == "/api/defaults":
                    result["defaults"] = defaults
                elif path == "/api/topic-preview":
                    result.update(issue="42", topic_name="测试")
                elif path == "/api/report-asset":
                    route.fulfill(content_type="image/svg+xml", body='<svg xmlns="http://www.w3.org/2000/svg" width="5" height="5"/>')
                    return
                elif path in ("/api/history", "/api/history/scan"):
                    result["items"] = [item]
                elif path == "/api/history/resume":
                    submitted.append(request.post_data_json["repair"])
                    result["job"] = job
                elif path == "/api/status":
                    result["job"] = completed or ({"unchanged": True} if submitted else None)
                route.fulfill(json=result)
            else:
                local = web / (path.strip("/") or "index.html")
                if local.is_file() and local.resolve().is_relative_to(web):
                    route.fulfill(path=local)
                else:
                    route.fulfill(status=404, body="")

        with sync_playwright() as pw:
            try:
                browser = pw.chromium.launch(channel="msedge", headless=True)
            except Error:
                try:
                    browser = pw.chromium.launch(headless=True)
                except Error as exc:
                    if "Executable doesn't exist" in str(exc):
                        self.skipTest("本地未安装截图浏览器")
                    raise
            try:
                page = browser.new_page(viewport={"width": 1350, "height": 900})
                page.set_default_timeout(7000)
                page.on("pageerror", lambda e: errors.append(str(e)))
                page.route("**/*", answer)
                page.goto("http://127.0.0.1/")
                page.wait_for_selector("[data-history-resume]", state="attached")
                self.assertNotIn("/api/output/summary", calls)
                self.assertIn("/api/status", calls)
                page.wait_for_function("document.getElementById('issue').value === '42'")
                self.assertTrue(page.locator("#topicMeta").is_visible())
                self.assertNotIn("/api/help-doc", calls)
                for mode in ("monthly", "activity", "birthday"):
                    page.select_option("#reportMode", mode)
                    self.assertFalse(page.locator("#topicMeta").is_visible())
                    self.assertFalse(page.evaluate("'issue' in readForm()"))
                self.assertEqual(calls.count("/api/topic-preview"), 1)
                page.select_option("#reportMode", "weekly")
                self.assertEqual(page.evaluate("readForm().issue"), "42")
                self.assertEqual(page.locator("input[name=reportType]:checked").count(), 1)
                page.locator("#reportFormats summary").click()
                page.locator("input[name=reportType][value=long_images]").check()
                self.assertIn("2", page.locator("#formatCount").inner_text())
                page.locator("#historySearch").click()
                page.locator("[data-history-resume]").click()
                page.locator("input[name=retryField][value=images]").check()
                page.locator("[data-resume-start]").click()
                page.locator(".score-detail summary").click()
                self.assertEqual(submitted, [["images"]])
                self.assertIn("最终分数", page.locator(".score-detail").inner_text())
                self.assertIn("833/844", page.locator("#reviewQuality").inner_text())
                self.assertTrue(page.locator("#selectBtn").is_enabled())
                self.assertEqual(page.locator("#reportThemeField").count(), 0)
                self.assertIn("2 帖遇到 HTTP 414", page.locator("#reviewQuality").inner_text())
                panel = page.locator("#candidatePanel")
                rows = page.locator("#candidateList")
                tabs = page.locator("[data-review-tab]")
                self.assertEqual(tabs.count(), 3)
                self.assertTrue(rows.evaluate("el => (el.scrollTop = 540, el.scrollTop > 0)"))
                for index in (1, 2):
                    tabs.nth(index).click()
                    self.assertEqual(rows.evaluate("el => el.scrollTop"), 0)
                    self.assertEqual(panel.evaluate("el => el.scrollTop"), 0)
                    self.assertNotIn("最多3人", rows.inner_text())
                    self.assertEqual(page.locator(".review-person").count(), 40)
                    boxes = [tabs.nth(i).bounding_box() for i in range(3)]
                    self.assertLess(max(b["width"] for b in boxes) - min(b["width"] for b in boxes), 1)
                    self.assertLess(max(b["y"] for b in boxes) - min(b["y"] for b in boxes), 1)
                    bounds = panel.bounding_box()
                    left = boxes[0]["x"] - bounds["x"]
                    right = bounds["x"] + bounds["width"] - boxes[-1]["x"] - boxes[-1]["width"]
                    self.assertGreaterEqual(left, 16)
                    self.assertAlmostEqual(left, right, delta=2)
                    self.assertGreaterEqual(page.locator(".review-shortlist").bounding_box()["y"],
                                            rows.bounding_box()["y"])
                    page.locator('[data-review-move="2"][data-direction="-1"]').click()
                    self.assertIn("评论者2", page.locator(".review-winner").first.inner_text())
                    self.assertTrue(rows.evaluate("el => (el.scrollTop = 750, el.scrollTop > 0)"))
                    page.locator('[data-review-samples="5"]').evaluate("el => el.click()")
                    self.assertGreater(rows.evaluate("el => el.scrollTop"), 0)
                page.locator("#commentSearch").fill("评论者48")
                self.assertEqual(rows.evaluate("el => el.scrollTop"), 0)
                self.assertEqual(page.locator(".review-person").count(), 1)
                page.set_viewport_size({"width": 390, "height": 820})
                tabs.nth(1).click()
                self.assertLessEqual(panel.evaluate("el => el.scrollWidth - el.clientWidth"), 1)
                self.assertEqual(rows.evaluate("el => el.scrollTop"), 0)
                # A JPG-only export has no Markdown file to use as the asset base.
                target = r"C:\output\birthday_2026\final_1"
                completed = dict(
                    id="birthday", status="completed", report_mode="birthday",
                    result=dict(report_mode="birthday", run_dir=target, image_report_pages=[target + r"\pages\01.jpg"]),
                )
                defaults["suppress_help_on_startup"] = False
                page.reload()
                page.wait_for_selector("#helpOverlay.visible")
                self.assertFalse(page.locator("#helpSuppressAutoPopup").is_checked())
                page.locator("#helpCloseBtn").click()
                with page.expect_request("**/api/report-asset?*") as image:
                    page.locator("#previewBtn").click()
                params = parse_qs(urlsplit(image.value.url).query)
                self.assertEqual(params, {"path": ["pages/01.jpg"], "run_dir": [target]})
                self.assertNotIn("/api/report-preview", calls)
                self.assertEqual(page.locator("#previewModeBadge").inner_text(), "PIC")
                self.assertTrue(page.locator("#imagePreviewPanel").is_visible())
                self.assertLessEqual(page.locator("#layout").evaluate("el => el.scrollWidth - el.clientWidth"), 1)
                self.assertEqual(errors, [])
            finally:
                browser.close()
