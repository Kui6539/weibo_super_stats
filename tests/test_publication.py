"""Four publication modes and their local review workflow, entirely offline."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
import threading
from http.server import ThreadingHTTPServer
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from core.birthday_runs import BirthdayExport, list_packages, resolve_package
from core.config import build_crawl_config, normalize_preset, validate_config_payload
from core.crawl_types import CrawlConfig
from core.job import CrawlJob
from export.image_report.models import REPORT_THEMES, default_theme, set_default_theme
from modules.birthday import write_json, write_review
from server.handlers import AppRequestHandler


def sample_bundle(folder):
    folder.mkdir(parents=True)
    bundle = dict(
        report_mode="birthday",
        candidate_mode="wide",
        window_start="2026-10-20T00:00:00",
        window_end="2026-11-01T00:00:00",
        posts=[
            dict(
                post_id="12",
                user_name="测试",
                content="生日快乐",
                post_url="https://weibo.com/12/abc",
                top_comments_data=[dict(user_name="_warma_", text="谢谢")],
            )
        ],
    )
    write_json(folder / "birthday_candidates.json", bundle)
    write_review(bundle, folder)


class PublicationTests(unittest.TestCase):
    def test_birthday_preflight_and_config_ignore_hidden_controls(self):
        with TemporaryDirectory() as td:
            payload = dict(
                report_mode="birthday",
                birthday_year="2027",
                birthday_strict=True,
                birthday_refresh=True,
                cookie="SUB=fixture",
                super_topic="100808abc",
                output_dir=td,
                topic_comment_factor="invalid",
                max_pages="invalid",
                report_exports=[],
            )
            cfg, root = build_crawl_config(payload)
            self.assertEqual(cfg.report_mode, "birthday")
            self.assertTrue(cfg.birthday_strict and cfg.birthday_refresh)
            self.assertEqual(str(cfg.window_start), "2027-10-20 00:00:00")
            self.assertEqual(str(cfg.window_end), "2027-11-01 00:00:00")
            self.assertEqual(root, Path(td).resolve())
            self.assertFalse([c for c in validate_config_payload(payload) if c["status"] == "error"])
            preset = normalize_preset(payload)
            self.assertEqual((preset["birthday_year"], preset["birthday_strict"]), ("2027", True))
            self.assertNotIn("birthday_refresh", preset)
            payload["birthday_year"] = "20"
            self.assertIn(
                "birthday_period",
                [c["id"] for c in validate_config_payload(payload) if c["status"] == "error"],
            )
            with self.assertRaises(ValueError):
                build_crawl_config(payload)

    def test_themes_only_change_when_explicitly_set(self):
        with (
            TemporaryDirectory() as td,
            patch("export.image_report.models.__file__", str(Path(td) / "models.py")),
        ):
            self.assertEqual(default_theme(), "sunny")
            self.assertFalse((Path(td) / "theme.json").exists())
            for name in REPORT_THEMES:
                self.assertEqual(set_default_theme(name), name)
                self.assertEqual(default_theme(), name)
            with self.assertRaises(ValueError):
                set_default_theme("unsupported")
            self.assertEqual(default_theme(), name)

    def test_collect_does_not_replace_previous_package(self):
        with (
            TemporaryDirectory() as td,
            patch("core.job.console_log"),
            patch("modules.birthday.ActivityPipeline") as pipeline,
        ):
            root = Path(td)
            original = root / "birthday_2026"
            sample_bundle(original)
            saved = (original / "birthday_candidates.json").read_bytes()
            pipeline.return_value.community_posts.return_value = []
            pipeline.return_value.audit = []
            cfg, _ = build_crawl_config(
                dict(report_mode="birthday", super_topic="100808abc", cookie="fixture")
            )
            with patch("requests.sessions.Session.request", side_effect=AssertionError("unexpected HTTP")):
                job = CrawlJob(cfg, root)
                job._run()
            self.assertEqual(job.status, "completed", job.error)
            new = Path(job.result["run_dir"])
            self.assertNotEqual(new, original)
            self.assertEqual(saved, (original / "birthday_candidates.json").read_bytes())
            self.assertTrue(Path(job.result["birthday_review"]).is_file())
            self.assertTrue(Path(job.result["zip_path"]).is_file())
            self.assertNotIn("selection", [s["id"] for s in job.snapshot()["subtasks"]])
            with patch("core.birthday_runs.package_roots", return_value={root}):
                self.assertEqual({row["path"] for row in list_packages()}, {str(new), str(original)})
                self.assertEqual(resolve_package(new), new)
                with self.assertRaises(ValueError):
                    resolve_package(root / "other")

    def test_offline_publish_rejects_invalid_selection_and_never_crawls(self):
        with (
            TemporaryDirectory() as td,
            patch("core.job.console_log"),
            patch("core.job.WeiboSuperTopicCrawler") as crawler,
        ):
            folder = Path(td) / "birthday_2026"
            sample_bundle(folder)
            for ids in [[], None, [False], [{}]]:
                with self.assertRaises(ValueError):
                    BirthdayExport.parse({"selected_post_ids": ids})
            cfg = CrawlConfig("", "", report_mode="birthday")
            job = CrawlJob(cfg, folder, birthday_export=BirthdayExport(("missing",), False))
            job._run()
            self.assertEqual(job.status, "failed")
            self.assertEqual(list(folder.glob("final_*")), [])
            job = CrawlJob(cfg, folder, birthday_export=BirthdayExport(("12",), False))
            job._run()
            self.assertEqual(job.status, "completed", job.error)
            self.assertEqual(job.result["selected_count"], 1)
            self.assertTrue(Path(job.result["image_report_preview"]).is_file())
            with ZipFile(job.result["zip_path"]) as archive:
                self.assertIsNone(archive.testzip())
            crawler.assert_not_called()

    def test_publication_controls_and_offline_export(self):
        try:
            from playwright.sync_api import sync_playwright, Error
        except ImportError:
            self.skipTest("未安装 Playwright")
        with TemporaryDirectory() as td, sync_playwright() as pw:
            root = Path(td)
            sample_bundle(root / "birthday_2026")
            write_json(root / "config.json", {"global": {"cookie": "local-test-only"}})
            with (
                patch("core.config.CONFIG_PATH", root / "config.json"),
                patch("export.image_report.models.__file__", str(root / "models.py")),
                patch("core.birthday_runs.package_roots", return_value={root}),
                patch("core.job._current_job", None),
                patch("core.job.console_log"),
                patch("server.handlers.open_local_path") as open_path,
                patch("server.handlers.scan_output_history", return_value={"items": []}),
                patch("server.handlers.load_history", return_value={"items": []}),
                ThreadingHTTPServer(("127.0.0.1", 0), AppRequestHandler) as server,
            ):
                worker = threading.Thread(target=server.serve_forever, daemon=True)
                worker.start()
                try:
                    try:
                        browser = pw.chromium.launch(channel="msedge", headless=True)
                    except Error:
                        try:
                            browser = pw.chromium.launch(headless=True)
                        except Error as exc:
                            if "Executable doesn't exist" in str(exc):
                                self.skipTest("本地未安装截图浏览器")
                            raise
                    page = browser.new_page(viewport={"width": 1320, "height": 900})
                    page.set_default_timeout(7000)
                    errors, requests = [], []
                    page.on("pageerror", lambda exc: errors.append(str(exc)))
                    page.on("request", lambda req: requests.append(req.url))
                    page.goto(f"http://127.0.0.1:{server.server_port}/")
                    page.wait_for_selector("#presetSelect option", state="attached")
                    self.assertEqual(page.locator("#reportMode option").count(), 4)
                    self.assertEqual(page.inner_text("#cookieSummary"), "已载入本地配置")
                    self.assertNotIn("local-test-only", page.inner_text("#cookiePanel"))
                    self.assertTrue(page.locator("#autoCookieBtn").is_visible())
                    for selector in (
                        "#presetPanel",
                        "#loginOptions",
                        "#periodDialog",
                        "#periodHint",
                        "#cookie",
                    ):
                        self.assertFalse(page.locator(selector).is_visible())
                    buttons = page.locator("#cookiePanel button:visible")
                    self.assertEqual(buttons.all_text_contents(), ["打开调试浏览器", "读取 Cookie"])
                    self.assertEqual(page.locator("#loginToggleBtn").count(), 0)
                    page.click("#presetToggleBtn")
                    self.assertTrue(page.locator("#presetPanel").is_visible())
                    page.click("#presetToggleBtn")
                    self.assertFalse(page.locator("#presetPanel").is_visible())
                    advanced = page.locator("#advancedModeToggle")
                    advanced.check()
                    self.assertTrue(page.locator("#loginOptions").is_visible())
                    self.assertFalse(page.locator("#cookie").is_visible())
                    page.click("#cookieExpandBtn")
                    self.assertTrue(page.locator("#cookie").is_visible())
                    advanced.uncheck()
                    self.assertFalse(page.locator("#loginOptions").is_visible())
                    advanced.check()
                    self.assertFalse(page.locator("#cookie").is_visible())
                    advanced.uncheck()
                    viewport = page.viewport_size
                    for width in (390, 1350):
                        page.set_viewport_size({"width": width, "height": 840})
                        first, second = [buttons.nth(i).bounding_box() for i in range(2)]
                        self.assertAlmostEqual(first["width"], second["width"], delta=1)
                        self.assertAlmostEqual(first["y"], second["y"], delta=1)
                        self.assertTrue(page.locator("#cookiePanel").evaluate(
                            "el => el.scrollWidth <= el.clientWidth + 1"))
                    page.set_viewport_size(viewport)
                    page.fill("#windowStart", "2026-02-02T04:00")
                    for name, word in (
                        ("monthly", "自然月"),
                        ("activity", "非二创"),
                        ("weekly", "25"),
                        ("birthday", "10 月"),
                    ):
                        page.select_option("#reportMode", name)
                        self.assertFalse(page.locator("#periodHint").is_visible())
                        page.click("#periodInfoBtn")
                        self.assertIn(word, page.inner_text("#periodHint"))
                        page.keyboard.press("Escape")
                        self.assertFalse(page.locator("#periodDialog").is_visible())
                    self.assertEqual(page.input_value("#windowStart"), "2026-02-02T04:00")
                    self.assertFalse(page.locator("#reportFormats").is_visible())
                    self.assertEqual(page.locator("#reportTheme, #reportThemeField").count(), 0)
                    self.assertTrue(page.locator("#edgeDebugBtn").is_visible())
                    self.assertEqual(default_theme(), "sunny")
                    page.select_option("#birthdayAction", "export")
                    with page.expect_response("**/api/birthday/open-review") as review_request:
                        page.click("#birthdayReviewBtn")
                    self.assertTrue(review_request.value.ok)
                    self.assertEqual(
                        open_path.call_args.args[0], root / "birthday_2026" / "birthday_review.html"
                    )
                    self.assertFalse(page.locator("#cookiePanel").is_visible())
                    page.set_input_files(
                        "#birthdaySelection",
                        dict(
                            name="selection.json",
                            mimeType="application/json",
                            buffer=json.dumps({"selected_post_ids": ["12"]}).encode(),
                        ),
                    )
                    page.set_viewport_size({"width": 390, "height": 844})
                    page.click("#themeToggleBtn")
                    self.assertTrue(page.locator("#birthdayPublish").is_visible())
                    self.assertTrue(page.locator(".form-panel").evaluate("(panel) => panel.scrollWidth <= panel.clientWidth"))
                    page.check("#birthdayHtmlOnly")
                    page.click("#startBtn")
                    page.get_by_text("入选 1 条", exact=True).wait_for()
                    self.assertFalse(page.locator("#cacheTools").is_visible())
                    self.assertEqual(len(list(root.glob("birthday_2026/final_*/preview.html"))), 1)
                    self.assertFalse(any("/api/cookie/" in url or "/api/start" in url for url in requests))
                    self.assertEqual(errors, [])
                finally:
                    if "browser" in locals():
                        browser.close()
                    server.shutdown()
                    worker.join(timeout=3)
