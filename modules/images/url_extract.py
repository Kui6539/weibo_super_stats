from __future__ import annotations

import re
from typing import Any

from modules.weibo_url import normalize_image_url, to_absolute_url


def to_original_pic_url(url: str) -> str:
    return normalize_image_url(url)


def split_url_candidates(text: str) -> list[str]:
    return split_multi_urls(text, sep=",")


def split_multi_urls(text: str, sep: str) -> list[str]:
    raw = str(text or "").strip()
    if not raw:
        return []
    parts = [part.strip() for part in raw.split(sep) if part.strip()]
    return [to_absolute_url(part) for part in parts]


def guess_image_ext(url: str) -> str:
    match = re.search(r"(\.(?:jpg|jpeg|png|gif|webp))(?:[?#].*)?$", str(url or ""), flags=re.I)
    if match:
        return match.group(1).lower()
    return ".jpg"


def extract_sinaimg_host(url: str) -> str:
    match = re.search(r"https?://([^/]*sinaimg\.cn)/", str(url or ""), flags=re.I)
    return match.group(1) if match else ""


def dedup_keep_order(values: list[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for value in values:
        if value in seen:
            continue
        seen.add(value)
        out.append(value)
    return out


def collect_top_comment_image_urls(top_comments: list[dict[str, Any]]) -> list[str]:
    urls: list[str] = []
    for comment in top_comments[:3]:
        if not isinstance(comment, dict):
            continue
        urls.extend(collect_comment_image_urls(comment))
    return dedup_image_urls(urls)


def extract_status_image_urls(status: dict[str, Any]) -> list[str]:
    """Only attached pictures, never a recursive walk of video/link metadata."""
    urls: list[str] = []
    if not isinstance(status, dict):
        return urls
    infos = status.get("pic_infos") or {}
    picture_nodes = []
    mix = status.get("mix_media_info") or {}
    if isinstance(mix, dict):
        picture_nodes.extend(item.get("data") or {} for item in mix.get("items", [])
                             if isinstance(item, dict) and str(item.get("type")).lower() in {"pic", "image", "1"})
    if isinstance(infos, dict):
        order = status.get("pic_ids") or list(infos)
        picture_nodes.extend(infos[pid] for pid in order if pid in infos)
    if isinstance(status.get("pics"), list):
        picture_nodes.extend(status["pics"])
    if status.get("pic"):
        picture_nodes.append(status["pic"])
    for node in picture_nodes:
        url = best_picture_url(node)
        if url:
            urls.append(url)
    return dedup_image_urls(urls)


def best_picture_url(node: Any) -> str:
    if isinstance(node, str):
        return to_original_pic_url(node) if looks_like_image_url(node) else ""
    if not isinstance(node, dict):
        return ""
    # Prefer the supplied original-size variant, not the first thumbnail found.
    for key in ("largest", "original", "large", "mw2000", "bmiddle", "thumbnail"):
        child = node.get(key)
        if isinstance(child, dict) and looks_like_image_url(str(child.get("url") or "")):
            return to_original_pic_url(child["url"])
    for key in ("original_pic", "url", "pic_url", "ori_url", "bmiddle_pic", "thumbnail_pic"):
        value = node.get(key)
        if isinstance(value, str) and looks_like_image_url(value):
            return to_original_pic_url(value)
    return ""


def collect_comment_image_urls(comment: dict[str, Any]) -> list[str]:
    if not isinstance(comment, dict):
        return []
    urls: list[str] = []
    direct = comment.get("image_urls")
    if isinstance(direct, str):
        urls.extend(split_multi_urls(direct, sep="|"))
    elif isinstance(direct, list):
        urls.extend([str(item) for item in direct if str(item).strip()])
    urls.extend(extract_status_image_urls(comment))
    return dedup_image_urls(urls)


def dedup_image_urls(urls: list[str]) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for raw in urls:
        url = to_original_pic_url(str(raw))
        if not looks_like_image_url(url):
            continue
        sig = image_signature(url)
        if sig in seen:
            continue
        seen.add(sig)
        out.append(url)
    return out


def image_signature(url: str) -> str:
    clean = to_absolute_url(url).split("?", 1)[0].split("#", 1)[0]
    match = re.search(r"/([A-Za-z0-9]+)\.(?:jpg|jpeg|png|gif|webp)$", clean, flags=re.I)
    if match:
        return match.group(1).lower()
    return clean.lower()


def extract_urls_from_data_node(node: Any) -> list[str]:
    urls: list[str] = []
    if isinstance(node, str):
        maybe = to_absolute_url(node)
        if looks_like_image_url(maybe):
            urls.append(maybe)
        return urls
    if isinstance(node, list):
        for item in node:
            urls.extend(extract_urls_from_data_node(item))
        return urls
    if isinstance(node, dict):
        for key in ("url", "ori_url", "pic", "pic_url", "thumbnail_pic", "bmiddle_pic", "original_pic"):
            value = node.get(key)
            if isinstance(value, str):
                maybe = to_absolute_url(value)
                if looks_like_image_url(maybe):
                    urls.append(maybe)
            elif isinstance(value, dict):
                nested = value.get("url")
                if isinstance(nested, str):
                    maybe = to_absolute_url(nested)
                    if looks_like_image_url(maybe):
                        urls.append(maybe)
        for key in ("large", "largest", "orj360", "mw2000", "mw690"):
            value = node.get(key)
            if isinstance(value, dict):
                maybe = to_absolute_url(str(value.get("url") or ""))
                if looks_like_image_url(maybe):
                    urls.append(maybe)
        for value in node.values():
            if isinstance(value, (dict, list)):
                urls.extend(extract_urls_from_data_node(value))
    return urls


def looks_like_image_url(url: str) -> bool:
    candidate = to_absolute_url(url)
    if not candidate:
        return False
    if re.search(r"\.(?:jpg|jpeg|png|gif|webp)(?:[?#].*)?$", candidate, flags=re.I):
        return True
    return "sinaimg.cn" in candidate.lower()
