import tempfile
import unittest
import json
from datetime import datetime
from pathlib import Path
from zipfile import ZipFile

from modules.birthday import classify, target_comments, selected_posts, write_json, export_selected, write_review


class BirthdayTests(unittest.TestCase):
    def test_window_and_plain_text(self):
        start, end = datetime(2026, 10, 20), datetime(2026, 11, 1)
        post = dict(content="生日快乐", publish_time="2026-10-20 00:00:00")
        self.assertEqual(classify(post, start, end)["kind"], "纯文字候选")
        for time in ("2026-10-19 23:59:59", "2026-11-01 00:00:00"):
            self.assertIsNone(classify(dict(post, publish_time=time), start, end))
        self.assertIsNotNone(classify(dict(post, publish_time="2026-10-31 23:59:59"), start, end))

    def test_wide_mode_keeps_generic_known_author_greeting_image(self):
        start, end = datetime(2026, 10, 20), datetime(2026, 11, 1)
        post = dict(user_name="六价Mo璃子", content="大家都审美疲劳了。",
                    publish_time="2026-10-26 09:51", image_count=1)
        self.assertIsNone(classify(post, start, end))
        review = classify(post, start, end, mode="wide")
        self.assertIsNotNone(review)
        self.assertIn("已知生贺作者", review["signals"])
        self.assertEqual(review["candidate_mode"], "wide")

    def test_wide_mode_keeps_image_posts_without_birthday_caption(self):
        start, end = datetime(2026, 10, 20), datetime(2026, 11, 1)
        post = dict(user_name="画手", content="画完了呀", publish_time="2026-10-29 16:44", image_count=1)
        self.assertIsNone(classify(post, start, end))
        review = classify(post, start, end, mode="wide")
        self.assertIsNotNone(review)
        self.assertIn("含图片（待人工确认是否贺图）", review["signals"])

    def test_wide_mode_keeps_long_text_without_keyword(self):
        start, end = datetime(2026, 10, 20), datetime(2026, 11, 1)
        post = dict(user_name="写作者", content="一段没有固定关键词但足够长、需要人工判断主题的正文。" * 20,
                    publish_time="2026-10-30 20:00")
        self.assertIsNone(classify(post, start, end))
        review = classify(post, start, end, mode="wide")
        self.assertIsNotNone(review)
        self.assertIn("较长正文（待人工确认是否生贺）", review["signals"])

    def test_wide_mode_keeps_common_short_birthday_abbreviation(self):
        start, end = datetime(2026, 10, 20), datetime(2026, 11, 1)
        post = dict(content="沃玛生快！", publish_time="2026-10-26 12:15")
        review = classify(post, start, end, mode="wide")
        self.assertIsNotNone(review)
        self.assertIn("宽松生日关键词", review["signals"])

    def test_literal_nickname_and_replies(self):
        rows = [dict(user_name=name, text="回复", is_reply=True) for name in
                ("_warma_", "warma", "粉丝_warma_", "其他人")]
        self.assertEqual(target_comments(rows), rows[:1])

    def test_review_and_export_expose_only_target_comments(self):
        bundle = dict(window_start="2026-10-20T00:00:00", window_end="2026-11-01T00:00:00", posts=[
            dict(post_id="1", user_name="画手", publish_time="2026-10-20 00:00:00", post_url="https://weibo.com/1/abc",
                 content="生日快乐", birthday_review={"kind": "带图候选"}, full_text_status="complete",
                 top_comments_data=[dict(user_name="普通人", text="不要保留"), dict(user_name="_warma_", text="翻牌内容")],
                 birthday_comment_audit={"status": "complete"}),
        ])
        with tempfile.TemporaryDirectory() as temp:
            write_review(bundle, Path(temp))
            payload = json.loads((Path(temp) / "warma_comments.json").read_text(encoding="utf-8"))
            self.assertEqual(payload["comment_count"], 1)
            self.assertEqual(payload["posts"][0]["comments"][0]["user_name"], "_warma_")
            html = (Path(temp) / "birthday_review.html").read_text(encoding="utf-8")
            self.assertIn("已找到 <b>1</b> 条", html)
            self.assertIn("翻牌内容", html)
            self.assertNotIn("不要保留", html)

    def test_selection_and_export(self):
        bundle = dict(window_start="2026-10-20T00:00:00", window_end="2026-11-01T00:00:00", posts=[
            dict(post_id="1", user_name="画手", content="生日快乐", post_url="https://weibo.com/1/abc",
                 score=100, top_comment_1="普通人热评", top_comments_data=[
                     dict(user_name="普通人", text="不应出现"),
                     *[dict(user_name="_warma_", text=f"回复{i}") for i in range(5)]])])
        with self.assertRaises(ValueError):
            selected_posts(bundle, {"selected_post_ids": []})
        with self.assertRaises(ValueError):
            selected_posts(bundle, {"selected_post_ids": ["missing"]})
        with tempfile.TemporaryDirectory() as temp:
            write_json(Path(temp) / "birthday_candidates.json", bundle)
            result = export_selected(temp, {"selected_post_ids": ["1"]}, render_jpg=False)
            self.assertEqual(result.zip_path, result.preview.parent.with_suffix(".zip"))
            with ZipFile(result.zip_path) as package:
                self.assertIsNone(package.testzip())
                prefix = result.preview.parent.name + "/"
                self.assertEqual(set(package.namelist()) - {prefix}, {prefix + name for name in (
                    "preview.html", "weibo_body.txt", "metadata.json", "selection.json", "warma_comments.json")})
                self.assertNotIn("不应出现", package.read(prefix + "preview.html").decode())
            page = result.preview.read_text(encoding="utf-8")
            for unwanted in ("综合分", "不应出现", "普通人热评", ">热评<"):
                self.assertNotIn(unwanted, page)
            self.assertIn("回复4", page)
            self.assertNotIn("第生贺特辑期", page)
            body = (result.preview.parent / "weibo_body.txt").read_text(encoding="utf-8")
            self.assertIn("@画手 https://weibo.com/1/abc", body)
            self.assertNotIn("榜", body)
