from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import suppress
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import requests


WEIBO_EMOTICON_INDEX_URL = "https://h5.sinaimg.cn/m/emoticon/all.json"
WEIBO_EMOTICON_API_URL = "https://api.weibo.com/2/emotions.json?source=3818214747&type=face&language=cnname"
EMOTICON_TOKEN_RE = re.compile(r"\[([^\[\]\r\n]{1,24})\]")
PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_EMOTICON_CACHE_DIR = PROJECT_ROOT / "cache" / "weibo_emoticons"
WEIBO_EMOTICON_ASSET_DIR_ENV = "WEIBO_STATS_EMOTICON_DIR"
DEFAULT_WEIBO_EMOTICON_ASSET_DIR = PROJECT_ROOT / "assets" / "weibo_emoticons"
API_INDEX_TTL_SECONDS = 60 * 60


def default_weibo_emoticon_asset_dir() -> Path:
    raw = os.environ.get(WEIBO_EMOTICON_ASSET_DIR_ENV, "").strip()
    return Path(raw).expanduser().resolve() if raw else DEFAULT_WEIBO_EMOTICON_ASSET_DIR


def extract_weibo_emoticon_names(*texts: str) -> set[str]:
    names: set[str] = set()
    for text in texts:
        for match in EMOTICON_TOKEN_RE.finditer(str(text or "")):
            name = match.group(1).strip()
            if name:
                names.add(name)
    return names


def ensure_weibo_emoticon_assets(
    target_dir: Path | None = None,
    *,
    names: set[str] | None = None,
    download_all: bool = False,
    cache_dir: Path | None = None,
    index_url: str = WEIBO_EMOTICON_INDEX_URL,
    output_dir: Path | None = None,
    allow_download: bool = True,
) -> tuple[dict[str, str], list[str]]:
    """Use bundled images first and store downloads outside the published assets."""
    explicit = cache_dir or target_dir
    persistent_dir = explicit or DEFAULT_EMOTICON_CACHE_DIR
    preview_dir = output_dir or (target_dir or default_weibo_emoticon_asset_dir()).parent
    asset_dir = default_weibo_emoticon_asset_dir() if explicit is None else persistent_dir
    bundled = _read_index(asset_dir / "index.json")[0] if asset_dir != persistent_dir else {}
    requested_names = names or set()
    if allow_download and (not bundled or requested_names.difference(bundled)):
        persistent_dir.mkdir(parents=True, exist_ok=True)
        index, warnings = _load_or_fetch_index(persistent_dir / "index.json", index_url, requested_names - bundled.keys())
    else:
        index = _read_index(persistent_dir / "index.json")[0]
        warnings = []
    index.update(bundled)
    if not allow_download and (missing := requested_names.difference(index)):
        warnings.append(f"有 {len(missing)} 个微博表情未在本地索引中命中，已保留原始文本。")
    if not index:
        return {}, warnings

    requested = set(index) if download_all else {name for name in (names or set()) if name in index}
    if not requested:
        return {}, warnings

    assets: dict[str, str] = {}
    pending: list[tuple[str, str, Path]] = []
    for name in sorted(requested):
        item = index.get(name)
        if not isinstance(item, dict):
            continue
        source = _normalize_source(item.get("source"))
        if not source:
            continue
        filename = _asset_filename(name, item, source)
        path = persistent_dir / filename
        candidates = (preview_dir / "emoticons" / filename, asset_dir / filename, path)
        existing = next((p for p in candidates if p.is_file() and p.stat().st_size > 0), None)
        if existing is not None:
            assets[name] = _shared_asset_reference(existing, preview_dir)
        else:
            pending.append((name, source, path))

    if pending and not allow_download:
        warnings.append(f"有 {len(pending)} 个微博表情图片未缓存，已保留原始文本。")
        return assets, warnings
    if pending:
        with ThreadPoolExecutor(max_workers=min(8, len(pending)), thread_name_prefix="weibo-emoticon") as executor:
            futures = {
                executor.submit(_download_asset, name, source, path): (name, path)
                for name, source, path in pending
            }
            for future in as_completed(futures):
                name, path = futures[future]
                warning = future.result()
                if warning:
                    warnings.append(warning)
                if path.exists() and path.stat().st_size > 0:
                    assets[name] = _shared_asset_reference(path, preview_dir)
    return assets, warnings


def _load_or_fetch_index(
    index_path: Path, index_url: str, names: set[str]
) -> tuple[dict[str, dict[str, Any]], list[str]]:
    index, index_mtime, checked_at = _read_index(index_path)
    if index:
        if not names.difference(index) or 0 <= time.time() - checked_at < API_INDEX_TTL_SECONDS:
            return index, []
        api_index, api_warnings = _fetch_api_index()
        if not api_warnings:
            if api_index:
                index.update(api_index)
                _persist_index(index_path, index, api_warnings, api_checked=True)
            else:
                _record_api_check(index_path, index_mtime)
        return index, api_warnings

    # The two complete indexes are independent. Merge in API priority
    # regardless of which endpoint answers first.
    with ThreadPoolExecutor(max_workers=2, thread_name_prefix="weibo-emoticon-index") as executor:
        api_future = executor.submit(_fetch_api_index)
        index, warnings = _fetch_h5_index(index_url)
        api_index, api_warnings = api_future.result()
    warnings.extend(api_warnings)
    if api_warnings and names.difference(index):
        api_index, api_warnings = _fetch_api_index()
        warnings.extend(api_warnings)
    index.update(api_index)
    if index:
        _persist_index(index_path, index, warnings, api_checked=not api_warnings)
    return index, warnings


def _read_index(index_path: Path) -> tuple[dict[str, dict[str, Any]], int, float]:
    try:
        with index_path.open(encoding="utf-8") as index_file:
            cached = json.load(index_file)
            index_mtime = os.fstat(index_file.fileno()).st_mtime_ns
    except (OSError, ValueError):
        return {}, 0, 0
    if not isinstance(cached, dict):
        return {}, 0, 0
    index = {name: item for name, item in cached.items() if isinstance(item, dict)}
    try:
        check = json.loads(index_path.with_name("api_check.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return index, index_mtime, 0
    # Keep the shared index compatible with older versions. A check only
    # applies to the exact index snapshot that includes its API response.
    if not isinstance(check, dict) or check.get("index_mtime_ns") != index_mtime:
        return index, index_mtime, 0
    checked_at = check.get("checked_at")
    return index, index_mtime, float(checked_at) if isinstance(checked_at, (int, float)) else 0


def _fetch_h5_index(index_url: str) -> tuple[dict[str, dict[str, Any]], list[str]]:
    try:
        resp = requests.get(index_url, headers={"User-Agent": "Mozilla/5.0"}, timeout=15)
        resp.raise_for_status()
        payload = resp.json()
        if not isinstance(payload, dict):
            raise ValueError("index payload is not a JSON object")
        return {str(k): v for k, v in payload.items() if isinstance(v, dict)}, []
    except Exception as err:
        return {}, [f"微博 H5 表情索引获取失败：{type(err).__name__}: {err}"]


def _fetch_api_index(api_url: str = WEIBO_EMOTICON_API_URL) -> tuple[dict[str, dict[str, Any]], list[str]]:
    try:
        resp = requests.get(api_url, headers={"User-Agent": "Mozilla/5.0"}, timeout=15)
        resp.raise_for_status()
        payload = resp.json()
        if not isinstance(payload, list):
            raise ValueError("api payload is not a JSON array")
        return _api_payload_to_index(payload), []
    except Exception as err:
        return {}, [f"微博 API 表情索引获取失败：{type(err).__name__}: {err}"]


def _api_payload_to_index(payload: list[Any]) -> dict[str, dict[str, Any]]:
    index: dict[str, dict[str, Any]] = {}
    for item in payload:
        if not isinstance(item, dict):
            continue
        phrase = str(item.get("phrase") or item.get("value") or "").strip()
        match = EMOTICON_TOKEN_RE.fullmatch(phrase)
        if not match:
            continue
        name = match.group(1).strip()
        source = str(item.get("icon") or item.get("url") or "").strip()
        if not name or not source:
            continue
        index[name] = {
            "class": _class_name_from_api_item(name, source),
            "source": source,
            "group": str(item.get("category") or item.get("type") or "api"),
        }
    return index


def _persist_index(
    index_path: Path, index: dict[str, dict[str, Any]], warnings: list[str], *, api_checked: bool
) -> None:
    try:
        index_mtime = _write_json_atomic(index_path, index)
    except OSError as err:
        warnings.append(f"微博表情索引缓存写入失败：{type(err).__name__}: {err}")
        return
    if api_checked:
        _record_api_check(index_path, index_mtime)


def _record_api_check(index_path: Path, index_mtime: int) -> None:
    # The freshness information is optional. If it cannot be saved, later
    # reports can still read the index and refresh it as before.
    with suppress(OSError):
        _write_json_atomic(
            index_path.with_name("api_check.json"),
            {"index_mtime_ns": index_mtime, "checked_at": time.time()},
        )


def _write_json_atomic(path: Path, payload: dict[str, Any]) -> int:
    temp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as temp:
            temp_path = Path(temp.name)
            temp.write(json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
        mtime = temp_path.stat().st_mtime_ns
        temp_path.replace(path)
        return mtime
    finally:
        if temp_path is not None:
            temp_path.unlink(missing_ok=True)


def _normalize_source(value: Any) -> str:
    raw = str(value or "").strip()
    if raw.startswith("//"):
        return f"https:{raw}"
    if raw.startswith("http://") or raw.startswith("https://"):
        return raw
    return ""


def _asset_filename(name: str, item: dict[str, Any], source: str) -> str:
    parsed = urlparse(source)
    suffix = Path(parsed.path).suffix.lower()
    if suffix not in {".png", ".gif", ".jpg", ".jpeg", ".webp"}:
        suffix = ".png"
    slug = re.sub(r"[^A-Za-z0-9_-]+", "_", str(item.get("class") or "")).strip("_")
    if not slug:
        slug = f"emoticon_{hashlib.md5(name.encode('utf-8')).hexdigest()[:10]}"
    return f"{slug}{suffix}"


def _class_name_from_api_item(name: str, source: str) -> str:
    stem = Path(urlparse(source).path).stem
    slug = re.sub(r"[^A-Za-z0-9_-]+", "_", stem).strip("_")
    return slug or f"emoticon_{hashlib.md5(name.encode('utf-8')).hexdigest()[:10]}"


def _download_asset(name: str, source: str, path: Path) -> str:
    last_err: Exception | None = None
    for _attempt in range(2):
        try:
            resp = requests.get(source, headers={"User-Agent": "Mozilla/5.0"}, timeout=10)
            resp.raise_for_status()
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(resp.content)
            return ""
        except Exception as err:
            last_err = err
    return f"微博表情下载失败：[{name}] {type(last_err).__name__}: {last_err}"


def _shared_asset_reference(source: Path, preview_dir: Path) -> str:
    try:
        return Path(os.path.relpath(source.resolve(), preview_dir.resolve())).as_posix()
    except Exception:
        return source.resolve().as_uri()
