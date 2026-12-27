from __future__ import annotations

from pathlib import Path
from typing import Any

from core.cache import CacheStore


def build_images_manifest(results: list[dict[str, Any]]) -> dict[str, Any]:
    success = [row for row in results if row.get("ok")]
    failed = [row for row in results if not row.get("ok")]
    return {"schema_version": 1, "success": success, "failed": failed}


def write_images_manifest(run_dir: Path, manifest: dict[str, Any]) -> Path:
    return CacheStore(run_dir).write_stage("images_manifest", manifest)


def read_images_manifest(run_dir: Path) -> dict[str, Any] | None:
    return CacheStore(run_dir).read_stage("images_manifest")
