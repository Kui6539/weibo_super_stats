from __future__ import annotations

import json
import os
import re
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable

from modules.post_normalizer import post_identity_keys
from modules.images.media_policy import merge_media_fields


ARCHIVE_SCHEMA_VERSION = 1
MAX_SNAPSHOTS = 80
NUMERIC_MAX_FIELDS = {
    "likes",
    "comments",
    "reposts",
    "engagement_total",
    "image_count",
    "downloaded_image_count",
}
MULTI_VALUE_FIELDS = {"original_image_urls", "image_local_paths"}


class PostArchiveStore:
    """Persistent per-topic post archive used to stabilize rotating Weibo feeds."""

    def __init__(self, archive_dir: Path, legacy_output_roots: Iterable[Path] | None = None) -> None:
        self.archive_dir = archive_dir.resolve()
        self.legacy_output_roots = [Path(path).resolve() for path in list(legacy_output_roots or [])]

    def load_posts(self, topic_id: str) -> list[dict[str, Any]]:
        document = self._load_document(topic_id)
        changed = self._bootstrap_legacy_outputs(document, topic_id)
        if changed:
            self._write_document(topic_id, document)
        return [dict(row) for row in list(document.get("posts") or []) if isinstance(row, dict)]

    def merge_posts(
        self,
        topic_id: str,
        posts: Iterable[dict[str, Any]],
        snapshot: dict[str, Any] | None = None,
    ) -> dict[str, int]:
        document = self._load_document(topic_id)
        self._bootstrap_legacy_outputs(document, topic_id)
        before = len(list(document.get("posts") or []))
        document["posts"] = _merge_post_lists(document.get("posts") or [], posts)
        if isinstance(snapshot, dict):
            snapshots = [row for row in list(document.get("snapshots") or []) if isinstance(row, dict)]
            snapshots.append({**snapshot, "recorded_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S")})
            document["snapshots"] = snapshots[-MAX_SNAPSHOTS:]
        self._write_document(topic_id, document)
        after = len(document["posts"])
        return {"before": before, "after": after, "added": max(0, after - before)}

    def _load_document(self, topic_id: str) -> dict[str, Any]:
        path = self._path(topic_id)
        if not path.exists():
            return _empty_document(topic_id)
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return _empty_document(topic_id)
        if not isinstance(data, dict):
            return _empty_document(topic_id)
        data.setdefault("schema_version", ARCHIVE_SCHEMA_VERSION)
        data.setdefault("topic_id", topic_id)
        data.setdefault("posts", [])
        data.setdefault("snapshots", [])
        data.setdefault("bootstrapped_output_roots", [])
        return data

    def _bootstrap_legacy_outputs(self, document: dict[str, Any], topic_id: str) -> bool:
        completed = {str(value) for value in list(document.get("bootstrapped_output_roots") or [])}
        changed = False
        posts = list(document.get("posts") or [])
        for output_root in self.legacy_output_roots:
            root_key = str(output_root)
            if root_key in completed:
                continue
            if output_root.exists():
                for run_dir in output_root.iterdir():
                    if not run_dir.is_dir():
                        continue
                    config_path = run_dir / "cache" / "run_config.json"
                    posts_path = run_dir / "cache" / "posts_raw.json"
                    if not config_path.exists() or not posts_path.exists():
                        continue
                    try:
                        config = json.loads(config_path.read_text(encoding="utf-8"))
                        if str(config.get("super_topic_id") or "").strip() != topic_id:
                            continue
                        rows = json.loads(posts_path.read_text(encoding="utf-8"))
                    except (OSError, json.JSONDecodeError, AttributeError):
                        continue
                    if isinstance(rows, list):
                        posts = _merge_post_lists(posts, rows)
                        changed = True
            completed.add(root_key)
            changed = True
        document["posts"] = posts
        document["bootstrapped_output_roots"] = sorted(completed)
        return changed

    def _write_document(self, topic_id: str, document: dict[str, Any]) -> Path:
        path = self._path(topic_id)
        document["schema_version"] = ARCHIVE_SCHEMA_VERSION
        document["topic_id"] = topic_id
        document["updated_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
        try:
            tmp.write_text(json.dumps(document, ensure_ascii=False, indent=2, default=str) + "\n", encoding="utf-8")
            tmp.replace(path)
        finally:
            tmp.unlink(missing_ok=True)
        return path

    def _path(self, topic_id: str) -> Path:
        safe_topic = re.sub(r"[^0-9A-Za-z_.-]", "_", str(topic_id or "").strip()) or "unknown"
        return self.archive_dir / f"topic_{safe_topic}.json"


def _empty_document(topic_id: str) -> dict[str, Any]:
    return {
        "schema_version": ARCHIVE_SCHEMA_VERSION,
        "topic_id": topic_id,
        "updated_at": "",
        "posts": [],
        "snapshots": [],
        "bootstrapped_output_roots": [],
    }


def _merge_post_lists(
    existing: Iterable[dict[str, Any]],
    incoming: Iterable[dict[str, Any]],
) -> list[dict[str, Any]]:
    result = [dict(row) for row in existing if isinstance(row, dict)]
    key_to_index: dict[str, int] = {}
    for index, row in enumerate(result):
        for key in post_identity_keys(row):
            key_to_index[key] = index

    for raw in incoming:
        if not isinstance(raw, dict):
            continue
        row = dict(raw)
        keys = post_identity_keys(row)
        matched_indexes = {key_to_index[key] for key in keys if key in key_to_index}
        if matched_indexes:
            index = min(matched_indexes)
            result[index] = _merge_post_record(result[index], row)
        else:
            index = len(result)
            result.append(row)
        for key in post_identity_keys(result[index]):
            key_to_index[key] = index
    return result


def _merge_post_record(old: dict[str, Any], new: dict[str, Any]) -> dict[str, Any]:
    merged = dict(old)
    for key, value in new.items():
        if key in NUMERIC_MAX_FIELDS:
            merged[key] = max(_to_int(old.get(key)), _to_int(value))
            continue
        if key == "content":
            old_text = str(old.get(key) or "")
            new_text = str(value or "")
            merged[key] = new_text if len(new_text) > len(old_text) else old_text
            continue
        if key in MULTI_VALUE_FIELDS:
            merged[key] = " | ".join(_dedup_multi(old.get(key), value))
            continue
        if value not in (None, "", [], {}):
            merged[key] = value
    return merge_media_fields(merged, new)


def _dedup_multi(*values: Any) -> list[str]:
    result: list[str] = []
    seen: set[str] = set()
    for value in values:
        parts = value if isinstance(value, list) else re.split(r"\s*\|\s*|\n+", str(value or ""))
        for part in parts:
            text = str(part or "").strip()
            if text and text not in seen:
                seen.add(text)
                result.append(text)
    return result


def _to_int(value: Any) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0
