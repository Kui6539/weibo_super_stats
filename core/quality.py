"""Small, non-identifying summaries for the review screen and report manifest."""

from __future__ import annotations


def has_comment_414(post):
    return "HTTP 414" in str(post.get("comment_analysis_error") or "") or (
        "HTTP 414" in str(post.get("comment_errors") or "")
    )


def integrity(posts, images=None):
    rows = [p for p in posts if int(p.get("comments") or 0) > 0]
    missing = partial = captured = declared = 0
    for p in rows:
        count = len(p.get("all_comments_data") or [])
        expected = int(p["comments"])
        declared += expected
        captured += count
        if not count:
            missing += 1
        elif p.get("comment_status") != "complete" or p.get("unresolved_comment_count") or count < expected:
            partial += 1
    return {
        "total": len(posts),
        "text_partial": sum(p.get("full_text_status") == "partial" for p in posts),
        "comment_posts": len(rows),
        "comment_missing": missing,
        "comment_partial": partial,
        "comment_http_414": sum(has_comment_414(p) for p in rows),
        "captured": captured,
        "declared": declared,
        "image_failed": int(images.get("failed_count", len(images.get("failed", [])))) if images else None,
        "image_saved": int(images.get("success_count", len(images.get("success", [])))) if images else None,
    }
