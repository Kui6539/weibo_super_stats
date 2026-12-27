"""Time distribution calibration, independent of networking and job state."""

from __future__ import annotations

import heapq
import re
from collections import Counter
from datetime import datetime

from core.crawl_types import CrawlConfig
from export.summary_exporter import calc_date_distribution_fit as _calc_date_distribution_fit
from modules.activity_rules import ACTIVITY_REPORT_MODE, ACTIVITY_TIME_MODELS, apply_activity_scores
from modules.crawler_filters import should_exclude_post
from modules.crawler_scoring import (
    MONTHLY_TIME_WEIGHT_STRENGTH,
    WEEKLY_TIME_WEIGHT_MAX_STRENGTH,
    commit_calibration,
)
from modules.time_utils import parse_weibo_time as parse_publish_datetime


def _time_age_ratio(
    publish_dt: datetime | None,
    now: datetime,
    window_start: datetime | None = None,
) -> float | None:
    if publish_dt is None:
        return None
    age_hours = max(0.0, (now - publish_dt).total_seconds() / 3600.0)
    window_hours = 7.0 * 24.0
    if window_start is not None and now > window_start:
        window_hours = max(24.0, (now - window_start).total_seconds() / 3600.0)
    return min(1.0, age_hours / window_hours)


def _time_weight_from_age_ratio(age_ratio: float | None, strength: float = 0.06) -> float:
    if age_ratio is None:
        return 1.0
    # 中心约 1.01；周报强度上限 0.18 时范围约 [1.10, 0.92]。
    s = max(0.0, float(strength))
    weight = 1.01 + s * (0.5 - age_ratio)
    return min(1.10, max(0.90, weight))


def _date_key_from_publish_time(text: str, parsed_dt: datetime | None = None) -> str:
    if parsed_dt is not None:
        return parsed_dt.strftime("%Y-%m-%d")
    m = re.search(r"(\d{4}-\d{1,2}-\d{1,2})", str(text or "").strip())
    if m:
        return m.group(1)
    return "未知日期"


def recalibrate(posts: list[dict], config: CrawlConfig, log) -> None:
    rows = list(posts)
    if str(config.report_mode or "").strip().lower() == ACTIVITY_REPORT_MODE:
        apply_activity_scores(rows, reference_time=config.window_end or datetime.now())
        caps = "/".join(f"{name}:{float(model['cap']):.2f}" for name, model in ACTIVITY_TIME_MODELS.items())
        log(
            "活动评分已完成：公告原始分单独保留；综合分采用保守/均衡/宽松三条非线性成熟曲线，"
            f"权重 25%/50%/25%，补偿上限 {caps}。"
        )
        return
    if len(rows) < 12:
        return

    # 只用可入选候选帖评估拟合；月刊使用固定轻量权重，周报再做动态校准
    row_meta: list[tuple[dict, float, datetime | None, str, float | None]] = []
    all_dist: Counter[str] = Counter()
    ref_now = config.window_end or datetime.now()
    for row in rows:
        publish_time = str(row.get("publish_time", "") or "")
        dt = parse_publish_datetime(publish_time)
        date_key = _date_key_from_publish_time(publish_time, dt)
        base_score = float(row.get("base_score", row.get("score", 0.0)) or 0.0)
        age_ratio = _time_age_ratio(dt, ref_now, config.window_start)
        row_meta.append((row, base_score, dt, date_key, age_ratio))
        all_dist[date_key] += 1

    candidate_meta = [item for item in row_meta if not should_exclude_post(item[0])[0]]
    candidate_rows = [item[0] for item in candidate_meta]
    if len(candidate_rows) < 12:
        return

    if not all_dist:
        return

    if config.report_mode == "monthly":
        chosen_strength = MONTHLY_TIME_WEIGHT_STRENGTH
        for row, base_score, _dt, _date_key, age_ratio in row_meta:
            w = _time_weight_from_age_ratio(age_ratio, chosen_strength)
            commit_calibration(row, base_score, w)
        log("月刊时间权重已按整月归一化：月初约 0.98、月中约 1.01、月末约 1.04，时间仅作为轻微调和项。")
        return

    # 周报时间只做温和调和，避免为了日期分布让低互动新帖反超高互动旧帖。
    strengths = [x / 100.0 for x in range(0, int(WEEKLY_TIME_WEIGHT_MAX_STRENGTH * 100) + 1, 2)]
    top_n = min(15, len(candidate_rows))
    target_low, target_high = 0.90, 0.93
    target_mid = (target_low + target_high) / 2.0

    results: list[dict] = []
    for strength in strengths:
        picked = heapq.nlargest(
            top_n,
            (
                (base_score * _time_weight_from_age_ratio(age_ratio, strength), date_key, row)
                for row, base_score, _dt, date_key, age_ratio in candidate_meta
            ),
            key=lambda x: x[0],
        )
        picked_dist = Counter(item[1] for item in picked)
        fit_info = _calc_date_distribution_fit(all_dist, picked_dist)
        fit_score = float(fit_info.get("fit_score", 0.0) or 0.0)
        avg_score = sum(item[0] for item in picked) / max(1, top_n)
        in_range = target_low <= fit_score <= target_high
        results.append(
            {
                "strength": strength,
                "fit_score": fit_score,
                "avg_score": avg_score,
                "in_range": in_range,
                "fit_gap": abs(fit_score - target_mid),
            }
        )

    if not results:
        return

    best = sorted(
        results,
        key=lambda x: (
            0 if x["in_range"] else 1,
            x["fit_gap"],
            -float(x["avg_score"]),
        ),
    )[0]

    # 兜底：若没有任何候选进入目标区间，则优先取拟合度最高者
    if not any(bool(x["in_range"]) for x in results):
        best = sorted(
            results,
            key=lambda x: (
                -float(x["fit_score"]),
                -float(x["avg_score"]),
            ),
        )[0]
        best_fit = max(float(x["fit_score"]) for x in results)
        log(
            "注意：当前窗口仅靠时间权重难以达到目标拟合区间，"
            f"本次可达到的最高预估拟合度为 {best_fit * 100:.2f}%"
        )

    chosen_strength = float(best["strength"])
    for row, base_score, _dt, _date_key, age_ratio in row_meta:
        w = _time_weight_from_age_ratio(age_ratio, chosen_strength)
        commit_calibration(row, base_score, w)

    log(f"时间权重校准完成：strength={chosen_strength:.2f}，预估拟合度={float(best['fit_score']) * 100:.2f}%")
