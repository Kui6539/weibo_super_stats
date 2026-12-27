"""Exhaustive, independently cached comment collection for activity audits."""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any
import time

ACTIVITY_COMMENT_SCHEMA = 5


def reusable_activity_cache(data: Any, expected: int, now: datetime | None = None) -> bool:
    if not isinstance(data, dict) or data.get("activity_schema") != ACTIVITY_COMMENT_SCHEMA:
        return False
    if data.get("status") != "complete" or int(data.get("declared_total") or 0) != expected:
        return False
    try:
        fetched = datetime.fromisoformat(data["fetched_at"])
    except (KeyError, TypeError, ValueError):
        return False
    return timedelta(0) <= (now or datetime.now()) - fetched < timedelta(hours=12)


def author_reply_rounds(comments: list[dict], author_id: str) -> int:
    """Consecutive author replies count once, until a reader replies to one."""
    threads: dict[str, list[dict]] = {}
    for row in comments:
        if row.get("is_reply") and row.get("root_id"):
            threads.setdefault(str(row["root_id"]), []).append(row)
    total = 0
    for rows in threads.values():
        # Weibo numeric IDs are chronological even when API timestamps are absent.
        rows.sort(key=lambda r: (int(r["comment_id"]) if str(r.get("comment_id", "")).isdigit() else 0,
                                 str(r.get("created_at") or "")))
        eligible = True
        author_comments: set[str] = set()
        rounds = 0
        for row in rows:
            if str(row.get("user_id") or "") == str(author_id):
                if eligible:
                    rounds += 1
                    eligible = False
                author_comments.add(str(row.get("comment_id") or ""))
            elif str(row.get("reply_to_comment_id") or "") in author_comments or (
                author_id and str(row.get("reply_to_user_id") or "") == str(author_id)
            ):
                eligible = True
        total += min(3, rounds)
    return total


class ActivityCommentCollector:
    def __init__(self, crawler, *, pause_seconds: float = 0, cancel_checker=None):
        self.crawler = crawler
        self.pause = max(0, pause_seconds)
        self.check = cancel_checker or (lambda: None)

    def collect(self, post: dict, seed: dict | None = None) -> dict:
        from crawler import _comment_candidate_from_api, _comment_fallback_identity, CommentAuthError

        post_id = str(post.get("post_id") or "")
        author_id = str(post.get("author_id") or "")
        expected = max(0, int(post.get("comments") or 0))
        session = self.crawler._new_session()
        rows: dict[str, dict] = {}
        roots: dict[str, int] = {}
        audit: list[dict] = []
        errors: list[str] = []
        current_ids: set[str] = set()
        blocked = False

        def add(raw: dict, source: str, root_id: str = "", normalized: bool = False):
            row = dict(raw) if normalized else _comment_candidate_from_api(raw)
            cid = str(row.get("comment_id") or raw.get("idstr") or raw.get("id") or "")
            raw_root = str(raw.get("rootid") or raw.get("root_id") or root_id or "")
            is_reply = bool(root_id or raw.get("is_reply") or (raw_root and raw_root != cid))
            row.update(comment_id=cid, root_id=raw_root if is_reply else "", is_reply=is_reply)
            reply = raw.get("reply_comment") if isinstance(raw.get("reply_comment"), dict) else {}
            reply_user = reply.get("user") if isinstance(reply.get("user"), dict) else {}
            row["reply_to_comment_id"] = str(raw.get("reply_to_comment_id") or reply.get("idstr") or reply.get("id") or raw.get("reply_id") or "")
            row["reply_to_user_id"] = str(raw.get("reply_to_user_id") or reply_user.get("idstr") or reply_user.get("id") or "")
            key = cid or _comment_fallback_identity(row, row["root_id"])
            if not key:
                return
            existing = rows.get(key, {})
            row["sources"] = list(dict.fromkeys([*existing.get("sources", []), source]))
            if existing.get("is_reply") and not row["is_reply"]:
                row.update(is_reply=True, root_id=existing["root_id"])
            for field in ("reply_to_comment_id", "reply_to_user_id"):
                row[field] = row[field] or existing.get(field, "")
            if len(str(existing.get("text") or "")) > len(str(row.get("text") or "")):
                row["text"] = existing["text"]
            rows[key] = row
            if source != "previous_capture":
                current_ids.add(key)
            if not is_reply:
                nested = raw.get("comments") or raw.get("comment_list") or []
                nested = nested if isinstance(nested, list) else []
                roots[cid] = max(roots.get(cid, 0), int(raw.get("total_number") or raw.get("total") or 0), len(nested))
                for child in nested:
                    if isinstance(child, dict):
                        add(child, source, cid)

        for old in (seed or {}).get("all_comments", []):
            if isinstance(old, dict):
                add(old, "previous_capture", normalized=True)

        def desktop(object_id: str, flow: str, reply: bool = False):
            nonlocal blocked, expected
            cursor = "0"
            visited: set[str] = set()
            page = 0
            label = f"desktop_{'replies' if reply else 'comments'}:{flow or 'default'}"
            while not blocked:
                self.check()
                page += 1
                try:
                    payload, error = self.crawler._fetch_comment_page_for_flow(
                        session, object_id, author_id, cursor, flow,
                        str(post.get("post_url") or f"https://weibo.com/detail/{post_id}"), reply,
                    )
                except CommentAuthError:
                    blocked = True
                    payload, error = None, "评论登录态失效或访问受限"
                if not payload:
                    errors.append(f"{label}/{object_id}: {error}")
                    audit.append(dict(source=label, object_id=object_id, pages=page, stop="request_failed"))
                    return
                data = payload.get("data")
                data = data if isinstance(data, list) else []
                if not reply:
                    expected = max(expected, int(payload.get("total_number") or 0))
                for row in data:
                    if isinstance(row, dict):
                        add(row, label, object_id if reply else "")
                nxt = str(payload.get("max_id_str") or payload.get("max_id") or "0")
                if nxt in {"0", "-1"}:
                    audit.append(dict(source=label, object_id=object_id, pages=page, stop="cursor_exhausted"))
                    return
                # Empty/duplicate pages can still carry a valid *advancing* cursor.
                if nxt == cursor or nxt in visited:
                    errors.append(f"{label}/{object_id}: 翻页游标循环")
                    audit.append(dict(source=label, object_id=object_id, pages=page, stop="cursor_loop"))
                    return
                visited.add(cursor)
                cursor = nxt
                time.sleep(self.pause)

        def mobile(reply_root: str = ""):
            nonlocal expected
            cursor, cursor_type = "0", "0"
            visited: set[tuple[str, str]] = set()
            label = "mobile_replies" if reply_root else "mobile_comments"
            endpoint = "https://m.weibo.cn/comments/hotFlowChild" if reply_root else "https://m.weibo.cn/comments/hotflow"
            page = 0
            while True:
                self.check()
                page += 1
                params = {"max_id": cursor, "max_id_type": cursor_type}
                params.update({"cid": reply_root} if reply_root else {"id": post_id, "mid": post_id})
                try:
                    response = self.crawler._request_with_retries(
                        session, endpoint, params=params, timeout=20, max_attempts=3,
                        headers={"Referer": f"https://m.weibo.cn/detail/{post_id}"}, retry_label=label,
                    )
                    response.raise_for_status()
                    payload = response.json()
                    if int(payload.get("ok") or 0) != 1:
                        raise ValueError(f"ok={payload.get('ok')}")
                    body = payload.get("data")
                    body = body if isinstance(body, dict) else payload
                    data = body.get("data")
                    data = data if isinstance(data, list) else []
                    if not reply_root:
                        expected = max(expected, int(body.get("total_number") or 0))
                    for row in data:
                        if isinstance(row, dict):
                            add(row, label, reply_root)
                    nxt, nxt_type = str(body.get("max_id") or "0"), str(body.get("max_id_type") or "0")
                except Exception as err:
                    from core.errors import JobCancelled
                    if isinstance(err, JobCancelled):
                        raise
                    errors.append(f"{label}/{reply_root or post_id}: {type(err).__name__}")
                    audit.append(dict(source=label, object_id=reply_root or post_id, pages=page, stop="request_failed"))
                    return
                if nxt in {"0", "-1"}:
                    audit.append(dict(source=label, object_id=reply_root or post_id, pages=page, stop="cursor_exhausted"))
                    return
                if (nxt, nxt_type) in visited or (nxt, nxt_type) == (cursor, cursor_type):
                    errors.append(f"{label}/{reply_root or post_id}: 翻页游标循环")
                    audit.append(dict(source=label, object_id=reply_root or post_id, pages=page, stop="cursor_loop"))
                    return
                visited.add((cursor, cursor_type))
                cursor, cursor_type = nxt, nxt_type
                time.sleep(self.pause)

        def missing_roots():
            counts: dict[str, int] = {}
            for key in current_ids:
                row = rows[key]
                if row.get("is_reply"):
                    rid = str(row.get("root_id") or "")
                    counts[rid] = counts.get(rid, 0) + 1
            return {rid: count - counts.get(rid, 0) for rid, count in roots.items() if count > counts.get(rid, 0)}

        try:
            # Do not derive page counts from the displayed total or assume 20 per page.
            desktop(post_id, "1")
            # Most posts are complete in the chronological stream alone. Do
            # not request an identical hot stream for every post by default.
            # Competition entries and heavily discussed posts still receive a
            # second flow cross-check because their rank is more sensitive.
            crosscheck = bool(post.get("activity_tags")) or expected >= 50
            if not blocked and (crosscheck or len(current_ids) < expected or missing_roots() or errors):
                for root_id in list(missing_roots()):
                    desktop(root_id, "", reply=True)
            if not blocked and (crosscheck or len(current_ids) < expected or missing_roots() or errors):
                desktop(post_id, "0")
                for root_id in list(missing_roots()):
                    desktop(root_id, "", reply=True)
            if not blocked and (len(current_ids) < expected or missing_roots()):
                desktop(post_id, "")
                if not blocked:
                    mobile()
                    for root_id in list(missing_roots()):
                        mobile(root_id)
        finally:
            session.close()

        all_rows = list(rows.values())
        for key, row in rows.items():
            row["current_capture"] = key in current_ids
        missing = max(0, expected - len(current_ids))
        gaps = missing_roots()
        status = "complete" if not missing and not gaps and not errors and not blocked else "partial"
        current_rows = [rows[key] for key in current_ids]
        non_author = sum(1 for row in current_rows if row.get("user_id") and str(row["user_id"]) != author_id)
        return {
            "activity_schema": ACTIVITY_COMMENT_SCHEMA,
            "fetched_at": datetime.now().isoformat(timespec="seconds"),
            "declared_total": expected, "captured_count": len(all_rows), "current_count": len(current_ids),
            "historical_only_count": len(rows) - len(current_ids),
            "coverage": min(1, len(current_ids) / expected) if expected else 1,
            "unresolved_comment_count": max(missing, sum(gaps.values())),
            "declared_comment_gap": missing, "missing_reply_roots": gaps,
            "non_author_comments": non_author, "author_replies": author_reply_rounds(current_rows, author_id),
            "unknown_user_count": sum(not row.get("user_id") for row in current_rows),
            "all_comments": all_rows,
            "top_comments": sorted(current_rows, key=lambda row: int(row.get("like_counts") or 0), reverse=True)[:3],
            "status": status, "errors": errors, "pagination_audit": audit, "auth_blocked": blocked,
        }
