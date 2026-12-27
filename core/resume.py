"""Explicit recovery of a weekly/monthly snapshot into a separate run."""

from __future__ import annotations

import re
import hashlib
from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from core.cache import CacheStore
from core.config import build_crawl_config
from core.crawl_types import CrawlError
from core.errors import CacheError
from modules.text_cleaning import clean_post_text
from modules.images.media_policy import MEDIA_VERSION
from modules.weibo_url import parse_super_topic_id

STAGES = ("posts_scored", "posts_hydrated", "posts_raw")
KINDS = {"text", "comments", "images"}
WEIGHT_KEYS = ("likes_weight", "comment_weight", "author_reply_weight", "repost_weight")


def checkpoint(folder: Path, *, store: CacheStore | None = None) -> str:
    cache = (store or CacheStore(folder)).cache_dir
    if not (cache / "run_config.json").is_file():
        return ""
    return next((name for name in STAGES if (cache / (name + ".json")).is_file()), "")


def _valid_url(url, domains):
    parsed = urlsplit(str(url))
    host = parsed.hostname or ""
    return (
        parsed.scheme in {"https", "http"}
        and not parsed.username
        and any(host == d or host.endswith("." + d) for d in domains)
    )


def prepare_resume(source, payload):
    source = Path(source).resolve()
    if not re.fullmatch(r"\d{8}_\d{6}", source.name) or source.name != payload.get("run_id"):
        raise ValueError("仅支持时间戳运行目录。")
    saved = CacheStore(source)
    stage = checkpoint(source, store=saved)
    if not stage:
        raise ValueError("尚未保存完整的帖子列表，请重新抓取。")
    raw = saved.read_stage("run_config") or {}
    if (
        not isinstance(raw, dict)
        or raw.get("report_mode") not in ("weekly", "monthly")
        or not parse_super_topic_id(raw.get("super_topic", ""))
    ):
        raise ValueError("仅支持原始配置完整的周报和月刊。")
    targets = payload.get("repair", [])
    if not isinstance(targets, list) or any(not isinstance(k, str) or k not in KINDS for k in targets):
        raise ValueError("无效的补抓范围。")
    if targets and stage != "posts_scored":
        raise ValueError("尚未完成评分，请使用断点续跑。")
    # Never read credentials, output destinations or concurrency from the snapshot.
    params = {
        k: raw[k]
        for k in (
            "super_topic",
            "report_mode",
            "report_month",
            "issue",
            "window_start",
            "window_end",
            "topic_comment_factor",
            "likes_weight",
            "comment_weight",
            "author_reply_weight",
            "repost_weight",
            "max_pages",
            "pause_seconds",
            "report_exports",
        )
        if k in raw
    }
    params["cookie"] = payload.get("cookie", "")
    cfg, _ = build_crawl_config(params)
    cfg.carryover_hours = max(0, int(raw.get("carryover_hours") or 0))
    recorded = raw.get("score_weights_verified", True) and all(key in raw for key in WEIGHT_KEYS)
    return cfg, ResumePlan(source, stage, frozenset(targets), recorded)


@dataclass(frozen=True)
class ResumePlan:
    source: Path
    stage: str
    targets: frozenset[str]
    recorded_weights: bool = True

    @property
    def score_weights_verified(self):
        # A text/image-only retry must not turn defaults into historical weights.
        return self.stage != "posts_scored" or self.recorded_weights or "comments" in self.targets

    def info(self):
        return {"source_run": self.source.name, "checkpoint": self.stage, "repair": sorted(self.targets)}

    def restore(self, crawler, cfg, target):
        saved = CacheStore(self.source)
        raw = saved.read_stage("run_config")
        posts = saved.read_stage(self.stage)
        if not isinstance(posts, list) or not posts or not all(isinstance(p, dict) for p in posts):
            raise CrawlError("检查点中的帖子数据为空或损坏，请重新抓取。")
        for p in posts:
            pid = str(p.get("post_id") or "")
            if pid and not re.fullmatch(r"[A-Za-z0-9_-]+", pid):
                raise CrawlError("帖子标识异常，已停止恢复。")
            # An old score_detail may still contain the uncalibrated score.
            detail = p.get("score_detail")
            if isinstance(detail, dict) and "score" in p and "time_weight" in p:
                for key, value in (("final_score", p["score"]), ("time_weight", p["time_weight"])):
                    if key in detail and detail[key] != value:
                        detail.setdefault("initial_" + key, detail[key])
                        detail[key] = value
            if self.stage != "posts_raw" and "content" in p:
                p["content"] = clean_post_text(p["content"], p.get("raw_content"))
            if p.get("post_url") and not _valid_url(p["post_url"], ("weibo.com", "weibo.cn")):
                raise CrawlError("历史数据包含非微博原帖链接，已停止恢复。")
        crawler.report_mode = cfg.report_mode
        crawler.report_title = raw.get("report_title") or ""
        crawler.topic_name = raw.get("super_topic_name") or ""
        target.write_stage("recovery_source", self.info())
        for stage in ("posts_raw", "posts_hydrated"):
            if stage == self.stage or stage == "posts_hydrated" and self.stage == "posts_raw":
                break
            prior = saved.read_stage(stage)
            if prior is not None:
                target.write_stage(stage, prior)
        if self.stage != "posts_scored":
            if self.stage == "posts_raw":
                target.write_stage("posts_raw", posts)
            if not self.recorded_weights:
                crawler.warnings.append("旧任务未记录完整评分权重，续跑采用默认权重和已记录的评论系数。")
            return crawler.complete_period(posts, cfg, hydrated=self.stage == "posts_hydrated")

        # These are historical observations, never new shared-cache hits.
        crawler.warnings.append(f"基于 {self.source.name} 的历史快照，未更新全部互动量。")
        previous = saved.read_stage("community_stats") or {}
        for warning in previous.get("warnings", []):
            if warning and warning not in crawler.warnings:
                crawler.warnings.append("原任务提示：" + str(warning))
        if "text" in self.targets:
            crawler._progress("hydrate", 0, 0, "核对待补全正文")
            pending = [
                p
                for p in posts
                if p.get("full_text_status") == "partial"
                or p.get("media_status") == "needs_refresh"
                or p.get("has_video")
                and p.get("image_media_version") != MEDIA_VERSION
            ]
            if pending:
                crawler.hydrate_full_text_posts(pending, max_workers=cfg.text_workers, force=True)
        crawler.record_text_coverage(posts)
        if "comments" in self.targets:
            crawler._progress("score", 0, 0, "核对需补抓评论的帖子")
            if not self.recorded_weights:
                # Old tasks predate saved weights. Infer only when all observed
                # contributions agree, otherwise do not silently change scoring.
                _recover_weights(posts, cfg)
                crawler.warnings.append("旧任务未保存完整权重，已按历史评分分项核对。")
            changed = _repair_comments(crawler, cfg, posts)
        else:
            changed = False
        _retain_comment_evidence(saved, target, posts, crawler)
        if changed:
            return crawler.finalize_scores(posts, cfg, check_candidates=False)
        crawler._validate_comment_analysis_health(posts)
        return posts

    def selections(self, candidates, comment_candidates):
        from modules.comments.selection import validate_comment_selection

        store = CacheStore(self.source)
        selected = store.read_stage("selected_posts") or []
        saved = store.read_stage("comment_selection") or {}
        if not selected:
            selected = (store.read_stage("selection_audit") or {}).get("selected_posts") or []
        if not selected:
            return {}
        positions = {str(row.get("post_id")): i for i, row in enumerate(candidates) if row.get("post_id")}
        indexes = [positions[str(row["post_id"])] for row in selected if str(row.get("post_id")) in positions]
        result = {"indexes": indexes, "missing": len(selected) - len(indexes)}
        if "selected" in saved:
            try:
                result["comments"] = validate_comment_selection(comment_candidates, saved["selected"])
            except ValueError:
                result["comments_changed"] = True
                result["comments"] = {key: [] for key in comment_candidates}
        return result

    def image_sources(self, posts=None):
        store = CacheStore(self.source)
        manifest = store.read_stage("images_manifest") or {}
        result = {}
        root = (self.source / "images").resolve()
        if not root.is_relative_to(self.source):
            return result
        for row in manifest.get("success", []):
            path = (self.source / str(row.get("local_path") or "")).resolve()
            if path.is_relative_to(root) and path.is_file() and row.get("url"):
                result[str(row.get("post_id")), row["url"]] = path
        # An interrupted download may have saved files before images_manifest.
        # Match only the original post and the exact URL digest used by the writer.
        if posts and not manifest and root.is_dir():
            from modules.images.media_policy import split, still_urls

            seen = {}
            for path in root.glob("*/*"):
                match = re.fullmatch(
                    r"([A-Za-z0-9_-]+)_(?:post|comment\d+)_\d+_([0-9a-f]{10})\.\w+", path.name
                )
                if match and path.resolve().is_relative_to(root) and path.is_file():
                    seen[match.groups()] = path
            for post in posts:
                pid = str(post.get("post_id") or "")
                urls = list(still_urls(post))
                for comment in post.get("top_comments_data") or []:
                    urls.extend(split(comment.get("image_urls")))
                for url in urls:
                    key = pid, hashlib.md5(url.encode("utf-8")).hexdigest()[:10]
                    if key in seen:
                        result[pid, url] = seen[key]
        return result


def _retain_comment_evidence(saved, target, posts, crawler):
    """Carry matching audit records into this run only, preserving fetch times."""
    local = CacheStore(target.run_dir, cache_root=target.cache_root if target.cache_location == "project_root" else None)
    for post in posts:
        pid = str(post.get("post_id") or "")
        if not pid or not post.get("all_comments_data"):
            continue
        try:
            if (local.comments_dir / f"post_{pid}.json").is_file():
                continue
            data = saved.read_comment_cache(pid)
            if data and data.get("all_comments") == post["all_comments_data"]:
                local.write_comment_cache(pid, data)
        except (CacheError, OSError) as exc:
            crawler.warnings.append(f"未复制帖子 {pid} 的历史评论记录，评分快照仍保留。{type(exc).__name__}")


def _repair_comments(crawler, cfg, posts):
    incomplete = [
        p
        for p in posts
        if int(p.get("comments") or 0) > 0
        and p.get("post_id")
        and p.get("author_id")
        and (
            p.get("comment_status") != "complete"
            or p.get("unresolved_comment_count")
            or len(p.get("all_comments_data") or []) < int(p["comments"])
        )
    ]
    if not incomplete:
        return False
    fresh = deepcopy(incomplete)
    for row in fresh:
        for key in (
            "comment_status",
            "comment_analysis_error",
            "comment_errors",
            "comment_pagination_audit",
            "comment_analysis_attempted",
            "unresolved_comment_count",
            "all_comments_data",
            "top_comments_data",
        ):
            row.pop(key, None)
    # Hold new records until we know they did not reduce historical coverage.
    writer = crawler.comment_cache_writer
    pending = {}
    crawler.comment_cache_writer = pending.__setitem__
    try:
        crawler.enrich_score_fields(fresh, cfg)
    finally:
        crawler.comment_cache_writer = writer
    changed = False
    for old, new in zip(incomplete, fresh):
        previous_count = len(old.get("all_comments_data") or [])
        if new.get("comment_analysis_error") or len(new.get("all_comments_data") or []) < previous_count:
            old["comment_analysis_error"] = "本次补抓未改善覆盖，保留历史快照"
            old["comment_analysis_attempted"] = True
            crawler.warnings.append(f"帖子 {old['post_id']} 的补抓未取得更完整结果，保留原评论。")
        else:
            pid = str(old["post_id"])
            if pid in pending:
                crawler._write_comment_cache(pid, pending[pid])
            old.clear()
            old.update(new)
            changed = True
    return changed


def _recover_weights(posts, cfg):
    """Use the original breakdown to check historical weights, including zero."""
    for field, points, count in [
        ("likes_weight", "likes_score", "likes"),
        ("comment_weight", "non_author_comment_score", "non_author_comments"),
        ("author_reply_weight", "author_reply_score", "author_replies"),
        ("repost_weight", "repost_score", "reposts"),
    ]:
        observations = [
            (float(p[count]), float(p["score_detail"][points]))
            for p in posts
            if p.get(count) and points in (p.get("score_detail") or {})
        ]
        if not observations:
            raise CrawlError("旧缓存缺少可验证的评分分项，请重新抓取或仅重新导出。")
        factor = cfg.topic_comment_factor if field == "comment_weight" else 1.0
        n, value = max(observations)
        weight = value / n / factor
        if any(abs(num * factor * weight - score) > 0.00011 for num, score in observations):
            raise CrawlError("旧数据无法确认原评分口径，请重新抓取或仅重新导出。")
        setattr(cfg, field, round(weight, 10))
