from __future__ import annotations

import json
import unittest
from pathlib import Path

from modules.comments.ranking import build_comment_count_ranking, build_comment_leaderboards, build_comment_quality_ranking


FIXTURE_DIR = Path(__file__).parent / "fixtures"


class CommentsRankingTests(unittest.TestCase):
    def test_rankings_exclude_post_author_replies(self) -> None:
        posts = [
            {
                "post_id": "p1",
                "author_id": "author",
                "user_name": "楼主",
                "all_comments_data": [
                    {"user_id": "author", "user_name": "楼主", "text": "谢谢", "like_counts": 99},
                    {"user_id": "reader", "user_name": "读者", "text": "好", "like_counts": 1},
                ],
                "top_comments_data": [
                    {"user_id": "author", "user_name": "楼主", "text": "谢谢", "like_counts": 99},
                    {"user_id": "reader", "user_name": "读者", "text": "好", "like_counts": 1},
                ],
            }
        ]
        board = build_comment_leaderboards(posts, top_n=3)
        self.assertEqual([row["user_id"] for row in board["all_stats"]], ["reader"])

    def test_build_comment_rankings_from_fixture(self) -> None:
        posts = json.loads((FIXTURE_DIR / "sample_posts_scored.json").read_text(encoding="utf-8"))
        count_rows = build_comment_count_ranking(posts)
        quality_rows = build_comment_quality_ranking(posts)
        self.assertEqual(count_rows[0]["user_name"], "评论者A")
        self.assertGreaterEqual(quality_rows[0]["quality_score"], 0)
        boards = build_comment_leaderboards(posts)
        self.assertIn("comment_count_top3", boards)
        self.assertIn("comment_quality_top3", boards)

    def test_empty_posts(self) -> None:
        self.assertEqual(build_comment_leaderboards([])["comment_count_top3"], [])

    def test_rankings_exclude_warma_account(self) -> None:
        posts = [
            {
                "post_id": "1",
                "all_comments_data": [
                    {"user_name": "_warma_", "like_counts": 999},
                    {"user_name": "_warma_", "like_counts": 999},
                    {"user_name": "普通用户", "like_counts": 1},
                ],
                "top_comments_data": [
                    {"user_name": "_warma_", "like_counts": 999},
                    {"user_name": "普通用户", "like_counts": 1},
                ],
            }
        ]

        boards = build_comment_leaderboards(posts)

        self.assertEqual(boards["comment_count_top3"][0]["user_name"], "普通用户")
        self.assertEqual(boards["comment_quality_top3"][0]["user_name"], "普通用户")
        self.assertNotIn("_warma_", [item["user_name"] for item in boards["all_stats"]])

    def test_rankings_use_user_id_across_display_name_changes(self) -> None:
        posts = [
            {
                "post_id": "1",
                "all_comments_data": [
                    {"user_id": "42", "user_name": "旧昵称", "like_counts": 1},
                    {"user_id": "42", "user_name": "新昵称", "like_counts": 2},
                ],
                "top_comments_data": [],
            }
        ]

        board = build_comment_leaderboards(posts, top_n=3)

        self.assertEqual(len(board["all_stats"]), 1)
        self.assertEqual(board["all_stats"][0]["comment_count"], 2)
        self.assertEqual(board["all_stats"][0]["user_name"], "新昵称")


if __name__ == "__main__":
    unittest.main()
