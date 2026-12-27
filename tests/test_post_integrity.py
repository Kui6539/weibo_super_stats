import unittest
from datetime import datetime

from core.crawl_types import CrawlConfig
from crawler import WeiboSuperTopicCrawler, _needs_full_text_hydration
from modules.text_cleaning import clean_post_text, clean_topic_tags, strip_html_text
from modules.weibo_chaohua_api import parse_chaohua_status


class Response:
    def __init__(self, data=None, status=200, text=""):
        self.data, self.status_code, self.text = data, status, text
    def json(self):
        return self.data


class Session:
    def __init__(self, handler):
        self.handler, self.calls = handler, []
    def get(self, url, **kwargs):
        self.calls.append(url)
        return self.handler(url, kwargs)


class PostIntegrityTests(unittest.TestCase):
    def test_topic_anchor_and_emoticon_survive_html_conversion(self):
        text = '<a href="https://weibo.com/p/100808abc"><span>warma</span></a><br>正文<img alt="[哈哈]" src="x">'
        self.assertEqual(clean_topic_tags(strip_html_text(text, True), preserve_newlines=True), "正文[哈哈]")
        self.assertEqual(clean_topic_tags("warma超话（我画的）[哈哈]"), "（我画的）[哈哈]")
        self.assertEqual(clean_topic_tags("＃Warma[超话]＃正文"), "正文")

    def test_orphan_requires_source_evidence(self):
        self.assertEqual(clean_post_text("warma\n正文", "#warma[超话]# 正文"), "正文")
        self.assertEqual(clean_post_text("warma\n生日快乐", "#warma[超话]# warma\n生日快乐"), "warma\n生日快乐")

    def test_other_topics_and_plain_hashtags_are_post_only(self):
        from core.job import serialize_candidate
        from export.report_helpers import clean_image_report_text, clean_report_text
        from modules.activity_rules import ACTIVITY_TAGS, is_activity_post
        original = f"＃ WaR\u200bma ＃#诗岸[超话]##{ACTIVITY_TAGS[0]}#\n第一行\n第二行 #画画 #"
        post = parse_chaohua_status({"text_raw": original})
        self.assertEqual(post["content"], "第一行\n第二行")
        self.assertTrue(is_activity_post(post))
        self.assertIn(ACTIVITY_TAGS[0], post["raw_content"])
        self.assertEqual(serialize_candidate({"content": original}, 0)["content_full"], post["content"])
        for clean in (clean_report_text, clean_image_report_text):
            self.assertEqual(clean(original), post["content"])
            self.assertEqual(clean("评论 #保留#", post_body=False), "评论 #保留#")

    def test_plain_text_punctuation_and_legacy_anchor(self):
        html = '<a href="/p/100808xyz"><i></i>诗岸</a><br>正文#warma#'
        self.assertEqual(clean_post_text(strip_html_text(html, True)), "正文")
        self.assertEqual(clean_post_text("诗岸\n正文", "#诗岸[超话]# 正文"), "正文")
        self.assertEqual(clean_post_text("诗岸\n正文", "#诗岸# 诗岸\n正文"), "诗岸\n正文")
        self.assertEqual(clean_post_text("其他超话 诗岸【超話】 #warma#正文"), "正文")
        self.assertEqual(clean_post_text("#warma[超话] 正文 #原神#[超话]"), "正文")
        self.assertEqual(clean_post_text("##warma[超话]##正文"), "正文")
        self.assertEqual(clean_post_text("Warma超话正文"), "正文")
        self.assertEqual(clean_post_text("#warma[超话] # 正文"), "正文")
        self.assertEqual(clean_post_text("#warma#其他[超话] 正文"), "正文")
        natural = "我喜欢warma和超话里的大家\n我喜欢这个超话\nC# 和 C#\n#1\nhttps://example.org/p#top #2"
        self.assertEqual(clean_post_text(natural), natural)

    def test_removing_a_tag_does_not_trigger_a_detail_fetch(self):
        for raw in ("#warma#", "#warma# 简短正文。 #其他#"):
            post = parse_chaohua_status({"text_raw": raw, "textLength": len(raw)})
            self.assertFalse(_needs_full_text_hydration(post))
            self.assertTrue(_needs_full_text_hydration(dict(post, text_length=200)))
            self.assertTrue(_needs_full_text_hydration(dict(post, is_long_text=True)))
        self.assertTrue(_needs_full_text_hydration(parse_chaohua_status({"text_raw": "#other#正文…"})))

    def test_long_text_flag_works_even_with_sentence_ending(self):
        post = parse_chaohua_status(dict(id="1", text="预览结束。", isLongText=True))
        self.assertTrue(_needs_full_text_hydration(post))

    def test_detail_failure_uses_longtext_and_keeps_short_suffix(self):
        c = WeiboSuperTopicCrawler("fixture")
        session = Session(lambda url, _: Response(status=403) if url.endswith('/show') else
                          Response({"data": {"longTextContent_raw": "#warma[超话]# 原有正文。结尾！"}}))
        p = dict(post_id="1", content="原有正文。", raw_content="#warma[超话]# 原有正文。", is_long_text=True)
        c._hydrate_one_post(p, session)
        self.assertEqual(p["content"], "原有正文。结尾！")
        self.assertEqual(p["full_text_status"], "complete")
        self.assertTrue(any(url.endswith('/longtext') for url in session.calls))

    def test_mobile_fallback_after_both_desktop_endpoints_fail(self):
        c = WeiboSuperTopicCrawler("fixture")
        session = Session(lambda url, _: Response({"data": {"longTextContent": "完整正文和最后一段"}})
                          if 'statuses/extend' in url else Response(status=403))
        p = dict(post_id="1", content="预览…", is_long_text=True)
        c._hydrate_one_post(p, session)
        self.assertEqual(p["content"], "完整正文和最后一段")
        self.assertEqual(p["full_text_source"], "mobile_longtext")

    def test_shorter_response_never_overwrites_existing_long_body(self):
        c = WeiboSuperTopicCrawler("fixture")
        session = Session(lambda *args: Response({"data": {"longTextContent_raw": "较短正文"}}))
        p = dict(post_id="1", content="已经得到完整正文和最后一段。", raw_content="原始预览…", is_long_text=True)
        c._hydrate_one_post(p, session)
        self.assertEqual(p["content"], "已经得到完整正文和最后一段。")
        self.assertEqual(p["full_text_status"], "partial")

    def test_all_comment_posts_are_selected_not_just_top_scores(self):
        c = WeiboSuperTopicCrawler("fixture")
        rows = [dict(post_id=str(i), comments=1, likes=i) for i in range(200)]
        self.assertEqual(c._select_comment_analysis_rows(rows, CrawlConfig("topic", "fixture")), rows)

    def test_root_and_reply_follow_advancing_cursors_through_empty_pages(self):
        c = WeiboSuperTopicCrawler("fixture")
        calls = []
        def fetch(**kw):
            calls.append((kw['object_id'], kw['max_id']))
            if kw['is_reply']:
                cursor = kw['max_id']
                return ({'data': [dict(id='reply'+cursor, user={'id':'u'})],
                         'max_id': 'next' if cursor == '0' else 0}, None)
            cursor = kw['max_id']
            if cursor == '0':
                return ({'data':[dict(id='root', user={'id':'u'}, total_number=2)],'max_id': 'a'}, None)
            if cursor == 'a':
                return ({'data':[], 'max_id':'b'}, None)
            return ({'data':[dict(id='last', user={'id':'v'})], 'max_id':0}, None)
        c._fetch_comment_page_for_flow = fetch
        result = c._analyze_comments('p', 'author', 0, expected_total_comments=4)
        self.assertEqual(result['captured_count'], 4)
        self.assertEqual(result['status'], 'complete')
        self.assertIn(('p', 'b'), calls)
        self.assertIn(('root', 'next'), calls)

    def test_partial_cache_and_cursor_loop_are_not_complete(self):
        c = WeiboSuperTopicCrawler("fixture")
        c._fetch_comment_page_for_flow = lambda **kw: ({'data':[dict(id='one',user={'id':'u'})], 'max_id':'same'}, None)
        data = c._analyze_comments('p', 'a', 0, expected_total_comments=2)
        self.assertEqual(data['status'], 'partial')
        self.assertTrue(any(a['stop']=='cursor_loop' for a in data['pagination_audit']))
        c.comment_cache_reader = lambda _: data
        self.assertIsNone(c._read_comment_cache('p', 2))

    def test_expired_complete_cache_is_refetched(self):
        c = WeiboSuperTopicCrawler("fixture")
        data = dict(schema_version=4, status='complete', fetched_at='2020-01-01T00:00:00', declared_total=1,
                    author_replies=0, all_comments=[{'comment_id':'1'}], top_comments=[])
        c.comment_cache_reader = lambda _: data
        self.assertIsNone(c._read_comment_cache('p', 1))
        data['fetched_at'] = datetime.now().isoformat()
        self.assertIsNotNone(c._read_comment_cache('p', 1))
