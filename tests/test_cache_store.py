from __future__ import annotations

import tempfile
import unittest
import os
from pathlib import Path
from unittest.mock import patch

from core.cache import CACHE_ROOT_ENV, CacheError, CacheStore, sanitize_for_cache


class CacheStoreTests(unittest.TestCase):
    def test_init_creates_project_cache_dirs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            run_dir = Path(tmp) / "output" / "20260512_010101"
            root = Path(tmp) / "project_cache"
            store = CacheStore(run_dir, cache_root=root)
            store.init()
            self.assertEqual(store.cache_dir, root / run_dir.name)
            self.assertTrue(store.cache_dir.is_dir())
            self.assertTrue(store.comments_dir.is_dir())
            self.assertFalse((run_dir / "cache").exists())

    def test_legacy_run_cache_is_read_when_project_cache_missing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "project_cache"
            run_dir = Path(tmp) / "output" / "20260512_010101"
            legacy = run_dir / "cache"
            legacy.mkdir(parents=True)
            (legacy / "run_config.json").write_text("{}", encoding="utf-8")
            store = CacheStore(run_dir, cache_root=root)
            self.assertEqual(store.cache_dir, legacy.resolve())
            self.assertEqual(store.cache_location, "run_dir_legacy")

    def test_write_and_read_json(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = CacheStore(Path(tmp), cache_root=Path(tmp) / "project_cache")
            store.write_json("sample.json", {"ok": True})
            self.assertEqual(store.read_json("sample.json"), {"ok": True})

    def test_broken_json_raises_friendly_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = CacheStore(Path(tmp), cache_root=Path(tmp) / "project_cache")
            store.init()
            (store.cache_dir / "broken.json").write_text("{bad", encoding="utf-8")
            with self.assertRaises(CacheError):
                store.read_json("broken.json")

    def test_env_cache_root_is_used(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            run_dir = Path(tmp) / "output" / "20260512_010101"
            root = Path(tmp) / "env_cache"
            old = os.environ.get(CACHE_ROOT_ENV)
            try:
                os.environ[CACHE_ROOT_ENV] = str(root)
                store = CacheStore(run_dir)
                store.write_stage("run_config", {})
                self.assertTrue((root / run_dir.name / "run_config.json").exists())
            finally:
                if old is None:
                    os.environ.pop(CACHE_ROOT_ENV, None)
                else:
                    os.environ[CACHE_ROOT_ENV] = old

    def test_same_run_id_does_not_mix_project_cache_or_extracted_copy(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache_root = Path(tmp) / "project"
            first = Path(tmp) / "A" / "20261227_220000"
            other = Path(tmp) / "B" / first.name
            store = CacheStore(first, cache_root=cache_root)
            store.write_stage("run_config", {"issue": 7})
            self.assertTrue(store.owns_project_cache())
            self.assertTrue(CacheStore(first, cache_root).owns_project_cache())
            self.assertEqual(store.manifest_paths(portable=True)["selection_audit"], "cache/selection_audit.json")
            self.assertEqual(store.manifest_paths(portable=True)["location"], "run_dir_legacy")
            copy = CacheStore(other, cache_root=cache_root)
            self.assertFalse(copy.owns_project_cache())
            self.assertIsNone(copy.read_stage("run_config"))
            copy.write_stage("run_config", {"issue": 8})
            self.assertEqual(CacheStore(other, cache_root=cache_root).read_stage("run_config"), {"issue": 8})
            self.assertEqual(store.read_stage("run_config"), {"issue": 7})

    def test_legacy_local_cache_wins_and_manifest_cannot_redirect_ownership(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            run_dir = root / "reports" / "20261227_220000"
            project = root / "project"
            shared = project / run_dir.name
            shared.mkdir(parents=True)
            (shared / "run_config.json").write_text('{"issue": 2}', encoding="utf-8")
            legacy = run_dir / "cache"
            legacy.mkdir(parents=True)
            (legacy / "run_config.json").write_text('{"issue": 5}', encoding="utf-8")
            from core.cache import write_manifest_json
            write_manifest_json(run_dir, {"cache": {"cache_dir": str(shared), "location": "project_root"}})
            store = CacheStore(run_dir, cache_root=project)
            self.assertEqual(store.read_stage("run_config"), {"issue": 5})
            self.assertFalse(store.owns_project_cache())
            unmarked = CacheStore(root / "other" / run_dir.name, cache_root=project)
            self.assertEqual(unmarked.read_stage("run_config"), {"issue": 2})
            self.assertFalse(unmarked.owns_project_cache())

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

