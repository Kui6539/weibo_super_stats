from __future__ import annotations

import unittest

from modules.crawler_filters import should_exclude_post


class FilterTests(unittest.TestCase):
    def test_video_post_filtered(self) -> None:
        excluded, reason = should_exclude_post({"has_video": True, "content": "普通内容"})
        self.assertTrue(excluded)
        self.assertEqual(reason, "视频帖")

    def test_summary_post_filtered(self) -> None:
        excluded, reason = should_exclude_post({"content": "本周精选内容汇总"})
        self.assertTrue(excluded)
        self.assertEqual(reason, "汇总帖")

    def test_navigation_post_filtered(self) -> None:
        excluded, reason = should_exclude_post({"content": "作品导航索引"})
        self.assertTrue(excluded)
        self.assertEqual(reason, "导航帖")

    def test_normal_image_post_not_filtered(self) -> None:
        excluded, reason = should_exclude_post({"content": "今天画了一张图", "original_image_urls": "https://example/a.jpg"})
        self.assertFalse(excluded)
        self.assertEqual(reason, "")

    def test_original_collections_and_article_links_are_not_roundups(self):
        for text in ("我绘制了一个漫画合集，生日快乐！", "这次整理了自己的草稿", "我的生贺长文 网页链接",
                     "看完周报后画了这张图", "给角色画了导航员制服", "今年画作汇总"):
            with self.subTest(text=text):
                self.assertFalse(should_exclude_post({"content": text})[0])

    def test_mixed_post_keeps_pictures_but_video_cover_does_not(self):
        self.assertFalse(should_exclude_post(dict(has_video=True, standalone_image_count=2, image_count=4))[0])
        self.assertTrue(should_exclude_post(dict(has_video=True, standalone_image_count=0, image_count=1))[0])

    def test_candidate_audit_distinguishes_rank_from_exclusion(self):
        from export.report_helpers import build_candidate_audit, select_weekly_posts
        posts = [dict(post_id="1", content="原创漫画合集", score=100),
                 dict(post_id="2", has_video=True, standalone_image_count=0, score=99),
                 dict(post_id="3", content="原创图", score=98)]
        audit = build_candidate_audit(posts, 1)
        self.assertEqual([p["post_id"] for p in select_weekly_posts(posts, 1)], ["1"])
        self.assertTrue(audit[0]["candidate"])
        self.assertEqual(audit[1]["reason"], "视频帖")
        self.assertIn("合格", audit[2]["reason"])


if __name__ == "__main__":
    unittest.main()

