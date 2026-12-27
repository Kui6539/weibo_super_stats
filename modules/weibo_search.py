from __future__ import annotations

import re
from datetime import datetime
from typing import Any
from urllib.parse import parse_qs, urlparse

from bs4 import BeautifulSoup, Tag

from modules.activity_rules import ACTIVITY_TAGS, activity_zone, find_activity_tags
from modules.text_cleaning import clean_topic_tags, normalize_weibo_text, strip_html_text
from modules.weibo_html_parser import extract_original_image_urls
from modules.images.url_extract import dedup_keep_order, to_original_pic_url
from modules.weibo_url import to_absolute_url


WEIBO_SEARCH_URL = "https://s.weibo.com/weibo"
SEARCH_RESULT_PAGE_LIMIT = 50


def activity_search_params(tag: str, start: datetime, end: datetime, page: int) -> dict[str, str]:
    return {
        "q": f"#{str(tag).strip().strip('#')}#",
        "scope": "ori",
        "suball": "1",
        "timescope": f"custom:{start.strftime('%Y-%m-%d')}-{start.hour}:{end.strftime('%Y-%m-%d')}-{end.hour}",
        "page": str(max(1, int(page))),
    }


def search_page_has_no_results(page_html: str) -> bool:
    html = str(page_html or "")
    return "card-no-result" in html or "抱歉，未找到相关结果" in html


def parse_search_posts(page_html: str, expected_tag: str = "", *, require_tag: bool = True) -> list[dict[str, Any]]:
    if search_page_has_no_results(page_html):
        return []
    try:
        soup = BeautifulSoup(page_html, "lxml")
    except Exception:
        soup = BeautifulSoup(page_html, "html.parser")

    posts: list[dict[str, Any]] = []
    for item in soup.select("#pl_feedlist_index div[action-type='feed_list_item']"):
        if not isinstance(item, Tag) or _inside_nested_feed(item):
            continue
        post = _parse_search_card(item, expected_tag, require_tag=require_tag)
        if post:
            posts.append(post)
    return posts


def _parse_search_card(item: Tag, expected_tag: str, *, require_tag: bool = True) -> dict[str, Any] | None:
    post_id = str(item.get("mid") or item.get("data-mid") or "").strip()
    name_node = item.select_one("a.name[nick-name], a.name")
    from_node = item.select_one("div.from a[href]")
    content_node = item.select_one("p[node-type='feed_list_content_full']") or item.select_one("p[node-type='feed_list_content']")
    if not post_id or not name_node or not from_node or not content_node:
        return None

    raw_content = strip_html_text(str(content_node), preserve_newlines=True)
    tags = find_activity_tags(raw_content)
    expected = str(expected_tag or "").strip().strip("#")
    if require_tag and expected in ACTIVITY_TAGS and expected not in tags:
        return None

    author_id = _author_id(str(name_node.get("href") or ""))
    post_url = to_absolute_url(str(from_node.get("href") or ""))
    mblogid = _mblogid(post_url)
    images = _search_image_urls(item)
    ai_signal = any(_action_data_value(node, "ai_tip") not in {"", "0"} for node in item.select("[action-data]"))
    return {
        "post_id": post_id,
        "mblogid": mblogid,
        "author_id": author_id,
        "user_name": normalize_weibo_text(str(name_node.get("nick-name") or name_node.get_text(" ", strip=True))),
        "publish_time": normalize_weibo_text(from_node.get_text(" ", strip=True)),
        "post_url": post_url,
        "original_image_urls": " | ".join(images),
        "image_count": len(images),
        "downloaded_image_count": 0,
        "image_local_paths": "",
        "raw_content": raw_content,
        "content": clean_topic_tags(raw_content, preserve_newlines=True),
        "has_video": bool(item.select_one("[class*='video'], [action-type*='video']")),
        "reposts": _action_count(item, "feed_list_forward"),
        "comments": _action_count(item, "feed_list_comment"),
        "likes": _action_count(item, "feed_list_like"),
        "non_author_comments": 0,
        "author_replies": 0,
        "topic_comment_factor": 1.0,
        "score": 0.0,
        "top_comment_1": "",
        "top_comment_2": "",
        "top_comment_3": "",
        "top_comment_count": 0,
        "engagement_total": 0,
        "activity_tag": expected if expected in tags else "",
        "search_tag_hints": [expected] if expected else [],
        "activity_tags": tags,
        "activity_zone": activity_zone(tags),
        "crawl_sources": ["tag_search"],
        "ai_image_signal": ai_signal,
    }


def _inside_nested_feed(item: Tag) -> bool:
    parent = item.parent
    while isinstance(parent, Tag):
        if parent.get("action-type") == "feed_list_item":
            return True
        parent = parent.parent
    return False


def _author_id(href: str) -> str:
    path = urlparse(to_absolute_url(href)).path
    match = re.search(r"/(?:u/)?(\d+)(?:/|$)", path)
    return match.group(1) if match else ""


def _mblogid(post_url: str) -> str:
    match = re.search(r"weibo\.com/(?:u/)?\d+/([^/?#]+)", post_url, flags=re.I)
    return match.group(1) if match else ""


def _action_count(item: Tag, action_type: str) -> int:
    node = item.select_one(f"[action-type='{action_type}']")
    if not node:
        return 0
    text = normalize_weibo_text(node.get_text(" ", strip=True)).replace(",", "")
    match = re.search(r"(\d+(?:\.\d+)?)\s*万", text)
    if match:
        return int(float(match.group(1)) * 10000)
    match = re.search(r"\d+", text)
    return int(match.group(0)) if match else 0


def _search_image_urls(item: Tag) -> list[str]:
    urls = list(extract_original_image_urls(item))
    for node in item.select(".media-piclist img[src], [node-type='fl_pic_list'] img[src]"):
        src = to_absolute_url(str(node.get("src") or ""))
        if src:
            urls.append(to_original_pic_url(src))
    return dedup_keep_order(urls)


def _action_data_value(node: Tag, key: str) -> str:
    values = parse_qs(str(node.get("action-data") or ""), keep_blank_values=True)
    return str((values.get(key) or [""])[0])


def search_page_state(html: str) -> dict[str, Any]:
    soup = BeautifulSoup(html, "lxml")
    cards = [card for card in soup.select("#pl_feedlist_index div[action-type='feed_list_item']")
             if not _inside_nested_feed(card)]
    return {
        "card_count": len(cards),
        "has_next": bool(soup.select_one("a.next, a[action-type='search_next']")),
        "no_results": search_page_has_no_results(html),
        "valid_feed": soup.select_one("#pl_feedlist_index") is not None,
        "blocked": any(word in html for word in ("Sina Visitor System", "访问频次过高", "访问过于频繁", "请输入验证码")),
    }
