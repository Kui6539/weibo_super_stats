import tempfile
import unittest
from pathlib import Path

from core.cache import CacheStore
from core.crawl_types import CrawlConfig
from core.job import CrawlJob
from export.reexport import reexport_from_cache
from modules.comments.ranking import build_comment_leaderboards
from modules.comments.selection import build_comment_review, apply_comment_selection, BOARD_KEYS


def fixture_posts():
    comments = [dict(user_id=str(i), user_name='同名用户' if i < 3 else '用户'+str(i), text='评论内容'+str(i), like_counts=i)
                for i in range(1, 6)]
    return [dict(post_id='10', author_id='99', user_name='作者', content='作品正文', publish_time='2026-10-26 12:00:00',
                 post_url='https://weibo.com/99/abc', all_comments_data=comments, top_comments_data=comments[:3], score=1)]


class CommentSelectionTests(unittest.TestCase):
    def test_review_includes_all_people_profiles_and_samples(self):
        candidates = build_comment_review(fixture_posts())
        for name in BOARD_KEYS:
            self.assertEqual(len(candidates[name]), 5)
            self.assertEqual(len({r['key'] for r in candidates[name]}), 5)
            self.assertTrue(all(r['samples'] and r['profile_url'] for r in candidates[name]))

    def test_selection_validates_identity_order_duplicates_and_empty_boards(self):
        boards = build_comment_leaderboards(fixture_posts())
        selection = {BOARD_KEYS[0]: ['id:2', 'id:1'], BOARD_KEYS[1]: []}
        result = apply_comment_selection(boards, selection)
        self.assertEqual([r['user_id'] for r in result[BOARD_KEYS[0]]], ['2', '1'])
        self.assertEqual([r['rank'] for r in result[BOARD_KEYS[0]]], [1, 2])
        self.assertEqual(result[BOARD_KEYS[1]], [])
        self.assertEqual(len(result['all_stats']), 5)
        for invalid in ({}, {**selection, BOARD_KEYS[0]: ['id:6']},
                        {**selection, BOARD_KEYS[0]: ['id:1', 'id:1']},
                        {**selection, BOARD_KEYS[0]: ['id:1','id:2','id:3','id:4']}):
            with self.assertRaises(ValueError):
                apply_comment_selection(boards, invalid)

    def test_job_requires_review_and_does_not_change_state_on_invalid_choice(self):
        with tempfile.TemporaryDirectory() as tmp:
            job = CrawlJob(CrawlConfig('100808abc', 'fixture'), Path(tmp))
            job.status = 'awaiting_selection'
            job._candidate_posts = fixture_posts()
            job.required_pick_count = 1
            job.comment_candidates = build_comment_review(fixture_posts())
            with self.assertRaises(ValueError):
                job.submit_selection([0])
            self.assertEqual(job.status, 'awaiting_selection')
            choice = {BOARD_KEYS[0]: ['id:2'], BOARD_KEYS[1]: []}
            job.submit_selection([0], choice)
            self.assertEqual(job.comment_selection, choice)
            self.assertTrue(job._selection_event.is_set())

    def test_offline_reexport_preserves_reviewed_people_and_order(self):
        with tempfile.TemporaryDirectory() as tmp:
            root, posts = Path(tmp) / "monthly", fixture_posts()
            store = CacheStore(root)
            choice = {BOARD_KEYS[0]: ['id:2','id:1'], BOARD_KEYS[1]: ['id:4']}
            store.write_stage('run_config', dict(report_mode='monthly', report_month='2026-10'))
            store.write_stage('selected_posts', posts)
            # The original full-scope leaderboard remains authoritative even if
            # a legacy scored cache no longer has its full comment collection.
            store.write_stage('posts_scored', [{**posts[0], 'all_comments_data': [], 'top_comments_data': []}])
            store.write_stage('community_stats', dict(leaderboards=build_comment_leaderboards(posts)))
            store.write_stage('comment_selection', dict(selected=choice))
            result = reexport_from_cache(root, export_types=['weibo_body','summary','markdown'])
            self.assertEqual(Path(result['result']['zip_path']), root.with_suffix('.zip'))
            body = (root/'weibo_body.txt').read_text(encoding='utf-8')
            self.assertIn('@用户4', body)
            self.assertNotIn('@用户5', body)
            self.assertEqual(body.count('@同名用户'), 2)
            self.assertEqual(store.read_stage('comment_selection')['selected'], choice)


if __name__ == '__main__':
    unittest.main()
