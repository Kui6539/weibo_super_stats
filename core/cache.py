from __future__ import annotations

import hashlib
import json
import os
import re
import time
import threading
from collections import defaultdict
from typing import Callable
from tempfile import NamedTemporaryFile
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from core.errors import CacheError

ROOT_DIR = Path(__file__).resolve().parents[1]
CACHE_ROOT_ENV = "WEIBO_STATS_CACHE_ROOT"
LEGACY_CACHE_DIR_NAME = "cache"
RUN_ID = re.compile(r"\d{8}_\d{6}")
OWNER_FILE = ".run-owner"

SENSITIVE_KEYS = {
    "cookie",
    "cookies",
    "authorization",
    "token",
    "access_token",
    "refresh_token",
    "session",
    "password",
    "passwd",
    "secret",
}

STAGE_FILES = {
    "run_config": "run_config.json",
    "posts_raw": "posts_raw.json",
    "posts_hydrated": "posts_hydrated.json",
    "posts_scored": "posts_scored.json",
    "candidates": "candidates.json",
    "selection_audit": "selection_audit.json",
    "comment_candidates": "comment_candidates.json",
    "comment_selection": "comment_selection.json",
    "selected_posts": "selected_posts.json",
    "community_stats": "community_stats.json",
    "images_manifest": "images_manifest.json",
}

REEXPORT_REQUIRED = ("run_config", "selected_posts")


def sanitize_for_cache(data: Any) -> Any:
    if isinstance(data, dict):
        clean: dict[str, Any] = {}
        for key, value in data.items():
            if _is_sensitive_key(key):
                continue
            clean[key] = sanitize_for_cache(value)
        return clean
    if isinstance(data, list):
        return [sanitize_for_cache(item) for item in data]
    if isinstance(data, tuple):
        return [sanitize_for_cache(item) for item in data]
    return data


def _is_sensitive_key(key: Any) -> bool:
    lowered = str(key or "").strip().lower()
    return lowered in SENSITIVE_KEYS or any(part in lowered for part in ("cookie", "authorization", "password"))


class CacheStore:
    def __init__(
        self, run_dir: Path, cache_root: Path | None = None, *, shared_comments_dir: Path | None = None,
    ):
        self.run_dir = run_dir.resolve()
        self.legacy_cache_dir = self.run_dir / LEGACY_CACHE_DIR_NAME
        self.cache_root = cache_root.resolve() if cache_root is not None else default_cache_root()
        self.project_cache_dir = self.cache_root / self.run_dir.name
        self.cache_dir = self._resolve_cache_dir(project=cache_root is not None or bool(RUN_ID.fullmatch(self.run_dir.name)))
        self.comments_dir = self.cache_dir / "comments"
        self.cache_location = "run_dir_legacy" if self.cache_dir == self.legacy_cache_dir else "project_root"
        self.shared_comments_dir = shared_comments_dir.resolve() if shared_comments_dir is not None else None
        self._legacy_index: dict[str, list[Path]] | None = None
        self._legacy_lock = threading.Lock()
        self._init_lock = threading.Lock()
        self._initialized = False

    def _owner_id(self) -> str:
        # Keep a project-local identity stable when the entire project is moved.
        try:
            key = self.run_dir.relative_to(ROOT_DIR)
        except ValueError:
            key = self.run_dir
        return hashlib.sha256(os.fsencode(os.path.normcase(str(key)))).hexdigest()

    def _project_owner(self) -> str | None:
        marker = self.project_cache_dir / OWNER_FILE
        try:
            if marker.is_symlink():
                return ""
            return marker.read_text(encoding="ascii").strip()
        except FileNotFoundError:
            return None  # An existing unmarked v0.11 cache is readable but never auto-deleted.
        except (OSError, UnicodeError):
            return ""

    def _resolve_cache_dir(self, *, project: bool) -> Path:
        # Extracted packages carry their own cache. A package's manifest must
        # never redirect a reader or writer into a different task's directory.
        legacy = self.legacy_cache_dir
        folder = self.project_cache_dir
        if not project or legacy.exists():
            if legacy.resolve() != legacy:
                raise CacheError("任务缓存目录指向外部位置。")
            # A stray empty cache/ (e.g. a previous export's scratch area)
            # must not hide this task's own project checkpoint.
            if (not project or not (folder / "run_config.json").is_file()
                    or (legacy / "run_config.json").is_file()
                    or self._project_owner() != self._owner_id()):
                return legacy
        if folder == self.run_dir or folder in self.run_dir.parents or folder.resolve() != folder:
            return legacy
        if folder.exists() and self._project_owner() not in (None, self._owner_id()):
            return self.legacy_cache_dir
        return folder

    def owns_project_cache(self) -> bool:
        """Only a matching, directly owned folder is eligible for cleanup."""
        folder = self.project_cache_dir
        return (
            self.cache_location == "project_root" and self.cache_dir == folder
            and folder.resolve() == folder and folder.parent == self.cache_root
            and folder != self.run_dir and folder not in self.run_dir.parents
            and self._project_owner() == self._owner_id()
        )

    def init(self) -> None:
        if self._initialized:
            return
        with self._init_lock:
            if self._initialized:
                return
            if self.cache_location == "project_root":
                try:
                    self.cache_dir.mkdir(parents=True, exist_ok=False)
                except FileExistsError:
                    if (self.cache_dir.resolve() != self.cache_dir
                            or self._project_owner() not in (None, self._owner_id())):
                        raise CacheError("同名项目缓存已属于其他任务。")
                else:
                    with (self.cache_dir / OWNER_FILE).open("x", encoding="ascii") as marker:
                        marker.write(self._owner_id())
            self.comments_dir.mkdir(parents=True, exist_ok=True)
            self._initialized = True

    def write_json(self, name: str, data: Any) -> Path:
        self.init()
        target = self.cache_dir / _safe_cache_filename(name)
        return _atomic_write_json(target, sanitize_for_cache(data))

    def read_json(self, name: str, default: Any = None) -> Any:
        target = self.cache_dir / _safe_cache_filename(name)
        if not target.exists():
            return default
        return _read_json_file(target)

    def write_stage(self, stage: str, data: Any) -> Path:
        filename = STAGE_FILES.get(stage, f"{stage}.json")
        return self.write_json(filename, data)

    def read_stage(self, stage: str) -> Any:
        filename = STAGE_FILES.get(stage, f"{stage}.json")
        return self.read_json(filename)

    def write_comment_cache(self, post_id: str, data: Any) -> Path:
        self.init()
        filename = _comment_filename(post_id)
        clean = sanitize_for_cache(data)
        target = _atomic_write_json(self.comments_dir / filename, clean)
        if self.shared_comments_dir is not None:
            _atomic_write_json(self.shared_comments_dir / filename, clean)
        return target

    def read_comment_cache(self, post_id: str, *, accept: Callable[[dict], bool] | None = None) -> Any | None:
        filename = _comment_filename(post_id)
        local_path = self.comments_dir / filename
        if local_path.exists():
            data = _read_json_file(local_path)
            if not isinstance(data, dict):
                raise CacheError("评论缓存格式无效", "请删除损坏的评论缓存后重试。")
            return data if accept is None or accept(data) else None

        if self.shared_comments_dir is None:
            return None

        shared_path = self.shared_comments_dir / filename
        for path in self._external_comment_cache_paths(shared_path):
            if not path.exists():
                continue
            try:
                data = _read_json_file(path)
            except CacheError:
                continue
            if not isinstance(data, dict):
                continue
            # Reject stale/partial data before creating a file in this run.
            if accept is not None and not accept(data):
                return None
            clean = sanitize_for_cache(data)
            self.init()
            _atomic_write_json(local_path, clean)
            if path != shared_path:
                _atomic_write_json(shared_path, clean)
            return clean
        return None

    def _external_comment_cache_paths(self, shared_path: Path) -> Iterator[Path]:
        yield shared_path
        yield from self._legacy_comment_cache_paths(shared_path.name)

    def _legacy_comment_cache_paths(self, filename: str) -> list[Path]:
        # Per task, only on shared misses. Preserve newest-first lookup and
        # resolve ties in directory enumeration order, as the old glob did.
        with self._legacy_lock:
            if self._legacy_index is None:
                index = defaultdict(list)
                for sibling in self.run_dir.parent.glob("*"):
                    if not sibling.is_dir() or sibling == self.run_dir or sibling.resolve() != sibling:
                        continue
                    if not RUN_ID.fullmatch(sibling.name) and not (sibling / LEGACY_CACHE_DIR_NAME).is_dir():
                        continue
                    try:
                        folder = CacheStore(sibling, cache_root=self.cache_root).comments_dir
                    except CacheError:
                        continue
                    if not folder.is_dir() or folder.resolve() != folder or folder == self.comments_dir:
                        continue
                    for file in folder.glob("post_*.json"):
                        index[file.name].append(file)
                self._legacy_index = dict(index)
        candidates = []
        for path in self._legacy_index.get(filename, ()):
            try:
                candidates.append((path.stat().st_mtime_ns, path))
            except OSError:
                continue
        candidates.sort(key=lambda pair: pair[0], reverse=True)
        return [p for _, p in candidates]

    def availability(self) -> dict[str, Any]:
        """Summary only. Do not walk comments or read the manifest twice."""
        has_cache = self.cache_dir.is_dir()
        ok, missing = self.has_required_for_reexport() if has_cache else (False, ["cache/"])
        return {"has_cache": has_cache, "can_reexport": ok, "missing": missing}

    def has_required_for_reexport(self) -> tuple[bool, list[str]]:
        missing = [STAGE_FILES[name] for name in REEXPORT_REQUIRED if not (self.cache_dir / STAGE_FILES[name]).exists()]
        if not (self.cache_dir / STAGE_FILES["posts_scored"]).exists() and not (self.cache_dir / STAGE_FILES["posts_hydrated"]).exists():
            missing.append("posts_scored.json 或 posts_hydrated.json")
        return not missing, missing

    def get_cache_status(self) -> dict[str, Any]:
        has_cache = self.cache_dir.exists() and self.cache_dir.is_dir()
        files = {
            key: (self.cache_dir / filename).exists()
            for key, filename in STAGE_FILES.items()
        }
        comments_count = 0
        if self.comments_dir.exists():
            # Avoid materializing every cache path just to count files.  Large
            # comment caches are common, and this keeps the status endpoint's
            # memory use bounded while preserving the same result.
            comments_count = sum(1 for _ in self.comments_dir.glob("*.json"))
        can_reexport, missing = self.has_required_for_reexport() if has_cache else (False, ["cache/"])
        manifest = None
        manifest_path = self.run_dir / "manifest.json"
        if manifest_path.exists():
            try:
                manifest = sanitize_for_cache(_read_json_file(manifest_path))
            except CacheError:
                manifest = None
        return {
            "run_dir": str(self.run_dir),
            "cache_dir": str(self.cache_dir),
            "cache_root": str(self.cache_root),
            "cache_location": self.cache_location,
            "legacy_cache_dir": str(self.legacy_cache_dir),
            "has_cache": has_cache,
            "can_reexport": can_reexport,
            "missing": missing,
            "files": files,
            "comments_count": comments_count,
            "manifest": manifest,
        }

    def manifest_paths(self, *, portable: bool = False) -> dict[str, str]:
        base = LEGACY_CACHE_DIR_NAME if portable else self._display_path(self.cache_dir)
        return {
            "cache_dir": base,
            "location": "run_dir_legacy" if portable else self.cache_location,
            **{stage: f"{base}/{filename}" for stage, filename in STAGE_FILES.items()},
            "comments_dir": f"{base}/comments",
            "activity_comment_posts": f"{base}/activity_comment_posts.json",
            "activity_audit": f"{base}/activity_audit.json",
            "activity_review_candidates": f"{base}/activity_review_candidates.json",
        }

    def _display_path(self, path: Path) -> str:
        resolved = path.resolve()
        for base in (self.run_dir.resolve(), ROOT_DIR.resolve()):
            try:
                return str(resolved.relative_to(base)).replace("\\", "/")
            except ValueError:
                continue
        return str(resolved).replace("\\", "/")


def default_cache_root() -> Path:
    raw = str(os.environ.get(CACHE_ROOT_ENV) or "").strip()
    if raw:
        path = Path(raw).expanduser()
        return (ROOT_DIR / path).resolve() if not path.is_absolute() else path.resolve()
    return ROOT_DIR / "cache"


def read_manifest(run_dir: Path, default: Any = None) -> Any:
    path = run_dir / "manifest.json"
    if not path.exists():
        return default
    return sanitize_for_cache(_read_json_file(path))


def write_manifest_json(run_dir: Path, manifest: dict[str, Any]) -> Path:
    return _atomic_write_json(run_dir / "manifest.json", sanitize_for_cache(manifest))


def _atomic_write_json(path: Path, data: Any) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = None
    try:
        with NamedTemporaryFile(
            mode="w", dir=path.parent, prefix=f".{path.name}.", suffix=".tmp", encoding="utf-8", delete=False
        ) as stream:
            tmp = Path(stream.name)
            stream.write(json.dumps(data, ensure_ascii=False, indent=2, default=str) + "\n")
        for attempt in range(4):
            try:
                tmp.replace(path)
                tmp = None
                break
            except PermissionError:
                if attempt == 3:
                    raise
                time.sleep(0.05 * 2**attempt)
    finally:
        if tmp is not None:
            tmp.unlink(missing_ok=True)
    return path


def _read_json_file(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as err:
        raise CacheError(f"缓存文件不存在：{path.name}", "请重新执行一次完整任务。") from err
    except json.JSONDecodeError as err:
        raise CacheError(f"缓存文件 JSON 格式损坏：{path.name}", "请删除损坏缓存并重新执行任务。") from err
    except OSError as err:
        raise CacheError(f"缓存文件读取失败：{path.name}", "请检查文件权限后重试。") from err


def _safe_cache_filename(name: str) -> str:
    text = str(name or "").strip().replace("\\", "/").split("/")[-1]
    text = re.sub(r"[^0-9A-Za-z_.\-\u4e00-\u9fff]", "_", text)
    if not text:
        text = "cache.json"
    if not text.endswith(".json"):
        text += ".json"
    return text


def _comment_filename(post_id: str) -> str:
    text = re.sub(r"[^0-9A-Za-z_.-]", "_", str(post_id or "").strip())
    return f"post_{text or 'unknown'}.json"

