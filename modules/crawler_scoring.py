from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any


MONTHLY_TIME_WEIGHT_STRENGTH = 0.06
WEEKLY_TIME_WEIGHT_MAX_STRENGTH = 0.18
TIME_WEIGHT_MIN = 0.90
TIME_WEIGHT_MAX = 1.10


@dataclass(slots=True)
class ScoreDetail:
    likes_score: float
    non_author_comment_score: float
    author_reply_score: float
    repost_score: float
    base_score: float
    time_weight: float
    final_score: float

    def to_dict(self) -> dict[str, float]:
        return {
            "likes_score": self.likes_score,
            "non_author_comment_score": self.non_author_comment_score,
            "author_reply_score": self.author_reply_score,
            "repost_score": self.repost_score,
            "base_score": self.base_score,
            "time_weight": self.time_weight,
            "final_score": self.final_score,
        }


@dataclass(frozen=True, slots=True)
class PreparedScoreConfig:
    topic_comment_factor: float
    likes_weight: float
    comment_weight: float
    author_reply_weight: float
    repost_weight: float
    ref_now: datetime | None
    window_start: datetime | None = None
    report_mode: str = "weekly"


def prepare_score_config(config: dict | Any) -> PreparedScoreConfig:
    if isinstance(config, PreparedScoreConfig):
        return config
    return PreparedScoreConfig(
        topic_comment_factor=max(0.5, _config_float(config, "topic_comment_factor", 1.0)),
        likes_weight=_config_float(config, "likes_weight", 0.3),
        comment_weight=_config_float(config, "comment_weight", 0.5),
        author_reply_weight=_config_float(config, "author_reply_weight", 0.2),
        repost_weight=_config_float(config, "repost_weight", 0.1),
        ref_now=_config_value(config, "window_end", None),
        window_start=_config_value(config, "window_start", None),
        report_mode=str(_config_value(config, "report_mode", "weekly") or "weekly").strip().lower(),
    )


def calculate_time_weight(
    publish_dt: datetime | None,
    ref_now: datetime | None = None,
    window_start: datetime | None = None,
    strength: float = 0.06,
) -> float:
    if publish_dt is None:
        return 1.0
    now = ref_now or datetime.now()
    age_hours = max(0.0, (now - publish_dt).total_seconds() / 3600)
    window_hours = 7.0 * 24.0
    if isinstance(window_start, datetime) and now > window_start:
        window_hours = max(24.0, (now - window_start).total_seconds() / 3600)
    age_ratio = min(1.0, age_hours / window_hours)
    weight = 1.01 + max(0.0, float(strength)) * (0.5 - age_ratio)
    return min(TIME_WEIGHT_MAX, max(TIME_WEIGHT_MIN, weight))


def calculate_score(post: dict, config: dict | Any) -> ScoreDetail:
    publish_dt = _config_value(post, "publish_dt", None)
    return calculate_score_values(
        likes=post.get("likes"),
        comments=post.get("comments"),
        author_replies=post.get("author_replies"),
        reposts=post.get("reposts"),
        publish_dt=publish_dt if isinstance(publish_dt, datetime) else None,
        config=config,
        non_author_override=post.get("_score_non_author_comments"),
    )


def calculate_score_values(
    likes: Any,
    comments: Any,
    author_replies: Any,
    reposts: Any,
    publish_dt: datetime | None,
    config: dict | Any,
    non_author_override: Any = None,
) -> ScoreDetail:
    score_config = prepare_score_config(config)
    likes = _to_int(likes)
    reposts = _to_int(reposts)
    total_comments = _to_int(comments)
    author_replies = min(_to_int(author_replies), total_comments)
    non_author_comments = max(
        0, total_comments - author_replies if non_author_override is None else _to_int(non_author_override)
    )

    likes_score = likes * score_config.likes_weight
    non_author_comment_score = non_author_comments * score_config.comment_weight * score_config.topic_comment_factor
    author_reply_score = author_replies * score_config.author_reply_weight
    repost_score = reposts * score_config.repost_weight
    base_score = likes_score + non_author_comment_score + author_reply_score + repost_score
    if score_config.report_mode == "activity":
        time_weight = 1.0
    else:
        time_weight = calculate_time_weight(
            publish_dt if isinstance(publish_dt, datetime) else None,
            score_config.ref_now if isinstance(score_config.ref_now, datetime) else None,
            window_start=score_config.window_start if isinstance(score_config.window_start, datetime) else None,
            strength=MONTHLY_TIME_WEIGHT_STRENGTH if score_config.report_mode == "monthly" else 0.06,
        )
    final_score = base_score * time_weight
    return ScoreDetail(
        likes_score=round(likes_score, 4),
        non_author_comment_score=round(non_author_comment_score, 4),
        author_reply_score=round(author_reply_score, 4),
        repost_score=round(repost_score, 4),
        base_score=round(base_score, 4),
        time_weight=round(time_weight, 4),
        final_score=round(final_score, 4),
    )


def _to_int(value: Any) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def _config_float(config: dict | Any, key: str, default: float) -> float:
    try:
        return float(_config_value(config, key, default))
    except (TypeError, ValueError):
        return default


def _config_value(config: dict | Any, key: str, default: Any) -> Any:
    if isinstance(config, dict):
        return config.get(key, default)
    return getattr(config, key, default)


def commit_calibration(row: dict, base: float, weight: float) -> None:
    """Store the actual ranking values and retain the pre-calibration inputs."""
    row["time_weight"] = round(weight, 4)
    row["score"] = round(base * weight, 4)
    detail = dict(row.get("score_detail") or {})
    for field in ("time_weight", "final_score"):
        if field in detail:
            detail.setdefault("initial_" + field, detail[field])
    detail.update(time_weight=row["time_weight"], final_score=row["score"])
    row["score_detail"] = detail
