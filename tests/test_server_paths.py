from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from server.handlers import ROOT_DIR, resolve_report_file_path


class ReportPathTests(unittest.TestCase):
    def test_relative_report_path_stays_inside_project(self) -> None:
        with patch("server.handlers.load_saved_config", return_value={"output_dir": "output"}):
            self.assertEqual(resolve_report_file_path("README.md"), (ROOT_DIR / "README.md").resolve())

    def test_external_report_path_is_allowed_only_when_configured_output_root(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            report = Path(temp) / "weekly_report.md"
            report.write_text("# report", encoding="utf-8")
            with patch("server.handlers.load_saved_config", return_value={"output_dir": temp}):
                self.assertEqual(resolve_report_file_path(str(report)), report.resolve())

    def test_external_report_path_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            report = Path(temp) / "secret.md"
            report.write_text("secret", encoding="utf-8")
            with patch("server.handlers.load_saved_config", return_value={"output_dir": "output"}):
                self.assertIsNone(resolve_report_file_path(str(report)))

    def test_missing_or_directory_path_is_rejected(self) -> None:
        with patch("server.handlers.load_saved_config", return_value={"output_dir": "output"}):
            self.assertIsNone(resolve_report_file_path(""))
            self.assertIsNone(resolve_report_file_path("."))

    def test_non_markdown_file_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory(dir=ROOT_DIR) as temp:
            secret = Path(temp) / "secret.txt"
            secret.write_text("secret", encoding="utf-8")
            with patch("server.handlers.load_saved_config", return_value={"output_dir": "output"}):
                self.assertIsNone(resolve_report_file_path(str(secret)))


if __name__ == "__main__":
    unittest.main()
