from __future__ import annotations

import re
from datetime import datetime, timedelta

from modules.text_cleaning import normalize_weibo_text, strip_html_text

ISSUE_ONE_SATURDAY = datetime(2026, 4, 25)

PLATFORM_TITLE_SUFFIX_RE = re.compile(
    r"\s*[-_~｜|—–－]+(?:新浪(?:微博)?|微博)(?:超话(?:社区|详情|首页|主页)?|社区)?",
    flags=re.I,
)


def build_report_title(
    topic_name: str | None = None,
    super_topic: str | None = None,
    report_mode: str = "weekly",
) -> str:
    name = normalize_super_topic_name(topic_name or "")
    if not name:
        name = normalize_super_topic_name(str(super_topic or ""))
    mode = str(report_mode or "").strip().lower()
    if mode == "activity":
        return "Warma超话2026暑期活动统计"
    if mode == "birthday":
        return f"{name or 'Warma'}超话生贺特辑"
    report_kind = "月刊" if mode == "monthly" else "周报"
    return f"{name or '微博'}超话{report_kind}"


def normalize_issue_value(value: object) -> str:
    text = normalize_weibo_text(str(value or ""))
    if text.startswith("第") and text.endswith("期"):
        text = text[1:-1]
    digits = re.sub(r"\D+", "", text)
    return str(int(digits)) if digits else ""


def calculate_weekly_issue(reference: datetime | None = None) -> int:
    ref = reference or datetime.now()
    target_saturday = ref + timedelta(days=(5 - ref.weekday()) % 7)
    weeks = (target_saturday.date() - ISSUE_ONE_SATURDAY.date()).days // 7
    return max(1, weeks + 1)


def weekly_issue_from_config(config: dict) -> str:
    """Prefer a chosen issue, falling back to a title saved by older versions."""
    if str(config.get("report_mode") or "weekly").strip().lower() != "weekly":
        return ""
    issue = normalize_issue_value(config.get("issue") or config.get("week_issue"))
    if issue:
        return issue
    for key in ("report_title", "image_report_title"):
        match = re.search(r"第\s*(\d+)\s*期\s*$", str(config.get(key) or ""))
        if match:
            return normalize_issue_value(match.group(1))
    return ""


def publication_title(config: dict, *, image_title: bool = False) -> str:
    """Unnumbered publication name shared by text, image and historical exports."""
    mode = str(config.get("report_mode") or "weekly").strip().lower()
    override = config.get("image_report_title") if image_title else None
    title = normalize_report_title(override or config.get("report_title"))
    if title:
        if mode == "monthly" and title.endswith("周报"):
            return title.removesuffix("周报") + "月刊"
        return title
    return build_report_title(config.get("super_topic_name"), config.get("super_topic"), mode)


def format_report_title_with_issue(title: str, issue: object) -> str:
    clean_title = normalize_report_title(title).strip()
    normalized_issue = weekly_issue_from_config({"issue": issue, "report_title": title})
    if not clean_title or not normalized_issue:
        return clean_title
    clean_title = re.sub(r"\s*第\d+期\s*$", "", clean_title).strip()
    return f"{clean_title} 第{normalized_issue}期"


def normalize_report_title(value: str | None) -> str:
    raw = normalize_weibo_text(str(value or "")).strip()
    if not raw:
        return ""
    raw = re.sub(r"\s*第\s*\d+\s*期\s*$", "", raw).strip()
    raw = PLATFORM_TITLE_SUFFIX_RE.sub("", raw).strip()
    for suffix, mode in (("周报", "weekly"), ("月刊", "monthly")):
        if raw.endswith(suffix):
            topic_name = normalize_super_topic_name(raw.removesuffix(suffix))
            if topic_name:
                return build_report_title(topic_name, report_mode=mode)
    return raw


def normalize_super_topic_name(value: str) -> str:
    raw = normalize_weibo_text(str(value or ""))
    if not raw:
        return ""
    raw = raw.strip().strip("#")
    raw = re.sub(r"^https?://\S+$", "", raw, flags=re.I)
    raw = re.sub(r"^100808[0-9a-fA-F]+$", "", raw)
    raw = _pick_topic_name_segment(raw)
    raw = PLATFORM_TITLE_SUFFIX_RE.sub("", raw)
    raw = re.sub(r"\s*[-_~｜|—–－]+.*$", "", raw)
    raw = re.sub(r"(?:微博)?超话(?:社区|详情|首页|主页)?$", "", raw)
    raw = re.sub(r"(?:的)?微博(?:主页)?$", "", raw)
    raw = raw.strip(" #　-—~｜|：:")
    if not raw or raw.lower() in {"weibo", "m.weibo.cn", "weibo.com"}:
        return ""
    if raw.lower() == "warma":
        return "Warma"
    return raw[:40]


def _pick_topic_name_segment(raw: str) -> str:
    parts = [part.strip(" #　-—~｜|：:") for part in re.split(r"[，,、。；;]+", raw) if part.strip()]
    if not parts:
        return raw
    for part in parts:
        if "超话" in part:
            return part
    return parts[0] if len(parts[0]) <= 40 else raw


def extract_super_topic_name(page_html: str, fallback: str | None = None) -> str:
    html = str(page_html or "")
    candidates: list[str] = []

    title_match = re.search(r"<title[^>]*>(.*?)</title>", html, flags=re.I | re.S)
    if title_match:
        candidates.append(strip_html_text(title_match.group(1)))

    for pattern in (
        r'<meta[^>]+(?:property|name)=["\'](?:og:title|keywords|description)["\'][^>]+content=["\']([^"\']+)["\']',
        r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+(?:property|name)=["\'](?:og:title|keywords|description)["\']',
    ):
        candidates.extend(strip_html_text(match.group(1)) for match in re.finditer(pattern, html, flags=re.I | re.S))

    topic_match = re.search(r"#?\s*([^#<>{}\"'，。；;~｜|]{1,40}?)\s*超话", html)
    if topic_match:
        candidates.append(topic_match.group(1))

    candidates.append(str(fallback or ""))

    for candidate in candidates:
        name = normalize_super_topic_name(candidate)
        if name:
            return name
    return ""
