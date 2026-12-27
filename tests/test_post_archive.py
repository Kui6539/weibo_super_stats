from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from modules.post_archive import PostArchiveStore


class PostArchiveStoreTests(unittest.TestCase):
    def test_archive_merges_same_post_and_keeps_highest_metrics(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = PostArchiveStore(Path(tmp) / "archive")
            store.merge_posts("100808abc", [{"post_id": "1", "likes": 5, "content": "short"}])
            result = store.merge_posts(
                "100808abc",
                [{"post_id": "1", "likes": 3, "comments": 2, "content": "a much longer post body"}],
                {"fresh_total_count": 1},
            )

            rows = store.load_posts("100808abc")

            self.assertEqual(result["after"], 1)
            self.assertEqual(rows[0]["likes"], 5)
            self.assertEqual(rows[0]["comments"], 2)
            self.assertEqual(rows[0]["content"], "a much longer post body")

    def test_archive_bootstraps_legacy_posts_raw(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            run_cache = root / "output" / "20260801_000000" / "cache"
            run_cache.mkdir(parents=True)
            (run_cache / "run_config.json").write_text(
                json.dumps({"super_topic_id": "100808abc"}),
                encoding="utf-8",
            )
            (run_cache / "posts_raw.json").write_text(
                json.dumps([{"post_id": "legacy", "likes": 8}]),
                encoding="utf-8",
            )
            store = PostArchiveStore(root / "archive", legacy_output_roots=[root / "output"])

            rows = store.load_posts("100808abc")

            self.assertEqual([row["post_id"] for row in rows], ["legacy"])


if __name__ == "__main__":
    unittest.main()
