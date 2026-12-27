import copy
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from PIL import Image

from crawler import WeiboSuperTopicCrawler, _needs_full_text_hydration
from core.crawl_types import CrawlConfig
from export.context import ExportContext
from export.image_report.exporter import export_image_report
from export.reexport import _restore_image_paths_from_manifest
from modules.activity_pipeline import ActivityPipeline
from modules.activity_rules import merge_activity_posts
from modules.birthday import export_selected, write_json
from modules.crawler_filters import should_exclude_post
from modules.images.media_policy import filter_image_manifest, media_fields, sanitize_still_media
from modules.images.url_extract import extract_status_image_urls
from modules.post_archive import PostArchiveStore
from modules.weibo_chaohua_api import parse_chaohua_status


def mixed_status():
    def pic(name):
        return dict(type='pic', data=dict(large={'url': f'https://wx1.sinaimg.cn/orj960/{name}.jpg'},
                                         largest={'url': f'https://wx1.sinaimg.cn/large/{name}.jpg'}))
    return dict(idstr='1', text_raw='生日快乐', user={'id':'u', 'screen_name':'作者'},
                created_at='2026-10-26 00:00:00', pic_ids=['drawing', 'scarf'],
                mix_media_info={'items': [dict(type='video', data={
                    'page_pic':'https://wx1.sinaimg.cn/large/cover.jpg',
                    'media_info': {'sprite': {'url':'https://wx1.sinaimg.cn/large/sprite.jpg'}}}),
                    pic('drawing'), pic('scarf')]},
                url_struct=[{'pic':'https://wx1.sinaimg.cn/large/linkpreview.jpg'}],
                retweeted_status={'pic': {'url':'https://wx1.sinaimg.cn/large/repost.jpg'}})


class StillMediaTests(unittest.TestCase):
    def test_mixed_media_only_keeps_two_original_pictures_in_order(self):
        raw = mixed_status()
        self.assertEqual(extract_status_image_urls(raw), ['https://wx1.sinaimg.cn/large/drawing.jpg',
                                                        'https://wx1.sinaimg.cn/large/scarf.jpg'])
        post = parse_chaohua_status(raw)
        self.assertEqual(post['image_count'], 2)
        self.assertTrue(post['has_video'])
        self.assertFalse(should_exclude_post(post)[0])
        raw['mix_media_info']['items'] = raw['mix_media_info']['items'][:1]
        raw['pic_ids'] = []
        video = parse_chaohua_status(raw)
        self.assertEqual(video['image_count'], 0)
        self.assertTrue(should_exclude_post(video)[0])

    def test_legacy_mixed_media_requires_refresh_and_never_renders_sprite(self):
        post = dict(post_id='1', has_video=True, content='短正文。',
                    original_image_urls='https://example.com/sprite.jpg', image_local_paths='sprite.jpg')
        self.assertTrue(_needs_full_text_hydration(post))
        sanitize_still_media(post)
        self.assertEqual(post['image_local_paths'], '')
        self.assertEqual(post['media_status'], 'needs_refresh')

    def test_cache_and_activity_merges_cannot_restore_video_assets(self):
        fresh = parse_chaohua_status(mixed_status())
        old = dict(post_id='1', has_video=True, original_image_urls='https://example.com/sprite.jpg',
                   image_local_paths='sprite.jpg', image_count=9)
        for rows in ([old, fresh], [fresh, old]):
            merged = merge_activity_posts(rows)[0]
            self.assertNotIn('sprite', merged['original_image_urls'])
            self.assertEqual(merged['image_count'], 2)
        with tempfile.TemporaryDirectory() as temp:
            archive = PostArchiveStore(Path(temp))
            archive.merge_posts('100808abc', [old])
            archive.merge_posts('100808abc', [fresh])
            archive.merge_posts('100808abc', [old])
            restored = archive.load_posts('100808abc')[0]
            self.assertEqual(restored['image_count'], 2)
            self.assertNotIn('sprite', restored['original_image_urls'])

    def test_weekly_monthly_birthday_exports_and_old_manifest_follow_same_policy(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            post = parse_chaohua_status(mixed_status())
            urls = post['attached_image_urls'] + ['https://example.com/sprite.jpg']
            records = []
            for name, url in zip(['drawing', 'scarf', 'sprite'], urls):
                path = root / (name+'.jpg')
                Image.new('RGB', (20, 20), 'red').save(path)
                records.append(dict(post_id='1', type='post_image', url=url, ok=True, local_path=path.name))
            post.update(original_image_urls=' | '.join(urls), image_local_paths='drawing.jpg | scarf.jpg | sprite.jpg',
                        image_download_results=records)
            manifest = filter_image_manifest([post], dict(success=records, failed=[]))
            restored = _restore_image_paths_from_manifest(root, [post], manifest)[0]
            for mode in ('weekly', 'monthly'):
                ctx = ExportContext(root, [copy.deepcopy(restored)], [], {'report_mode':mode}, {})
                result = export_image_report(ctx, root/mode, dict(render_jpg=False, render_weibo_emoticons=False))
                html = result.preview.read_text(encoding='utf-8')
                self.assertNotIn('sprite.jpg', html)
                self.assertIn('drawing.jpg', html)
                self.assertIn('scarf.jpg', html)
            write_json(root/'birthday_candidates.json', dict(window_start='2026-10-20T00:00:00',
                       window_end='2026-11-01T00:00:00', posts=[post]))
            result = export_selected(root, {'selected_post_ids':['1']}, render_jpg=False)
            html = result.preview.read_text(encoding='utf-8')
            self.assertNotIn('sprite.jpg', html)
            self.assertIn('drawing.jpg', html)
            self.assertNotIn('综合分', html)

    def test_birthday_details_failure_still_uses_full_text_fallback(self):
        import requests
        crawler = WeiboSuperTopicCrawler('fixture')
        session = Mock()
        crawler._new_session = Mock(return_value=session)
        crawler._request_with_retries = Mock(side_effect=requests.HTTPError('unavailable'))
        def full(post, session=None):
            post['full_text_status'] = 'complete'
            return '完整正文：生日快乐！', []
        crawler._fetch_post_full_text = full
        pipeline = ActivityPipeline(crawler)
        pipeline.cfg = CrawlConfig('100808abc', 'fixture')
        pipeline.topic_id = '100808abc'
        post = parse_chaohua_status(mixed_status())
        pipeline._hydrate_one(post)
        self.assertEqual(post['content'], '完整正文：生日快乐！')
        self.assertEqual(post['full_text_status'], 'complete')
        self.assertEqual(post['image_count'], 2)
        session.close.assert_called_once()

    def test_legacy_image_paths_survive_repeated_cleaning_and_quality_upgrade(self):
        old = 'https://wx1.sinaimg.cn/orj960/drawing.jpg'
        path = 'post_1_' + hashlib.md5(old.encode()).hexdigest()[:10] + '.jpg'
        post = dict(post_id='1', has_video=True, **media_fields(mixed_status()))
        post.update(original_image_urls=old + ' | https://example.com/sprite.jpg', image_local_paths=path)
        sanitize_still_media(post)
        sanitize_still_media(post)
        self.assertEqual(post['image_local_paths'], path)

        # An older manifest may have arbitrary filenames and only one of two
        # pictures downloaded. It still explicitly identifies the surviving file.
        post.pop('image_download_results')
        with tempfile.TemporaryDirectory() as temp:
            restored = _restore_image_paths_from_manifest(Path(temp), [post], dict(success=[
                dict(post_id='1', type='post_image', url=old, local_path='saved.jpg')
            ]))[0]
            sanitize_still_media(restored)
            self.assertEqual(restored['image_local_paths'], str(Path(temp)/'saved.jpg'))

    def test_birthday_reuses_fetched_detail_without_second_request(self):
        crawler = WeiboSuperTopicCrawler('fixture')
        session, response = Mock(), Mock()
        raw = mixed_status()
        response.json.return_value = raw
        crawler._new_session = Mock(return_value=session)
        crawler._request_with_retries = Mock(return_value=response)
        pipeline = ActivityPipeline(crawler)
        pipeline.cfg = CrawlConfig('100808abc', 'fixture')
        pipeline.topic_id = '100808abc'
        post = parse_chaohua_status(raw)
        pipeline._hydrate_one(post)
        crawler._request_with_retries.assert_called_once()
        self.assertEqual(post['full_text_status'], 'complete')
        self.assertEqual(post['image_count'], 2)

    def test_old_jpg_pages_are_removed_only_after_successful_render(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            extra, user_file = root/'page_99.jpg', root/'page_notes.jpg'
            extra.write_bytes(b'previous output')
            user_file.write_bytes(b'user file')
            ctx = ExportContext(root, [parse_chaohua_status(mixed_status())], [], {}, {})
            with patch('export.image_report.exporter._render_jpg_pages', return_value=([], ['failure'])):
                export_image_report(ctx, root, dict(render_weibo_emoticons=False))
            self.assertTrue(extra.exists())
            def render(preview, pages, config, target):
                paths = [target/f'page_{p.number:02d}.jpg' for p in pages]
                for path in paths:
                    path.write_bytes(b'new output')
                return paths, []
            with patch('export.image_report.exporter._render_jpg_pages', side_effect=render):
                export_image_report(ctx, root, dict(render_weibo_emoticons=False))
            self.assertFalse(extra.exists())
            self.assertTrue(user_file.exists())
