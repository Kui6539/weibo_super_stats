from __future__ import annotations

import unittest

from modules.post_normalizer import deduplicate_posts, ensure_post_fields, normalize_post_dict, serialize_post_for_frontend


class PostNormalizerTests(unittest.TestCase):
    def test_distinct_ids_with_same_preview_survive(self):
        shared = dict(user_name="作者", publish_time="2026-10-26 00:00", content="相同的长文预览" * 40)
        self.assertEqual(len(deduplicate_posts([dict(shared, post_id="1"), dict(shared, post_id="2")])), 2)

    def test_base62_ids_are_case_sensitive(self):
        self.assertEqual(len(deduplicate_posts([dict(mblogid="AbC"), dict(mblogid="abc")])), 2)

    def test_ensure_post_fields(self) -> None:
        post = ensure_post_fields({"post_id": "1", "likes": "2"})
        self.assertEqual(post["likes"], 2)
        self.assertIn("score_detail", post)

    def test_normalize_post_dict(self) -> None:
        post = normalize_post_dict({"content": " a \n b ", "user_name": "  user  "})
        self.assertEqual(post["content"], "a b")
        self.assertEqual(post["user_name"], "user")

    def test_serialize_frontend_keeps_score_detail(self) -> None:
        row = serialize_post_for_frontend(
            {"post_id": "1", "content": "正文", "score": 1.234, "score_detail": {"base_score": 1}},
            index=2,
        )
        self.assertEqual(row["rank"], 3)
        self.assertEqual(row["score_detail"]["base_score"], 1)

    def test_deduplicate_posts_uses_url_and_content_fingerprint(self) -> None:
        posts = [
            {
                "post_id": "1001",
                "mblogid": "Rabc",
                "post_url": "https://weibo.com/42/Rabc",
                "user_name": "作者",
                "publish_time": "2026-05-25 12:00",
                "content": "这是一条正文较长的同一条帖子，用于测试内容指纹去重",
            },
            {
                "post_id": "DIFFERENT",
                "post_url": "https://weibo.com/42/Rabc?from=page",
                "user_name": "作者",
                "publish_time": "2026-05-25 12:00",
                "content": "这是一条正文较长的同一条帖子，用于测试内容指纹去重",
            },
            {
                "post_id": "1002",
                "post_url": "https://weibo.com/42/Rdef",
                "user_name": "作者",
                "publish_time": "2026-05-25 12:01",
                "content": "另一条帖子",
            },
        ]

        self.assertEqual(len(deduplicate_posts(posts)), 2)


if __name__ == "__main__":
    unittest.main()
