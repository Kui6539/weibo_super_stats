from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from core.cache import CacheError, CacheStore, sanitize_for_cache


class CacheStoreTests(unittest.TestCase):
    def test_init_creates_cache_dirs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = CacheStore(Path(tmp))
            store.init()
            self.assertTrue(store.cache_dir.is_dir())
            self.assertTrue(store.comments_dir.is_dir())

    def test_write_and_read_json(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = CacheStore(Path(tmp))
            store.write_json("sample.json", {"ok": True})
            self.assertEqual(store.read_json("sample.json"), {"ok": True})

    def test_broken_json_raises_friendly_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = CacheStore(Path(tmp))
            store.init()
            (store.cache_dir / "broken.json").write_text("{bad", encoding="utf-8")
            with self.assertRaises(CacheError):
                store.read_json("broken.json")

    def test_temporary_cache_lock_reuses_temp_and_failure_preserves_previous(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, patch("core.cache.time.sleep"):
            store = CacheStore(Path(tmp))
            replace = Path.replace
            attempts = []

            def locked_once(path, dest):
                attempts.append(path)
                if len(attempts) == 1:
                    raise PermissionError()
                return replace(path, dest)

            with patch.object(Path, "replace", locked_once):
                store.write_stage("posts_scored", [{"post_id": "old"}])
            self.assertEqual(attempts, [attempts[0]] * 2)
            with patch.object(Path, "replace", side_effect=PermissionError()), self.assertRaises(PermissionError):
                store.write_stage("posts_scored", [{"post_id": "new"}])
            self.assertEqual(store.read_stage("posts_scored"), [{"post_id": "old"}])
            self.assertFalse(list(store.cache_dir.glob("*.tmp")))

    def test_sensitive_fields_removed(self) -> None:
        clean = sanitize_for_cache({"cookie": "secret", "nested": {"access_token": "abc", "content": "ok"}})
        self.assertNotIn("cookie", clean)
        self.assertNotIn("access_token", clean["nested"])
        self.assertEqual(clean["nested"]["content"], "ok")

    def test_comment_cache_is_shared_between_runs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            shared = root / "shared_comments"
            first = CacheStore(root / "output" / "run_1", shared_comments_dir=shared)
            second = CacheStore(root / "output" / "run_2", shared_comments_dir=shared)
            payload = {"author_replies": 1, "top_comments": [{"user_name": "A"}], "all_comments": [{"user_name": "A"}]}

            first.write_comment_cache("123", payload)

            with patch.object(second, "_legacy_comment_cache_paths", wraps=second._legacy_comment_cache_paths) as legacy:
                self.assertEqual(second.read_comment_cache("123"), payload)
                legacy.assert_not_called()
            self.assertTrue((second.comments_dir / "post_123.json").exists())
            self.assertTrue((shared / "post_123.json").exists())

    def test_shared_comment_cache_imports_legacy_run_cache(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            output = root / "output"
            legacy = CacheStore(output / "run_1")
            payload = {"author_replies": 0, "top_comments": [{"user_name": "A"}], "all_comments": [{"user_name": "A"}]}
            legacy.write_comment_cache("456", payload)
            current = CacheStore(output / "run_2", shared_comments_dir=root / "shared_comments")

            self.assertEqual(current.read_comment_cache("456"), payload)
            self.assertTrue((root / "shared_comments" / "post_456.json").exists())


if __name__ == "__main__":
    unittest.main()

