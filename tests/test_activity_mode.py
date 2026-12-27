from __future__ import annotations

import tempfile
import unittest
import csv
from datetime import datetime
from pathlib import Path

from core.config import build_crawl_config, normalize_report_mode, validate_config_payload
from export.activity_exporter import export_activity_package
from modules.activity_rules import (
    ACTIVITY_END,
    ACTIVITY_START,
    ACTIVITY_TAGS,
    apply_activity_scores,
    extract_super_topic_level,
)
from modules.weibo_search import activity_search_params, parse_search_posts, search_page_has_no_results


class ActivityModeTests(unittest.TestCase):
    def payload(self) -> dict:
        return {
            "super_topic": "https://weibo.com/p/100808abc123/super_index",
            "cookie": "SUB=test",
            "report_mode": "activity",
            "max_pages": "80",
            "topic_comment_factor": "9",
            "likes_weight": "9",
            "comment_weight": "9",
            "author_reply_weight": "9",
            "repost_weight": "9",
            "pause_seconds": "0",
            "output_dir": "output",
        }

    def test_activity_config_is_fixed_to_announcement(self) -> None:
        cfg, _ = build_crawl_config(self.payload())
        self.assertEqual(normalize_report_mode("activity"), "activity")
        self.assertEqual(cfg.window_start, ACTIVITY_START)
        self.assertEqual(cfg.window_end, ACTIVITY_END)
        self.assertEqual(cfg.max_pages, 0)
        self.assertEqual(cfg.activity_tags, ACTIVITY_TAGS)
        self.assertEqual(cfg.comment_page_limit, 0)
        self.assertEqual((cfg.likes_weight, cfg.comment_weight, cfg.author_reply_weight, cfg.repost_weight), (0.3, 0.5, 0.2, 0.1))
        checks = {item["id"]: item for item in validate_config_payload(self.payload())}
        self.assertEqual(checks["activity_period"]["status"], "ok")
        self.assertEqual(checks["max_pages"]["status"], "ok")

    def test_nonlinear_ensemble_preserves_official_score_and_only_gently_lifts_recent_posts(self) -> None:
        posts = [
            {"author_id": "1", "base_score": 100, "publish_time": "2026-07-12 12:00"},
            {"author_id": "2", "base_score": 100, "publish_time": "2026-09-10 12:00"},
        ]
        apply_activity_scores(posts)
        old, recent = posts
        self.assertEqual(old["official_score"], 100)
        self.assertAlmostEqual(old["activity_score"], 100, delta=0.2)
        self.assertGreater(recent["activity_score"], old["activity_score"])
        self.assertLessEqual(recent["activity_score"], 122.75)

    def test_same_author_keeps_all_entries_but_marks_one_official_best(self) -> None:
        posts = [
            {"post_id": "a", "author_id": "1", "base_score": 10, "publish_time": "2026-08-01 00:00"},
            {"post_id": "b", "author_id": "1", "base_score": 20, "publish_time": "2026-08-02 00:00"},
        ]
        apply_activity_scores(posts)
        self.assertEqual(len(posts), 2)
        self.assertFalse(posts[0]["author_official_best"])
        self.assertTrue(posts[1]["author_official_best"])
        self.assertEqual(posts[0]["author_entry_count"], 2)

    def test_extracts_topic_specific_level_only(self) -> None:
        level, source = extract_super_topic_level(
            {
                "cardid": "topic_100808abc123_lv8",
                "retweeted_status": {"cardid": "topic_100808other_lv13"},
            },
            "100808abc123",
        )
        self.assertEqual(level, 8)
        self.assertIn("cardid", source)

    def test_search_parser_keeps_exact_tag_and_search_source(self) -> None:
        tag = ACTIVITY_TAGS[0]
        html = f"""
        <div id="pl_feedlist_index">
          <div class="card-wrap" action-type="feed_list_item" mid="123">
            <a class="name" nick-name="作者" href="//weibo.com/10001">作者</a>
            <p class="txt" node-type="feed_list_content">作品 <a>#{tag}#</a></p>
            <div class="from"><a href="//weibo.com/10001/AbCd">08月01日 12:30</a></div>
            <div class="media-piclist"><img src="https://wx1.sinaimg.cn/orj360/test.jpg" /></div>
            <a action-type="feed_list_forward">转发 2</a>
            <a action-type="feed_list_comment">评论 3</a>
            <a action-type="feed_list_like">赞 4</a>
          </div>
        </div>
        """
        rows = parse_search_posts(html, expected_tag=tag)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["author_id"], "10001")
        self.assertEqual(rows[0]["mblogid"], "AbCd")
        self.assertEqual(rows[0]["activity_zone"], "二创区")
        self.assertEqual(rows[0]["crawl_sources"], ["tag_search"])
        self.assertEqual((rows[0]["likes"], rows[0]["comments"], rows[0]["reposts"]), (4, 3, 2))
        self.assertEqual(rows[0]["image_count"], 1)
        self.assertEqual(parse_search_posts(html, expected_tag=ACTIVITY_TAGS[1]), [])
        self.assertTrue(search_page_has_no_results('<div class="card-no-result"></div>'))

    def test_search_params_use_half_open_activity_deadline(self) -> None:
        params = activity_search_params(ACTIVITY_TAGS[0], ACTIVITY_START, ACTIVITY_END, 2)
        self.assertEqual(params["timescope"], "custom:2026-07-11-0:2026-09-11-0")
        self.assertEqual(params["scope"], "ori")
        self.assertEqual(params["page"], "2")

    def test_activity_export_contains_all_review_sheets_and_files(self) -> None:
        posts = [
            {
                "post_id": "1",
                "author_id": "11",
                "user_name": "作者",
                "base_score": 5,
                "publish_time": "2026-08-01 12:00",
                "activity_tags": [ACTIVITY_TAGS[0]],
                "activity_zone": "二创区",
                "crawl_sources": ["tag_search"],
                "likes": 10,
                "comments": 1,
                "non_author_comments": 1,
                "author_replies": 0,
                "reposts": 0,
                "all_comments_data": [{"comment_id": "c1", "user_name": "评委", "text": "好", "like_counts": 1}],
            }
        ]
        apply_activity_scores(posts)
        with tempfile.TemporaryDirectory() as tmp:
            files = export_activity_package(posts, Path(tmp), leaderboards={"all_stats": []})
            self.assertTrue(all(path.exists() for path in files.values()))
            from openpyxl import load_workbook

            workbook = load_workbook(files["activity_review"], read_only=True)
            try:
                self.assertEqual(workbook.sheetnames, ["活动总览", "二创区作品", "二创区作者榜", "非二创区作品", "非二创区作者榜", "评论数量榜", "参赛帖复核", "全部评论", "评论覆盖核对", "资格待复核", "抓取来源核对", "规则与口径"])
                self.assertEqual(workbook["活动总览"]["A2"].value, "2026 暑期活动总览")
                self.assertEqual(workbook["活动总览"]["B5"].value, 1)
            finally:
                workbook.close()

    def test_activity_export_presents_divisions_and_comment_count_first(self) -> None:
        posts = [
            {"post_id": "p1", "activity_zone": "二创区", "activity_rank": 1,
             "user_name": "二创作者", "official_score": 8, "activity_score": 8.5,
             "all_comments_data": [{"comment_id": "c1", "user_id": "u1", "user_name": "评论甲", "text": "认真评论"}]},
            {"post_id": "p2", "activity_zone": "非二创区", "activity_rank": 1,
             "user_name": "普通作者", "official_score": 6, "activity_score": 6.5,
             "all_comments_data": [{"comment_id": "c2", "user_id": "u1", "user_name": "评论甲", "text": "另一条"}]},
        ]
        from modules.activity_stats import build_activity_comment_leaderboards
        boards = build_activity_comment_leaderboards(posts)
        with tempfile.TemporaryDirectory() as tmp:
            files = export_activity_package(posts, Path(tmp), leaderboards=boards,
                                            comment_posts=posts, audit={"coverage": {"partial_comment_posts": 0}})
            with files["activity_fanwork_csv"].open(encoding="utf-8-sig", newline="") as handle:
                self.assertEqual([row["作者昵称"] for row in csv.DictReader(handle)], ["二创作者"])
            with files["activity_nonfanwork_csv"].open(encoding="utf-8-sig", newline="") as handle:
                self.assertEqual([row["作者昵称"] for row in csv.DictReader(handle)], ["普通作者"])
            with files["activity_commenter_csv"].open(encoding="utf-8-sig", newline="") as handle:
                commenter = list(csv.DictReader(handle))[0]
                self.assertEqual(commenter["评论者昵称"], "评论甲")
                self.assertEqual(commenter["实抓评论总数"], "2")
            html = files["activity_html"].read_text(encoding="utf-8")
            self.assertLess(html.index('id="fanwork"'), html.index('id="nonfanwork"'))
            self.assertLess(html.index('id="commenters"'), html.index('id="entries"'))
            self.assertIn("评论数量榜", html)
            self.assertIn("作者榜（每位作者本区只取综合分最高帖", html)
            from openpyxl import load_workbook
            book = load_workbook(files["activity_review"], read_only=True)
            try:
                self.assertEqual(book["活动总览"]["B5"].value, 1)
                self.assertEqual(book["活动总览"]["D5"].value, 1)
                self.assertEqual(book["评论数量榜"]["E2"].value, 2)
            finally:
                book.close()


if __name__ == "__main__":
    unittest.main()
