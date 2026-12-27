from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from modules.weibo_emoticons import (
    API_INDEX_TTL_SECONDS,
    _api_payload_to_index,
    _load_or_fetch_index,
    ensure_weibo_emoticon_assets,
    extract_weibo_emoticon_names,
)


class WeiboEmoticonTests(unittest.TestCase):
    def test_extract_weibo_emoticon_names(self) -> None:
        self.assertEqual(extract_weibo_emoticon_names("你好[哈哈][doge]", "再见[泪]"), {"哈哈", "doge", "泪"})

    def test_api_payload_to_index_includes_newer_emoticons(self) -> None:
        index = _api_payload_to_index(
            [
                {
                    "phrase": "[捂嘴哭]",
                    "url": "https://face.t.sinajs.cn/t4/appstyle/expression/ext/normal/b4/2025_wuzuiku_mobile.png",
                    "type": "face",
                }
            ]
        )

        self.assertEqual(
            index["捂嘴哭"]["source"],
            "https://face.t.sinajs.cn/t4/appstyle/expression/ext/normal/b4/2025_wuzuiku_mobile.png",
        )

    def test_ensure_assets_reuses_shared_cache_without_copying_to_output_dirs(self) -> None:
        class FakeResponse:
            status_code = 200
            content = b"png-bytes"

            def __init__(self, payload=None) -> None:
                self._payload = payload

            def raise_for_status(self) -> None:
                return None

            def json(self):
                return self._payload

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cache_dir = root / "persistent"
            out1 = root / "run1" / "emoticons"
            out2 = root / "run2" / "emoticons"
            index_url = "https://example.test/index.json"
            payload = {
                "哈哈": {
                    "class": "d_haha",
                    "source": "https://example.test/d_haha.png",
                }
            }

            def fake_get(url, *args, **kwargs):
                if url == index_url:
                    return FakeResponse(payload)
                if "emotions.json" in url:
                    return FakeResponse([])
                return FakeResponse()

            with patch("modules.weibo_emoticons.requests.get", side_effect=fake_get) as get_mock:
                assets, warnings = ensure_weibo_emoticon_assets(
                    out1,
                    names={"哈哈"},
                    download_all=False,
                    cache_dir=cache_dir,
                    index_url=index_url,
                )

            self.assertFalse(warnings)
            self.assertEqual((out1.parent / assets["哈哈"]).resolve(), (cache_dir / "d_haha.png").resolve())
            self.assertTrue((cache_dir / "d_haha.png").exists())
            self.assertFalse(out1.exists())
            self.assertEqual(get_mock.call_count, 3)

            with patch("modules.weibo_emoticons.requests.get", side_effect=AssertionError("should not download")):
                assets, warnings = ensure_weibo_emoticon_assets(
                    out2,
                    names={"哈哈"},
                    download_all=False,
                    cache_dir=cache_dir,
                    index_url=index_url,
                )

            self.assertFalse(warnings)
            self.assertEqual((out2.parent / assets["哈哈"]).resolve(), (cache_dir / "d_haha.png").resolve())
            self.assertFalse(out2.exists())

    def test_offline_reports_use_bundled_assets_and_never_request_unknown_tokens(self):
        with tempfile.TemporaryDirectory() as tmp:
            assets = Path(tmp) / "assets"
            cache = Path(tmp) / "cache"
            preview = Path(tmp) / "report"
            assets.mkdir()
            index = {"哈哈": {"class": "d_haha", "source": "https://example.test/d_haha.png"}}
            (assets / "index.json").write_text(json.dumps(index), encoding="utf8")
            (assets / "d_haha.png").write_bytes(b"mock png")
            with (
                patch.dict(os.environ, {"WEIBO_STATS_EMOTICON_DIR": str(assets)}),
                patch("modules.weibo_emoticons.DEFAULT_EMOTICON_CACHE_DIR", cache),
                patch("modules.weibo_emoticons.requests.get") as get,
            ):
                local, warnings = ensure_weibo_emoticon_assets(
                    output_dir=preview, names={"哈哈", "未缓存"}, allow_download=False)
                self.assertTrue(warnings)
                self.assertEqual((preview / local["哈哈"]).resolve(), assets / "d_haha.png")
                self.assertFalse(cache.exists())
                same, warnings = ensure_weibo_emoticon_assets(output_dir=preview, names={"哈哈"})
                self.assertEqual(same, local)
                self.assertFalse(warnings)
                get.assert_not_called()

    def test_cold_index_checks_api_once_even_for_unknown_text(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            index_path = Path(tmp) / "index.json"
            known = {"哈哈": {"source": "https://example.test/haha.png"}}
            with (
                patch("modules.weibo_emoticons._fetch_h5_index", return_value=(known, [])),
                patch("modules.weibo_emoticons._fetch_api_index", return_value=({}, [])) as api,
            ):
                self.assertEqual(_load_or_fetch_index(index_path, "unused", {"编辑说明"}), (known, []))
            api.assert_called_once()
            self.assertEqual(json.loads(index_path.read_text(encoding="utf-8")), known)

    def test_warm_index_rechecks_absent_names_only_after_freshness_window(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            index_path = Path(tmp) / "index.json"
            known = {"哈哈": {"source": "https://example.test/haha.png"}}
            index_path.write_text(json.dumps(known), encoding="utf-8")
            new = {"新表情": {"source": "https://example.test/new.png"}}
            with (
                patch("modules.weibo_emoticons.time.time", return_value=100_000) as now,
                patch("modules.weibo_emoticons._fetch_api_index", side_effect=[({}, []), (new, [])]) as api,
            ):
                self.assertEqual(_load_or_fetch_index(index_path, "unused", {"编辑说明"}), (known, []))
                now.return_value += 1
                self.assertEqual(_load_or_fetch_index(index_path, "unused", {"新表情"}), (known, []))
                self.assertEqual(api.call_count, 1)
                now.return_value += API_INDEX_TTL_SECONDS
                self.assertEqual(_load_or_fetch_index(index_path, "unused", {"新表情"}), (known | new, []))

    def test_failed_refresh_retains_warning_and_retries_on_next_run(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            index_path = Path(tmp) / "index.json"
            known = {"哈哈": {"source": "https://example.test/haha.png"}}
            index_path.write_text(json.dumps(known), encoding="utf-8")
            warning = ["表情 API 超时"]
            with (
                patch("modules.weibo_emoticons._fetch_api_index", side_effect=[({}, warning), ({}, [])]) as api,
            ):
                self.assertEqual(_load_or_fetch_index(index_path, "unused", {"编辑说明"}), (known, warning))
                self.assertEqual(api.call_count, 1)
                self.assertEqual(_load_or_fetch_index(index_path, "unused", {"编辑说明"}), (known, []))

    def test_cold_index_retries_api_error_if_the_requested_name_is_still_missing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            index_path = Path(tmp) / "index.json"
            known = {"哈哈": {"source": "https://example.test/haha.png"}}
            new = {"新表情": {"source": "https://example.test/new.png"}}
            warning = ["表情 API 超时"]
            with (
                patch("modules.weibo_emoticons._fetch_h5_index", return_value=(known, [])),
                patch("modules.weibo_emoticons._fetch_api_index", side_effect=[({}, warning), (new, [])]) as api,
            ):
                self.assertEqual(_load_or_fetch_index(index_path, "unused", {"新表情"}), (known | new, warning))
                self.assertEqual(api.call_count, 2)

    def test_index_write_failure_keeps_fetched_entries_available(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            index_path = Path(tmp) / "index.json"
            known = {"哈哈": {"source": "https://example.test/haha.png"}}
            with (
                patch("modules.weibo_emoticons._fetch_h5_index", return_value=(known, [])),
                patch("modules.weibo_emoticons._fetch_api_index", return_value=({}, [])),
                patch("modules.weibo_emoticons._write_json_atomic", side_effect=PermissionError("index is busy")),
            ):
                index, warnings = _load_or_fetch_index(index_path, "unused", {"哈哈"})
                self.assertEqual(index, known)
                self.assertIn("PermissionError", warnings[0])


if __name__ == "__main__":
    unittest.main()
