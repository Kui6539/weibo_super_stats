from __future__ import annotations

import json
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

import core.config as config_module
import core.history as history_module
from core.crawl_types import CrawlConfig
from core.job import CrawlJob
from server.handlers import AppRequestHandler
from tests.helpers import assert_json_ok


class ApiContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._old_config_path = config_module.CONFIG_PATH
        cls._old_history_path = history_module.HISTORY_PATH
        cls._temp_config_dir = tempfile.TemporaryDirectory()
        config_module.CONFIG_PATH = Path(cls._temp_config_dir.name) / "weibo_stats_config.json"
        history_module.HISTORY_PATH = Path(cls._temp_config_dir.name) / "weibo_stats_history.json"
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), AppRequestHandler)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.base_url = f"http://127.0.0.1:{cls.server.server_address[1]}"

    @classmethod
    def tearDownClass(cls) -> None:
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(timeout=3)
        config_module.CONFIG_PATH = cls._old_config_path
        history_module.HISTORY_PATH = cls._old_history_path
        cls._temp_config_dir.cleanup()

    def test_defaults_status_and_cookie_contracts(self) -> None:
        defaults = self.get_json("/api/defaults")
        assert_json_ok(self, defaults)
        self.assertIn("defaults", defaults)
        self.assertEqual(defaults["defaults"].get("cookie"), "")
        self.assertIn("version", defaults["defaults"])

        status = self.get_json("/api/status")
        assert_json_ok(self, status)
        self.assertIn("job", status)

        cookie = self.post_json("/api/check-cookie", {"cookie": "", "super_topic": ""})
        assert_json_ok(self, cookie)
        self.assertEqual(cookie["data"]["login_state"], "invalid")
        self.assertNotIn("Traceback", json.dumps(cookie, ensure_ascii=False))

    def test_preflight_returns_checks_without_starting_task(self) -> None:
        payload = {
            "super_topic": "",
            "cookie": "",
            "window_start": "2026-05-02T04:00",
            "window_end": "2026-05-01T04:00",
            "max_pages": "0",
            "pause_seconds": "-1",
            "topic_comment_factor": "0.1",
            "output_dir": str(Path(self._temp_config_dir.name) / "output"),
        }
        response = self.post_json("/api/preflight", payload)
        assert_json_ok(self, response)
        self.assertFalse(response["data"]["can_start"])
        self.assertTrue(response["data"]["checks"])

    def test_preflight_blocks_duplicate_topic_issue(self) -> None:
        history_module.save_history({
            "items": [
                {
                    "run_id": "20260512_010101",
                    "super_topic": "100808abc",
                    "super_topic_name": "原神",
                    "super_topic_id": "100808abc",
                    "report_title": "原神超话周报",
                    "issue": "6",
                    "status": "completed",
                    "report_dir": "output/20260512_010101",
                }
            ]
        })
        payload = {
            "super_topic": "https://weibo.com/p/100808abc/super_index",
            "issue": "第6期",
            "cookie": "",
            "window_start": "2026-05-24T04:00",
            "window_end": "2026-05-30T04:00",
            "max_pages": "80",
            "pause_seconds": "1.0",
            "topic_comment_factor": "1.0",
            "output_dir": str(Path(self._temp_config_dir.name) / "output"),
        }
        response = self.post_json("/api/preflight", payload)
        assert_json_ok(self, response)
        self.assertFalse(response["data"]["can_start"])
        duplicate_check = next(item for item in response["data"]["checks"] if item["id"] == "duplicate_issue")
        self.assertEqual(duplicate_check["status"], "error")
        self.assertIn("原神超话周报 第6期", duplicate_check["message"])

        for mode in ("monthly", "activity", "birthday"):
            other = self.post_json("/api/preflight", {**payload, "report_mode": mode})
            ids = {item["id"] for item in other["data"]["checks"]}
            self.assertTrue({"issue", "duplicate_issue"}.isdisjoint(ids), mode)

    def test_image_only_preview_accepts_listed_pages_of_current_or_reexported_report(self) -> None:
        with tempfile.TemporaryDirectory(dir=Path.cwd()) as tmp:
            folder = Path(tmp)
            page = folder / "page_01.jpg"
            page.write_bytes(b"image-content")
            (folder / "other.jpg").write_bytes(b"private")
            (folder / "selection.json").write_text("{}", encoding="utf-8")

            def url(name):
                return "/api/report-asset?" + urlencode({"run_dir": tmp, "path": name})

            with patch("server.handlers.get_current_job") as current:
                current.return_value.snapshot.return_value = {
                    "result": {"run_dir": tmp, "image_report_pages": [str(page)]}
                }
                with urlopen(self.base_url + url(page.name), timeout=5) as response:
                    self.assertEqual(response.read(), b"image-content")
                current.return_value = None
                self.assertFalse(self.get_json(url(page.name))["ok"])
                manifest = {"tool": "weibo_super_stats", "files": {"image_report_pages": [page.name]}}
                (folder / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
                with urlopen(self.base_url + url(page.name), timeout=5) as response:
                    self.assertEqual(response.read(), b"image-content")
                for name in ("other.jpg", "selection.json", "../outside.jpg"):
                    self.assertFalse(self.get_json(url(name))["ok"])
                (folder / "manifest.json").write_text("{", encoding="utf-8")
                self.assertFalse(self.get_json(url(page.name))["ok"])

    def test_status_only_skips_exact_revision_of_same_job(self) -> None:
        cfg = CrawlConfig("100808abc", "")
        job = CrawlJob(cfg, Path(self._temp_config_dir.name))
        with patch("server.handlers.get_current_job", return_value=job) as current:
            initial = self.get_json("/api/status")["job"]
            url = "/api/status?" + urlencode({"since": initial["revision"]})
            self.assertEqual(self.get_json(url)["job"], {"unchanged": True})
            self.assertEqual(self.get_json("/api/status")["job"], initial)
            job.update_progress(current=4, total=20, stage="crawl")
            self.assertEqual(self.get_json(url)["data"]["job"]["progress"]["current"], 4)
            current.return_value = CrawlJob(cfg, job.output_dir)
            self.assertNotEqual(self.get_json(url)["job"]["id"], job.id)

    def test_cache_status_and_reexport_error_contracts(self) -> None:
        cache_missing = self.post_json("/api/cache-status", {"run_dir": "output/not_exists_for_api_contract"})
        assert_json_ok(self, cache_missing)
        self.assertFalse(cache_missing["ok"])

        output_root = Path.cwd() / "output"
        output_root.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=output_root, prefix="api_contract_") as tmp:
            rel = Path(tmp).relative_to(Path.cwd())
            reexport = self.post_json("/api/reexport", {"run_dir": str(rel), "export_types": ["markdown"]})
            assert_json_ok(self, reexport)
            self.assertFalse(reexport["ok"])
            self.assertIn("error", reexport)
            self.assertNotIn("Traceback", json.dumps(reexport, ensure_ascii=False))

    def get_json(self, path: str) -> dict:
        return self._request("GET", path)

    def post_json(self, path: str, payload: dict) -> dict:
        return self._request("POST", path, payload)

    def _request(self, method: str, path: str, payload: dict | None = None) -> dict:
        body = None if payload is None else json.dumps(payload).encode("utf-8")
        request = Request(
            self.base_url + path,
            data=body,
            method=method,
            headers={"Content-Type": "application/json"},
        )
        try:
            with urlopen(request, timeout=5) as response:
                return json.loads(response.read().decode("utf-8"))
        except HTTPError as err:
            return json.loads(err.read().decode("utf-8"))


if __name__ == "__main__":
    unittest.main()
