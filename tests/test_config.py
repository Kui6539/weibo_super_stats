from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

import core.config as config


class ConfigTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.old_path = config.CONFIG_PATH
        config.CONFIG_PATH = Path(self.tmp.name) / "weibo_stats_config.json"

    def tearDown(self) -> None:
        config.CONFIG_PATH = self.old_path
        self.tmp.cleanup()

    def test_default_config_loads_when_missing(self) -> None:
        data = config.load_config()
        self.assertEqual(data["version"], 4)
        self.assertIn("presets", data)
        self.assertIn("global", data)

    def test_old_config_migrates(self) -> None:
        data = config.migrate_config({"super_topic": "100808abc", "advanced_mode": True})
        self.assertEqual(data["version"], 4)
        flat = config.flatten_active_config(data)
        self.assertEqual(flat["super_topic"], "100808abc")
        self.assertEqual(flat["advanced_mode"], "true")

    def test_clear_cookie_preserves_other_config(self) -> None:
        config.save_config({"super_topic": "100808abc", "cookie": "SUB=secret", "output_dir": "output"})
        cleared = config.clear_config("cookie")
        self.assertEqual(cleared["cookie"], "")
        self.assertEqual(cleared["super_topic"], "100808abc")

    def test_log_position_migrates_and_normalizes(self) -> None:
        data = config.migrate_config({"log_position": {"mode": "panel", "left": "123.8", "top": 99.2}})
        self.assertEqual(data["global"]["log_position"], {"mode": "panel", "left": 123, "top": 99})

        fallback = config.migrate_config({"log_position": {"mode": "bad", "left": -10, "top": "bad"}})
        self.assertEqual(fallback["global"]["log_position"], {"mode": "bubble", "left": 0, "top": 86})

    def test_cookie_browser_migrates_and_normalizes(self) -> None:
        chrome = config.migrate_config({"cookie_browser": "Chrome"})
        self.assertEqual(chrome["global"]["cookie_browser"], "chrome")

        fallback = config.migrate_config({"cookie_browser": "firefox"})
        self.assertEqual(fallback["global"]["cookie_browser"], "edge")

    def test_help_auto_popup_preference_is_global(self) -> None:
        migrated = config.migrate_config({"suppress_help_on_startup": "true"})
        self.assertTrue(migrated["global"]["suppress_help_on_startup"])

        saved = config.save_user_config({"suppress_help_on_startup": True})
        self.assertTrue(saved["suppress_help_on_startup"])
        self.assertTrue(config.app_defaults()["suppress_help_on_startup"])

        config.save_user_config({"super_topic": "100808abc"})
        self.assertTrue(config.load_config()["global"]["suppress_help_on_startup"])

    def test_monthly_config_uses_full_calendar_month_without_page_limit(self) -> None:
        cfg, _output_dir = config.build_crawl_config(
            {
                "super_topic": "100808abc",
                "cookie": "SUB=secret",
                "report_mode": "monthly",
                "report_month": "2026-07",
                "max_pages": "not-used",
                "topic_comment_factor": "1.0",
                "pause_seconds": "1.0",
                "likes_weight": "0.3",
                "comment_weight": "0.5",
                "author_reply_weight": "0.2",
                "repost_weight": "0.1",
                "output_dir": str(Path(self.tmp.name) / "output"),
            }
        )

        self.assertEqual(cfg.report_mode, "monthly")
        self.assertEqual(cfg.report_month, "2026-07")
        self.assertEqual(cfg.window_start, config.datetime(2026, 7, 1))
        self.assertEqual(cfg.window_end, config.datetime(2026, 8, 1))
        self.assertEqual(cfg.days_window, 31)
        self.assertEqual(cfg.max_pages, 0)

    def test_parse_report_month_handles_december(self) -> None:
        start, end = config.parse_report_month("2026-12")
        self.assertEqual(start, config.datetime(2026, 12, 1))
        self.assertEqual(end, config.datetime(2027, 1, 1))


if __name__ == "__main__":
    unittest.main()
