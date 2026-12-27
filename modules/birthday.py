"""One-off birthday collection and explicit human selection; no post scoring."""
from __future__ import annotations

import copy
import html
import json
from datetime import datetime
from pathlib import Path

from core.cache import CacheStore
from export.archive import export_zip
from modules.activity_pipeline import ActivityPipeline
from modules.activity_comments import ActivityCommentCollector, reusable_activity_cache
from modules.text_cleaning import clean_post_text
from modules.time_utils import parse_weibo_time
from modules.weibo_url import parse_super_topic_id
from modules.images.media_policy import sanitize_still_media

# The strict set is kept for backwards-compatible unit tests and for callers that
# want only explicit birthday wording.  The one-off birthday run uses the wide
# set below: it is intentionally a candidate finder, not the final inclusion
# rule.  In particular, a greeting image may have a generic caption.
KEYWORDS = ("生日快乐", "生贺", "生日快樂", "生賀", "生日祝福", "贺生", "賀生", "happy birthday")
WIDE_KEYWORDS = KEYWORDS + (
    "生日", "生快", "庆生", "慶生", "生日会", "生日會", "贺图", "賀圖", "贺卡", "賀卡", "祝福", "祝贺", "祝賀",
    "画给", "畫給", "画了", "畫了", "送给", "送給", "献给", "獻給",
    "沃玛生日", "沃瑪生日", "birthday", "hbd",
)
KNOWN_BIRTHDAY_AUTHORS = ("六价Mo璃子",)
WIDE_LONG_TEXT_MIN_CHARS = 120
TARGET_NAME = "_warma_"


def _author_name(post):
    return str(post.get("user_name") or post.get("screen_name") or "").strip()


def classify(post, start, end, *, mode="strict"):
    """Classify one in-window post as a birthday candidate.

    ``mode='strict'`` preserves the old explicit-keyword behavior.  ``mode='wide'``
    is used by the one-off collector: it retains every image post in the window,
    every post with a birthday-related signal, and configured known authors.  The
    resulting package is deliberately over-inclusive so the later human review
    can remove unrelated images.
    """
    dt = parse_weibo_time(str(post.get("publish_time") or ""))
    text = str(post.get("raw_content") or post.get("content") or "")
    hits = [word for word in KEYWORDS if word.casefold() in text.casefold()]
    wide_hits = [word for word in WIDE_KEYWORDS if word.casefold() in text.casefold()]
    author = _author_name(post)
    author_hit = author in KNOWN_BIRTHDAY_AUTHORS
    has_images = bool(post.get("original_image_urls") or post.get("attached_image_urls")
                      or post.get("image_count") or post.get("standalone_image_count"))
    long_text = len(text.strip()) >= WIDE_LONG_TEXT_MIN_CHARS
    if dt is None or not start <= dt < end:
        return None
    if mode not in {"strict", "wide"}:
        raise ValueError("birthday candidate mode must be 'strict' or 'wide'")
    if mode == "strict" and not hits:
        return None
    if mode == "wide" and not (wide_hits or author_hit or has_images or long_text):
        return None
    kind = "带图候选" if has_images else "纯文字候选"
    if post.get("has_video") and not has_images:
        kind = "视频帖文字候选（不收录视频）"
    if len(text.strip()) >= 300:
        kind += " / 长文候选"
    signals = []
    if hits:
        signals.append("明确生日关键词")
    elif wide_hits:
        signals.append("宽松生日关键词")
    if has_images:
        signals.append("含图片（待人工确认是否贺图）")
    if author_hit:
        signals.append("已知生贺作者")
    if long_text and not any("长文" in signal for signal in signals):
        signals.append("较长正文（待人工确认是否生贺）")
    return dict(keywords=hits, wide_keywords=wide_hits, signals=signals,
                candidate_mode=mode, kind=kind, decision="pending", note="")


def target_comments(rows):
    # Exact nickname; Markdown emphasis stars are not part of the account name.
    return [copy.deepcopy(c) for c in rows if str(c.get("user_name") or "").strip() == TARGET_NAME]


def target_comment_records(posts):
    """Return the only comments that may leave the birthday review package."""
    records = []
    for post in posts or []:
        comments = target_comments(post.get("top_comments_data") or [])
        if not comments:
            continue
        records.append({
            "post_id": str(post.get("post_id") or ""),
            "user_name": str(post.get("user_name") or ""),
            "publish_time": str(post.get("publish_time") or ""),
            "post_url": str(post.get("post_url") or ""),
            "comments": comments,
        })
    return records


def write_target_comments(bundle, run_dir):
    posts = bundle.get("posts") if isinstance(bundle, dict) else bundle
    records = target_comment_records(posts if isinstance(posts, list) else [])
    payload = {
        "schema_version": 1,
        "target_name": TARGET_NAME,
        "post_count": len(records),
        "comment_count": sum(len(row["comments"]) for row in records),
        "posts": records,
    }
    write_json(Path(run_dir) / "warma_comments.json", payload)
    return payload


def write_json(path, value):
    path = Path(path)
    temp = path.with_suffix(path.suffix + ".tmp")
    temp.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")
    temp.replace(path)


def collect(crawler, config, run_dir, *, refresh=False, candidate_mode="wide"):
    from crawler import download_post_images
    run_dir = Path(run_dir).resolve()
    run_dir.mkdir(parents=True, exist_ok=True)
    topic = parse_super_topic_id(config.super_topic)
    if not topic or not crawler.cookie:
        raise ValueError("请先在原工具保存有效超话链接和 Cookie。")
    root = Path(__file__).resolve().parents[1] / "cache" / "birthday" / config.window_start.strftime("%Y%m%d")
    pipeline = ActivityPipeline(crawler, cache_root=root)
    pipeline.cfg, pipeline.topic_id = config, topic
    pipeline.collection_label = "生贺"
    community = pipeline.community_posts()
    write_json(run_dir / "community.json", community)
    # Hydrate every in-window post BEFORE matching: keywords may be below a collapsed preview.
    pipeline.hydrate(community)
    write_json(run_dir / "community.json", community)
    posts = []
    for post in community:
        sanitize_still_media(post)
        review = classify(post, config.window_start, config.window_end, mode=candidate_mode)
        if review:
            post.update(birthday_special=True, birthday_review=review)
            posts.append(post)
    posts.sort(key=lambda p: (p.get("publish_time", ""), str(p.get("post_id", ""))))
    policy_description = (
        "宽松候选包：明确生日词、图片帖、较长正文以及已知生贺作者均保留，最终以人工审核为准。"
        if candidate_mode == "wide" else
        "严格候选包：只保留明确生日关键词命中的窗口内帖子，最终仍以人工审核为准。"
    )
    bundle = dict(schema_version=1, report_mode="birthday", target_name=TARGET_NAME,
                  candidate_mode=candidate_mode, community_count=len(community),
                  candidate_policy={
                      "description": policy_description,
                      "known_authors": list(KNOWN_BIRTHDAY_AUTHORS),
                      "strict_keywords": list(KEYWORDS),
                      "wide_keywords": list(WIDE_KEYWORDS),
                      "include_all_image_posts": candidate_mode == "wide",
                      "long_text_min_chars": WIDE_LONG_TEXT_MIN_CHARS,
                  },
                  window_start=config.window_start.isoformat(), window_end=config.window_end.isoformat(),
                  timezone="Asia/Shanghai", sources=pipeline.audit, posts=posts,
                  detail_failures=[str(p.get("post_id")) for p in community if p.get("detail_status") != "fetched"],
                  text_failures=[str(p.get("post_id")) for p in community if p.get("full_text_status") == "partial"],
                  status="collecting")
    write_json(run_dir / "birthday_candidates.json", bundle)
    cache = CacheStore(root / topic / "comments")
    check = getattr(crawler, "cancel_checker", None) or (lambda: None)
    progress = getattr(crawler, "stage_progress", None)
    collector = ActivityCommentCollector(crawler, pause_seconds=config.pause_seconds, cancel_checker=check)
    auth_blocked = False
    for index, post in enumerate(posts, 1):
        check()
        crawler._log(f"生贺评论 {index}/{len(posts)}：{post['post_id']}")
        seed = cache.read_json(str(post["post_id"]))
        if not refresh and reusable_activity_cache(seed, int(post.get("comments") or 0)):
            result = seed
        elif auth_blocked:
            result = dict(status="partial", all_comments=[], errors=["登录受限，未继续请求"], auth_blocked=True)
        else:
            result = collector.collect(post, seed=seed)
            cache.write_json(str(post["post_id"]), result)
            auth_blocked = bool(result.get("auth_blocked"))
        post["top_comments_data"] = target_comments(result.get("all_comments") or [])
        post["birthday_comment_audit"] = {k: result.get(k) for k in
            ("status", "errors", "auth_blocked", "current_count", "declared_total", "unresolved_comment_count", "pagination_audit")}
        # Keep others only in the private resumption cache, never in the review/export bundle.
        write_json(run_dir / "birthday_candidates.json", bundle)
        if progress:
            progress("score", index, len(posts), f"生贺评论核对 {index}/{len(posts)}")
    check()
    if progress:
        progress("images", 0, len(posts), "正在归档生贺配图")
    download_post_images(posts, run_dir / "images", crawler.cookie, progress_callback=crawler._log,
                         cancel_checker=check, stage_progress=progress)
    check()
    if progress:
        progress("export", 0, 1, "生成审核页和候选压缩包")
    for post in posts:
        for row in [post, *post.get("top_comments_data", [])]:
            for key in ("image_local_paths", "comment_image_local_paths", "image_local_paths_all"):
                if row.get(key):
                    row[key] = " | ".join(Path(p.strip()).relative_to(run_dir).as_posix()
                                          for p in row[key].split("|") if p.strip())
        for result in post.get("image_download_results", []):
            if result.get("local_path"):
                result["local_path"] = Path(result["local_path"]).relative_to(run_dir).as_posix()
    bundle["image_failures"] = [str(p["post_id"]) for p in posts
        if any(not row.get("ok") for row in p.get("image_download_results", []))]
    bundle["status"] = "needs_review"
    write_json(run_dir / "birthday_candidates.json", bundle)
    write_target_comments(bundle, run_dir)
    write_json(run_dir / "selection_template.json", {"selected_post_ids": []})
    write_review(bundle, run_dir)
    # The year directory may already contain older selections and final editions.
    warnings = []
    crawler._log("正在打包生贺候选和配图")
    archive = export_zip(run_dir, [
        "birthday_candidates.json", "birthday_review.html", "community.json", "images",
        "selection_template.json", "warma_comments.json",
    ], warnings)
    return {**bundle, "zip_path": str(archive or ""), "zip_warnings": warnings}


def write_review(bundle, run_dir):
    def e(value):
        return html.escape(str(value), quote=True)
    cards = []
    for post in bundle["posts"]:
        images = "".join(f'<img loading="lazy" src="{e(p.strip())}">' for p in
                         post.get("image_local_paths", "").split("|") if p.strip())
        comments = "".join(f'<blockquote>@{e(c.get("user_name"))}：{e(c.get("text", ""))}</blockquote>'
                           + "".join(f'<img loading="lazy" src="{e(p.strip())}">' for p in
                             c.get("image_local_paths", "").split("|") if p.strip())
                           for c in target_comments(post.get("top_comments_data", [])))
        review = post.get('birthday_review') or {}
        signals = "、".join(review.get("signals") or []) or "旧版候选记录"
        cards.append(f'''<article><label><input type="checkbox" value="{e(post['post_id'])}">收录</label>
<h2>@{e(post.get('user_name', ''))}</h2><p>{e(post.get('publish_time'))} · {e(review.get('kind', '候选'))}</p>
<p>候选信号：{e(signals)}</p>
<a href="{e(post.get('post_url', ''))}">原帖链接</a><pre>{e(clean_post_text(post.get('content'), post.get('raw_content')))}</pre>{images}{comments}
<p>正文：{e(post.get('full_text_status', post.get('detail_status')))}；评论覆盖：{e(post.get('birthday_comment_audit', {}).get('status'))}</p></article>''')
    audit = {k: v for k, v in bundle.items() if k != "posts"}
    target_payload = write_target_comments(bundle, run_dir)
    statuses = [str((post.get("birthday_comment_audit") or {}).get("status") or "unknown") for post in bundle.get("posts", [])]
    complete_count = statuses.count("complete")
    partial_count = statuses.count("partial")
    mode = str(bundle.get("candidate_mode") or "wide")
    mode_label = "宽松候选包" if mode == "wide" else "严格候选包"
    page = '''<!doctype html><meta charset="utf-8"><title>生贺候选审核</title>
<style>body{max-width:1000px;margin:30px auto;background:#fff6ec;font:18px sans-serif}article{background:white;padding:24px;margin:20px 0}pre{white-space:pre-wrap;font:inherit}img{max-width:100%;display:block;margin:12px 0}button{padding:14px;cursor:pointer}header{position:sticky;top:0;background:#fff6ec;padding:14px}.comment-summary{padding:12px 16px;border-left:4px solid #b47b36;background:#fff1d8;font-size:16px;line-height:1.6}</style>
<header><h1>生贺候选审核</h1><p>本页是 MODE_LABEL：图片是否为贺图、长文是否为生贺仍需人工判断。未勾选的帖子不会导出。</p>
<p class="comment-summary">只保留精确昵称 <b>_warma_</b> 的翻牌评论：已找到 <b>COMMENT_COUNT</b> 条，分布于 <b>POST_COUNT</b> 个帖子。其他评论不进入审核包或最终长图。评论采集状态：完整 COMPLETE 条，部分缺口 PARTIAL 条。<a href="warma_comments.json" target="_blank">查看目标评论 JSON</a></p>
<button onclick="save()">下载入选清单 selection.json</button></header>'''
    page = page.replace("MODE_LABEL", html.escape(mode_label))
    page = page.replace("COMMENT_COUNT", str(target_payload["comment_count"])).replace("POST_COUNT", str(target_payload["post_count"]))
    page = page.replace("COMPLETE", str(complete_count)).replace("PARTIAL", str(partial_count))
    page += '<details><summary>采集范围与缺口</summary><pre>' + e(json.dumps(audit, ensure_ascii=False, indent=2)) + '</pre></details>'
    page += "".join(cards)
    page += '''<script>function save(){const ids=Array.from(document.querySelectorAll('input:checked')).map(x=>x.value);const blob=new Blob([JSON.stringify({selected_post_ids:ids},null,2)],{type:'application/json'});const a=document.createElement('a');a.href=URL.createObjectURL(blob);a.download='selection.json';a.click();setTimeout(()=>URL.revokeObjectURL(a.href),1000);}</script>'''
    (Path(run_dir) / "birthday_review.html").write_text(page, encoding="utf-8")


def selected_posts(bundle, selection):
    ids = selection.get("selected_post_ids")
    if not isinstance(ids, list) or not ids:
        raise ValueError("入选清单为空；审核后填写 selected_post_ids，再生成长图。")
    ids = list(dict.fromkeys(str(i) for i in ids))
    by_id = {str(p["post_id"]): p for p in bundle["posts"]}
    if set(ids) - by_id.keys():
        raise ValueError("入选清单包含不属于此复核包的帖子ID。")
    posts = [copy.deepcopy(by_id[i]) for i in ids]
    for post in posts:
        post["content"] = clean_post_text(post.get("content"), post.get("raw_content"))
        post["birthday_special"] = True
        post["top_comments_data"] = target_comments(post.get("top_comments_data") or [])
        sanitize_still_media(post)
    return posts


def export_selected(run_dir, selection, *, render_jpg=True):
    from export.context import ExportContext
    from export.image_report.exporter import export_image_report
    run_dir = Path(run_dir).resolve()
    bundle = json.loads((run_dir / "birthday_candidates.json").read_text(encoding="utf-8"))
    posts = selected_posts(bundle, selection)
    # Every export gets its own folder so old pages cannot masquerade as new selections.
    target = run_dir / ("final_" + datetime.now().strftime("%Y%m%d_%H%M%S_%f"))
    target.mkdir()
    ctx = ExportContext(run_dir, posts, posts, {"report_mode": "birthday"}, {})
    result = export_image_report(ctx, output_dir=target, config=dict(title="🎂 Warma超话生贺特辑 🎂", issue="生贺特辑",
        date_range=f"{bundle['window_start'][:10]} 00:00 至 {bundle['window_end'][:10]} 00:00（截止不含，北京时间）",
        render_jpg=render_jpg))
    body = (
        "🎂 Warma超话生贺特辑 🎂\n"
        "这次的生贺特辑会按照发帖时间先后整理，分成四期和大家见面～\n"
        "每一期都收录一段温柔的生日祝福，愿这些心意被好好看见，也祝Warma生日快乐呀！🎂✨\n\n"
        "本期收录作者与原帖链接：\n\n"
    )
    body += "\n".join(f"@{p.get('user_name', '')} {p.get('post_url', '')}" for p in posts)
    (target / "weibo_body.txt").write_text(body + "\n", encoding="utf-8")
    write_json(target / "selection.json", selection)
    write_target_comments({"posts": posts}, target)
    result.zip_path = export_zip(target, [
        result.preview.name, result.metadata.name, *(page.name for page in result.pages),
        "weibo_body.txt", "selection.json", "warma_comments.json",
    ], result.warnings, birthday_images=run_dir / "images")
    return result
