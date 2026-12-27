"""Download and attach original and comment images, retaining URL order."""

from __future__ import annotations

import hashlib
import re
import shutil
import threading
from collections import Counter
from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import requests

from modules.images.media_policy import sanitize_still_media
from modules.images.url_extract import (
    dedup_image_urls as _dedup_image_urls,
    guess_image_ext as _guess_image_ext,
    split_multi_urls as _split_multi_urls,
)
from modules.text_cleaning import normalize_weibo_text as _clean_text


def _safe_filename_part(text: str, max_len: int = 24) -> str:
    raw = _clean_text(text) or "item"
    raw = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", raw)
    raw = re.sub(r"\s+", "_", raw).strip("._ ")
    return (raw or "item")[:max_len]


def download_post_images(
    posts: Iterable[dict],
    image_dir: Path,
    cookie: str,
    user_agent: str | None = None,
    progress_callback: Callable[[str], None] | None = None,
    max_workers: int | None = None,
    cancel_checker: Callable[[], None] | None = None,
    stage_progress: Callable | None = None,
    reuse: dict | None = None,
    allow_download: bool = True,
) -> None:
    from core.errors import JobCancelled
    from modules.images.reliable_download import fetch_image

    image_dir.mkdir(parents=True, exist_ok=True)
    ua = user_agent or (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36"
    )
    headers = {
        "User-Agent": ua,
        "Cookie": cookie.strip(),
        "Referer": "https://weibo.com/",
    }

    rows = list(posts)
    if not rows:
        return

    # Each worker owns a connection pool. A new post starts with the configured
    # Cookie header only, never cookies learned while downloading another post.
    local = threading.local()
    sessions: list[requests.Session] = []
    sessions_lock = threading.Lock()

    def _download(url: str, dest: Path, post_index: int) -> dict:
        if cancel_checker:
            cancel_checker()
        if reuse:
            old = reuse.get((str(rows[post_index].get("post_id") or ""), url))
            if old is not None:
                from modules.images.reliable_download import valid_image

                try:
                    if valid_image(old):
                        dest.parent.mkdir(parents=True, exist_ok=True)
                        shutil.copyfile(old, dest)
                        return dict(
                            url=url,
                            local_path=str(dest.resolve()),
                            ok=True,
                            cached=True,
                            attempts=[],
                            error="",
                        )
                except OSError:
                    pass
        if reuse is not None:
            from urllib.parse import urlsplit

            parsed = urlsplit(url)
            host = parsed.hostname or ""
            if (
                not allow_download
                or parsed.scheme not in ("https", "http")
                or not host.endswith(".sinaimg.cn")
            ):
                return dict(url=url, local_path="", ok=False, attempts=[], error="本次未补抓或图片来源未确认")
        if not hasattr(local, "session"):
            local.session = requests.Session()
            local.session.headers.update(headers)
            local.post_index = post_index
            with sessions_lock:
                sessions.append(local.session)
        elif local.post_index != post_index:
            local.session.cookies.clear()
            local.post_index = post_index
        return fetch_image(local.session, url, dest, cancel_checker=cancel_checker)

    # Keep one ordered result slot per original image, even if the request
    # fails or later images finish first. Comment ownership is per occurrence.
    groups = []
    pending = {}
    remaining = Counter()
    completed = 0

    def _finish_post(post_index: int) -> None:
        nonlocal completed
        post = rows[post_index]
        post_paths = []
        comment_paths = []
        for owner, records in groups[post_index]:
            paths = [record["local_path"] for record in records if record["ok"]]
            owner["image_local_paths"] = " | ".join(paths)
            if owner is post:
                post_paths = paths
            else:
                comment_paths.extend(paths)
        post["downloaded_image_count"] = len(post_paths)
        post["downloaded_comment_image_count"] = len(comment_paths)
        post["comment_image_local_paths"] = " | ".join(comment_paths)
        post["image_local_paths_all"] = " | ".join(post_paths + comment_paths)
        completed += 1
        if stage_progress:
            stage_progress("images", completed, len(rows), f"下载图片进度 {completed}/{len(rows)}")
        if progress_callback:
            progress_callback(f"下载图片进度 {completed}/{len(rows)}: {post.get('post_id') or '-'}")

    try:
        worker_count = max(1, int(max_workers or 6))
        with ThreadPoolExecutor(max_workers=worker_count, thread_name_prefix="image-download") as executor:
            for post_index, post in enumerate(rows):
                if cancel_checker:
                    cancel_checker()
                sanitize_still_media(post)
                rank = post_index + 1
                post_id = str(post.get("post_id") or "")
                stem = post_id or f"post_{rank}"
                user_name = _safe_filename_part(str(post.get("user_name") or "未知作者"))
                post_dir = image_dir / (f"{rank:02d}_{user_name}" + (f"_{post_id}" if post_id else ""))
                comments_key = (
                    "all_comments_data" if post.get("download_all_comment_images") else "top_comments_data"
                )
                comments = list(post.get(comments_key) or [])
                post[comments_key] = comments
                post["image_download_results"] = []
                groups.append([])
                for comment_index, owner in enumerate([post, *comments]):
                    key = "image_urls" if comment_index else "original_image_urls"
                    raw = owner.get(key) or []
                    urls = _dedup_image_urls(
                        _split_multi_urls(raw, sep="|") if isinstance(raw, str) else list(raw)
                    )
                    owner[key] = " | ".join(urls)
                    if not comment_index:
                        post["image_count"] = len(urls)
                    prefix = f"comment{comment_index}" if comment_index else "post"
                    image_type = "comment_image" if comment_index else "post_image"
                    records = []
                    groups[post_index].append((owner, records))
                    for number, url in enumerate(urls, start=1):
                        digest = hashlib.md5(url.encode("utf-8")).hexdigest()[:10]
                        path = post_dir / f"{stem}_{prefix}_{number}_{digest}{_guess_image_ext(url)}"
                        record = dict(post_id=stem, type=image_type, url=url)
                        records.append(record)
                        post["image_download_results"].append(record)
                        future = executor.submit(_download, url, path, post_index)
                        pending[future] = (post_index, number, record)
                        remaining[post_index] += 1
                if not remaining[post_index]:
                    try:
                        post_dir.mkdir(parents=True, exist_ok=True)
                    except OSError as err:
                        if progress_callback:
                            progress_callback(f"图片目录不可用：帖子 {stem}，{type(err).__name__}")
                    _finish_post(post_index)

            for future in as_completed(pending):
                if cancel_checker:
                    cancel_checker()
                post_index, number, record = pending[future]
                try:
                    record.update(future.result())
                except JobCancelled:
                    raise
                except Exception as err:
                    record.update(ok=False, local_path="", attempts=[], error=type(err).__name__)
                if not record["ok"] and progress_callback:
                    progress_callback(
                        f"图片下载失败：帖子 {record['post_id']}，{record['type']} 第 {number} 张，"
                        f"{record['error']}（已尝试 {len(record['attempts'])} 次）"
                    )
                remaining[post_index] -= 1
                if not remaining[post_index]:
                    _finish_post(post_index)
    finally:
        for session in sessions:
            session.close()
