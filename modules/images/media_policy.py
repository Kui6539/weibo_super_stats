"""Shared still-picture policy for discovery, hydration, cache and all reports."""
from __future__ import annotations

import hashlib
from pathlib import Path

from .url_extract import dedup_image_urls, extract_status_image_urls, image_signature

MEDIA_VERSION = 1


def split(value):
    return [str(v).strip() for v in (value if isinstance(value, list) else str(value or "").split("|")) if str(v).strip()]


def media_fields(status):
    urls = extract_status_image_urls(status)
    return dict(image_media_version=MEDIA_VERSION, attached_image_urls=urls,
                original_image_urls=" | ".join(urls), image_count=len(urls), standalone_image_count=len(urls))


def still_urls(post):
    if post.get("image_media_version") == MEDIA_VERSION:
        return dedup_image_urls(split(post.get("attached_image_urls")))
    if post.get("has_video"):
        # Old mixed-media caches cannot distinguish covers from real pictures.
        return []
    return dedup_image_urls(split(post.get("original_image_urls")))


def sanitize_still_media(post):
    """Whitelist files as well as URLs so an old manifest cannot revive a sprite."""
    if post.get("image_media_version") != MEDIA_VERSION and not post.get("has_video"):
        return post
    old_urls = split(post.get("original_image_urls"))
    allowed = still_urls(post)
    signatures = {image_signature(url) for url in allowed}
    records = post.get("image_download_results")
    paths = split(post.get("image_local_paths"))
    keep = set()
    recovered = []

    def remember(path, url):
        keep.add(path.replace("\\", "/"))
        recovered.append(dict(post_id=str(post.get("post_id") or ""), type="post_image",
                              url=url, local_path=path, ok=True))

    for row in records or []:
        if row.get("type") == "post_image" and row.get("ok") and image_signature(row.get("url", "")) in signatures:
            keep.add(str(row.get("local_path") or "").replace("\\", "/"))
    for path in paths:
        if any(Path(path).name == Path(saved).name for saved in keep):
            keep.add(path.replace("\\", "/"))
        # Historical downloader filenames contain the digest of the source URL.
        matched = next((url for url in old_urls if image_signature(url) in signatures
                        and hashlib.md5(url.encode()).hexdigest()[:10] in Path(path).name), None)
        if matched:
            remember(path, matched)
    if not records and len(paths) == len(old_urls):
        for url, path in zip(old_urls, paths):
            if image_signature(url) in signatures:
                remember(path, url)
    paths = [path for path in paths if path.replace("\\", "/") in keep]
    post.update(original_image_urls=" | ".join(allowed), image_count=len(allowed),
                image_local_paths=" | ".join(paths), downloaded_image_count=len(paths),
                image_local_paths_all=" | ".join(paths + split(post.get("comment_image_local_paths"))))
    if isinstance(records, list) or recovered:
        filtered = [r for r in records or [] if r.get("type") != "post_image" or image_signature(r.get("url", "")) in signatures]
        recorded_paths = {str(r.get("local_path") or "").replace("\\", "/") for r in filtered if r.get("ok")}
        for row in recovered:
            path = row["local_path"].replace("\\", "/")
            if path not in recorded_paths:
                filtered.append(row)
                recorded_paths.add(path)
        post["image_download_results"] = filtered
    post["media_status"] = "verified_stills" if post.get("image_media_version") == MEDIA_VERSION else "needs_refresh"
    return post


def merge_media_fields(target, incoming):
    if incoming.get("image_media_version") == MEDIA_VERSION:
        target.update(image_media_version=MEDIA_VERSION, attached_image_urls=list(incoming.get("attached_image_urls") or []),
                      standalone_image_count=len(incoming.get("attached_image_urls") or []))
    return sanitize_still_media(target)


def filter_image_manifest(posts, manifest):
    by_id = {str(p.get("post_id")): p for p in posts}
    result = dict(manifest or {})
    for field in ("success", "failed"):
        rows = []
        for row in result.get(field, []):
            post = by_id.get(str(row.get("post_id")))
            if post and row.get("type") == "post_image" and (post.get("image_media_version") == MEDIA_VERSION or post.get("has_video")):
                if image_signature(row.get("url", "")) not in {image_signature(u) for u in still_urls(post)}:
                    continue
            rows.append(row)
        result[field], result[field + "_count"] = rows, len(rows)
    return result
