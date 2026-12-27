from __future__ import annotations

import unittest
from datetime import datetime

from modules.crawler_scoring import (
    MONTHLY_TIME_WEIGHT_STRENGTH,
    WEEKLY_TIME_WEIGHT_MAX_STRENGTH,
    ScoreDetail,
    calculate_score,
    prepare_score_config,
    calculate_time_weight,
)


class ScoringTests(unittest.TestCase):
    def test_basic_score_detail(self) -> None:
        detail = calculate_score(
            {"likes": 10, "comments": 8, "author_replies": 3, "reposts": 2, "publish_dt": datetime(2026, 5, 1)},
            {"topic_comment_factor": 1.0, "window_end": datetime(2026, 5, 8)},
        )
        self.assertIsInstance(detail, ScoreDetail)
        self.assertGreater(detail.final_score, 0)
        self.assertEqual(set(detail.to_dict()), {
            "likes_score",
            "non_author_comment_score",
            "author_reply_score",
            "repost_score",
            "base_score",
            "time_weight",
            "final_score",
        })

    def test_topic_comment_factor_floor(self) -> None:
        low = calculate_score({"comments": 10}, {"topic_comment_factor": 0.1})
        floor = calculate_score({"comments": 10}, {"topic_comment_factor": 0.5})
        self.assertEqual(low.non_author_comment_score, floor.non_author_comment_score)

    def test_prepared_score_config_matches_raw_config(self) -> None:
        post = {
            "likes": 12,
            "comments": 5,
            "author_replies": 2,
            "reposts": 3,
            "publish_dt": datetime(2026, 5, 3, 12, 0),
        }
        config = {
            "topic_comment_factor": 1.2,
            "likes_weight": 0.3,
            "comment_weight": 0.5,
            "author_reply_weight": 0.2,
            "repost_weight": 0.1,
            "window_end": datetime(2026, 5, 8, 12, 0),
        }
        self.assertEqual(
            calculate_score(post, prepare_score_config(config)).to_dict(),
            calculate_score(post, config).to_dict(),
        )

    def test_monthly_time_weight_spans_the_full_month_gently(self) -> None:
        start = datetime(2026, 7, 1)
        end = datetime(2026, 8, 1)

        oldest = calculate_time_weight(start, end, start, strength=MONTHLY_TIME_WEIGHT_STRENGTH)
        middle = calculate_time_weight(
            datetime(2026, 7, 16, 12),
            end,
            start,
            strength=MONTHLY_TIME_WEIGHT_STRENGTH,
        )
        newest = calculate_time_weight(end, end, start, strength=MONTHLY_TIME_WEIGHT_STRENGTH)

        self.assertAlmostEqual(oldest, 0.98, places=2)
        self.assertAlmostEqual(middle, 1.01, places=2)
        self.assertAlmostEqual(newest, 1.04, places=2)
        self.assertLess(newest / oldest, 1.07)

    def test_monthly_score_keeps_engagement_as_the_main_factor(self) -> None:
        config = {
            "report_mode": "monthly",
            "window_start": datetime(2026, 7, 1),
            "window_end": datetime(2026, 8, 1),
        }
        older_high_engagement = calculate_score(
            {"likes": 108, "publish_dt": datetime(2026, 7, 1)},
            config,
        )
        newer_low_engagement = calculate_score(
            {"likes": 100, "publish_dt": datetime(2026, 7, 31, 23, 59)},
            config,
        )

        self.assertGreater(older_high_engagement.final_score, newer_low_engagement.final_score)

    def test_weekly_time_weight_is_bounded_gently(self) -> None:
        start = datetime(2026, 7, 1)
        end = datetime(2026, 7, 8)

        oldest = calculate_time_weight(start, end, start, strength=WEEKLY_TIME_WEIGHT_MAX_STRENGTH)
        newest = calculate_time_weight(end, end, start, strength=WEEKLY_TIME_WEIGHT_MAX_STRENGTH)

        self.assertGreaterEqual(oldest, 0.90)
        self.assertLessEqual(newest, 1.10)
        self.assertLess(newest / oldest, 1.20)


if __name__ == "__main__":
    unittest.main()
