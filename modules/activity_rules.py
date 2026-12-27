from __future__ import annotations

import math
import re
from collections import Counter
from datetime import datetime
from typing import Any, Iterable
from modules.images.media_policy import merge_media_fields


ACTIVITY_REPORT_MODE = "activity"
ACTIVITY_NAME = "Warma超话2026暑期活动"
ACTIVITY_START = datetime(2026, 7, 11, 0, 0)
ACTIVITY_END = datetime(2026, 9, 11, 0, 0)
ACTIVITY_TAGS = (
    "warma超话2026夏日活动二创区",
    "warma超话2026夏日活动非二创区",
)
ACTIVITY_TAG_LABELS = {
    ACTIVITY_TAGS[0]: "二创区",
    ACTIVITY_TAGS[1]: "非二创区",
}

# The announcement's formula is kept as the auditable official score.  The
# nonlinear models below only compensate for the shorter observation time of
# entries posted close to the deadline.  Their caps deliberately keep time
# from overpowering actual engagement.
ACTIVITY_TIME_MODELS = {
    "conservative": {"tau_days": 0.75, "shape": 0.82, "cap": 1.12, "weight": 0.25},
    "balanced": {"tau_days": 1.50, "shape": 0.80, "cap": 1.22, "weight": 0.50},
    "generous": {"tau_days": 3.00, "shape": 0.76, "cap": 1.35, "weight": 0.25},
}


def find_activity_tags(text: Any) -> list[str]:
    compact = re.sub(r"\s+", "", str(text or "")).lower()
    return [tag for tag in ACTIVITY_TAGS if tag.lower() in compact]


def activity_zone(tags: Iterable[str]) -> str:
    labels = [ACTIVITY_TAG_LABELS[tag] for tag in tags if tag in ACTIVITY_TAG_LABELS]
    return "、".join(dict.fromkeys(labels))


def is_activity_post(post: dict[str, Any]) -> bool:
    declared = [str(tag) for tag in list(post.get("activity_tags") or [])]
    if any(tag in ACTIVITY_TAGS for tag in declared):
        return True
    searchable = "\n".join(
        str(post.get(key) or "")
        for key in ("raw_content", "content", "activity_tag")
    )
    return bool(find_activity_tags(searchable))


def annotate_activity_post(post: dict[str, Any]) -> dict[str, Any]:
    tags = list(post.get("activity_tags") or [])
    tags.extend(find_activity_tags(post.get("raw_content")))
    tags.extend(find_activity_tags(post.get("content")))
    single = str(post.get("activity_tag") or "").strip().strip("#")
    if single in ACTIVITY_TAGS:
        tags.append(single)
    tags = [tag for tag in dict.fromkeys(tags) if tag in ACTIVITY_TAGS]
    post["activity_tags"] = tags
    post["activity_zone"] = activity_zone(tags)
    post["activity_zone_status"] = "confirmed" if len(tags) == 1 else "需人工确认分区"
    return post


def extract_super_topic_level(data: Any, topic_id: str) -> tuple[int | None, str]:
    """Extract a topic-specific level from context-bound Weibo card IDs."""
    topic = re.escape(str(topic_id or "").strip())
    if not topic:
        return None, ""
    pattern = re.compile(rf"topic_{topic}_lv(\d+)", flags=re.I)
    values: list[tuple[int, str]] = []

    def walk(value: Any, path: str = "") -> None:
        if isinstance(value, dict):
            for key, child in value.items():
                walk(child, f"{path}.{key}" if path else str(key))
        elif isinstance(value, list):
            for index, child in enumerate(value):
                walk(child, f"{path}[{index}]")
        elif isinstance(value, str):
            match = pattern.search(value)
            if match:
                values.append((int(match.group(1)), path))

    walk(data)
    if not values:
        return None, ""
    level, path = max(values, key=lambda item: item[0])
    return level, f"weibo:{path}"


def merge_activity_posts(posts: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    """Merge the same post across super-topic, tag-search and local archives."""
    rows: list[dict[str, Any]] = []
    by_id: dict[str, dict[str, Any]] = {}
    for raw in posts:
        if not isinstance(raw, dict):
            continue
        post = annotate_activity_post(dict(raw))
        post_id = str(post.get("post_id") or post.get("idstr") or post.get("id") or "").strip()
        if not post_id or post_id not in by_id:
            rows.append(post)
            if post_id:
                by_id[post_id] = post
            continue
        _merge_activity_post(by_id[post_id], post)
    return rows


def _merge_activity_post(target: dict[str, Any], incoming: dict[str, Any]) -> None:
    for key in ("likes", "comments", "reposts", "image_count", "super_topic_level"):
        if key == "super_topic_level" and incoming.get(key) in {None, ""}:
            continue
        try:
            old = int(target.get(key) or 0)
            new = int(incoming.get(key) or 0)
        except (TypeError, ValueError):
            continue
        if new > old or (key == "super_topic_level" and not target.get(key)):
            target[key] = new

    for key in (
        "mblogid",
        "author_id",
        "user_name",
        "publish_time",
        "post_url",
        "raw_content",
        "content",
        "original_image_urls",
        "super_topic_level_source",
    ):
        old = str(target.get(key) or "")
        new = str(incoming.get(key) or "")
        prefer_absolute_time = key == "publish_time" and bool(re.match(r"\d{4}-\d{2}-\d{2}", new)) and not bool(
            re.match(r"\d{4}-\d{2}-\d{2}", old)
        )
        if new and (
            not old
            or prefer_absolute_time
            or (key in {"raw_content", "content", "original_image_urls"} and len(new) > len(old))
        ):
            target[key] = incoming.get(key)

    for key in ("activity_tags", "crawl_sources"):
        combined = [*list(target.get(key) or []), *list(incoming.get(key) or [])]
        target[key] = list(dict.fromkeys(str(value) for value in combined if str(value).strip()))
    target["activity_zone"] = activity_zone(target.get("activity_tags") or [])
    target["ai_image_signal"] = bool(target.get("ai_image_signal") or incoming.get("ai_image_signal"))
    target["has_video"] = bool(target.get("has_video") or incoming.get("has_video"))
    merge_media_fields(target, incoming)


def activity_time_factor(age_days: float, *, tau_days: float, shape: float, cap: float) -> float:
    age = max(0.0, float(age_days))
    tau = max(0.01, float(tau_days))
    maturity = 1.0 - math.exp(-((age / tau) ** max(0.1, float(shape))))
    if maturity <= 0:
        return float(cap)
    return min(float(cap), max(1.0, 1.0 / maturity))


def apply_activity_scores(
    posts: Iterable[dict[str, Any]],
    *,
    reference_time: datetime = ACTIVITY_END,
) -> list[dict[str, Any]]:
    rows = [post for post in posts if isinstance(post, dict)]
    for post in rows:
        published = _parse_datetime(post.get("publish_time"))
        age_days = (
            max(0.0, (reference_time - published).total_seconds() / 86400.0)
            if published
            else max(30.0, (reference_time - ACTIVITY_START).total_seconds() / 86400.0)
        )
        official = float(post.get("base_score", post.get("score", 0.0)) or 0.0)
        model_scores: dict[str, float] = {}
        model_factors: dict[str, float] = {}
        composite = 0.0
        for name, model in ACTIVITY_TIME_MODELS.items():
            factor = activity_time_factor(
                age_days,
                tau_days=float(model["tau_days"]),
                shape=float(model["shape"]),
                cap=float(model["cap"]),
            )
            score = official * factor
            model_factors[name] = round(factor, 4)
            model_scores[name] = round(score, 4)
            composite += score * float(model["weight"])

        post["official_score"] = round(official, 4)
        post["activity_age_days"] = round(age_days, 4)
        post["score_observed_at"] = reference_time.isoformat(timespec="seconds")
        post["activity_time_status"] = "calculated" if published else "发布时间缺失，未给予新帖补偿"
        post["activity_time_factors"] = model_factors
        post["activity_model_scores"] = model_scores
        post["activity_score"] = round(composite, 4)
        post["time_weight"] = round(composite / official, 4) if official > 0 else 1.0
        post["score"] = round(composite, 4)
        post["activity_score_detail"] = {
            "official_formula": "likes*0.3 + non_author_comments*0.5 + author_replies*0.2 + reposts*0.1",
            "official_score": round(official, 4),
            "age_days_at_deadline": round(age_days, 4),
            "observation_time": reference_time.isoformat(timespec="seconds"),
            "time_factors": model_factors,
            "model_scores": model_scores,
            "ensemble_weights": {name: model["weight"] for name, model in ACTIVITY_TIME_MODELS.items()},
            "composite_score": round(composite, 4),
        }

    # The two divisions award prizes independently. Dual-tag entries remain in
    # the audit, but cannot silently occupy a place in both divisions.
    zones: dict[str, list[dict]] = {}
    for row in rows:
        annotate_activity_post(row)
        zones.setdefault(row["activity_zone"], []).append(row)
        for key in ("official_rank", "activity_rank", "author_official_rank", "author_composite_rank"):
            row[key] = ""
    for zone, members in zones.items():
        _mark_author_best(members)
        if zone in ACTIVITY_TAG_LABELS.values():
            _rank(members)
            _rank_metric([r for r in members if r["author_official_best"]], "official_score", "author_official_rank")
            _rank_metric([r for r in members if r["author_composite_best"]], "activity_score", "author_composite_rank")
    return rows


def _mark_author_best(rows: list[dict[str, Any]]) -> None:
    counts = Counter(str(row.get("author_id") or row.get("user_name") or "") for row in rows)
    best_official: dict[str, dict[str, Any]] = {}
    best_composite: dict[str, dict[str, Any]] = {}
    for row in rows:
        key = str(row.get("author_id") or row.get("user_name") or "")
        if key not in best_official or float(row.get("official_score", 0) or 0) > float(best_official[key].get("official_score", 0) or 0):
            best_official[key] = row
        if key not in best_composite or float(row.get("activity_score", 0) or 0) > float(best_composite[key].get("activity_score", 0) or 0):
            best_composite[key] = row
    for row in rows:
        key = str(row.get("author_id") or row.get("user_name") or "")
        row["author_entry_count"] = counts[key]
        row["author_official_best"] = best_official.get(key) is row
        row["author_composite_best"] = best_composite.get(key) is row


def _rank(rows: list[dict[str, Any]]) -> None:
    _rank_metric(rows, "official_score", "official_rank")
    _rank_metric(rows, "activity_score", "activity_rank")


def _rank_metric(rows: list[dict], metric: str, target: str) -> None:
    ordered = sorted(rows, key=lambda row: (-float(row.get(metric) or 0), str(row.get("post_id") or "")))
    last_score, rank = None, 0
    for index, row in enumerate(ordered, start=1):
        score = float(row.get(metric) or 0)
        if score != last_score:
            rank = index
        row[target] = rank
        last_score = score


def _parse_datetime(value: Any) -> datetime | None:
    raw = str(value or "").strip()
    for fmt in (
        "%Y-%m-%d %H:%M:%S",
        "%Y-%m-%d %H:%M",
        "%Y-%m-%dT%H:%M:%S",
        "%Y-%m-%dT%H:%M",
    ):
        try:
            return datetime.strptime(raw, fmt)
        except ValueError:
            continue
    return None
