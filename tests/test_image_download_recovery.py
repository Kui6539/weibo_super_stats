from io import BytesIO
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

import requests
from PIL import Image

from core.errors import JobCancelled
from core.job import build_images_manifest, count_expected_images
from crawler import download_post_images
from modules.images.reliable_download import fetch_image, valid_image


def png():
    data = BytesIO()
    Image.new("RGB", (12, 12), "red").save(data, "PNG")
    return data.getvalue()


class Session:
    def __init__(self, values):
        self.values, self.calls = iter(values), []
    def get(self, url, **kwargs):
        self.calls.append(url)
        value = next(self.values)
        if isinstance(value, Exception):
            raise value
        status, content = value
        return type("Response", (), dict(status_code=status, content=content))()


class ImageRecoveryTests(unittest.TestCase):
    def test_single_post_downloads_in_parallel_and_keeps_order_after_one_failure(self):
        urls = [f"https://example.com/{n}.png" for n in range(5)]
        post = dict(post_id="p", user_name="作者", image_media_version=1, has_video=True,
                    attached_image_urls=urls[:3], original_image_urls="https://example.com/sprite.jpg",
                    top_comments_data=[dict(image_urls=urls[3:])])
        released = threading.Event()
        images = png()

        def download(session, url, path, **kwargs):
            if url == urls[0]:
                if not released.wait(timeout=3):
                    raise TimeoutError("Expected another active download")
            elif url == urls[1]:
                released.set()
                raise OSError("one bad file")
            path.parent.mkdir(exist_ok=True, parents=True)
            path.write_bytes(images)
            return dict(local_path=str(path), ok=True, url=url, attempts=[])

        with tempfile.TemporaryDirectory() as tmp, patch("modules.images.reliable_download.fetch_image", side_effect=download):
            root = Path(tmp)
            download_post_images([post], root / "images", "fixture", max_workers=2)
            manifest = build_images_manifest(root, [post])
            self.assertEqual([r["url"] for r in post["image_download_results"]], urls)
            self.assertEqual([r["url"] for r in manifest["failed"]], [urls[1]])
            self.assertEqual([r["url"] for r in manifest["success"]], [urls[0], *urls[2:]])
            paths = post["image_local_paths_all"].split(" | ")
            self.assertIn("_post_1_", paths[0])
            self.assertIn("_post_3_", paths[1])
            self.assertIn("_comment1_1_", paths[2])
            self.assertIn("_comment1_2_", paths[3])
            self.assertEqual(post["top_comments_data"][0]["image_local_paths"], " | ".join(paths[2:]))
            self.assertEqual(post["downloaded_image_count"], 2)
            self.assertEqual(post["downloaded_comment_image_count"], 2)

    def test_activity_download_all_comments_and_reuse_connections_without_cookie_leaks(self):
        rows = [dict(post_id=str(n), download_all_comment_images=True, top_comments_data=[],
                     all_comments_data=[dict(image_urls=f"https://example.com/{n}.png")]) for n in range(3)]
        session = requests.Session()
        responses = Session([(200, png())] * len(rows))

        def get(url, **kwargs):
            self.assertFalse(session.cookies)
            session.cookies.set("previous", "value")
            return responses.get(url, **kwargs)

        with tempfile.TemporaryDirectory() as tmp, patch("crawler.requests.Session", return_value=session) as new_session, \
                patch.object(session, "get", side_effect=get), patch.object(session, "close", wraps=session.close) as close:
            download_post_images(rows, Path(tmp), "fixture", max_workers=1)
            self.assertEqual(new_session.call_count, 1)
            close.assert_called_once()
            self.assertEqual(len(responses.calls), len(rows))
            for row in rows:
                self.assertEqual(row["downloaded_comment_image_count"], 1)
                self.assertEqual(row["all_comments_data"][0]["image_local_paths"], row["image_local_paths_all"])
                self.assertEqual(row["top_comments_data"], [])

    def test_transient_replace_lock_does_not_redownload_or_leave_partial_file(self):
        image = png()
        session = Session([(200, image)])
        replace = Path.replace
        attempts = []

        def replace_once_locked(path, dest):
            attempts.append(path)
            if len(attempts) == 1:
                raise PermissionError("locked")
            return replace(path, dest)

        with tempfile.TemporaryDirectory() as tmp, patch.object(Path, "replace", replace_once_locked):
            target = Path(tmp) / "saved.png"
            result = fetch_image(session, "https://example.com/a.png", target, pause=lambda _: None)
            self.assertTrue(result["ok"])
            self.assertEqual(target.read_bytes(), image)
            self.assertEqual(len(session.calls), 1)
            self.assertEqual(list(target.parent.iterdir()), [target])

    def test_worker_cancellation_propagates_and_cleans_partial_file(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(Path, "replace", side_effect=JobCancelled()), \
                patch("requests.Session.get", return_value=Session([(200, png())]).get("fixture")):
            post = dict(post_id="p", original_image_urls="https://example.com/a.png")
            with self.assertRaises(JobCancelled):
                download_post_images([post], Path(tmp), "fixture")
            self.assertFalse(list(Path(tmp).rglob("*.part")))

    def test_network_failure_retries_and_verifies_saved_image(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "a.png"
            session = Session([requests.Timeout(), (200, png())])
            result = fetch_image(session, "https://example.com/a.png", path, pause=lambda _: None)
            self.assertTrue(result['ok'])
            self.assertEqual(len(result['attempts']), 2)
            self.assertTrue(valid_image(path))

    def test_html_error_body_and_corrupt_cache_are_not_images(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "a.png"
            path.write_bytes(b"broken cached image")
            session = Session([(200, b"<html>login</html>"), (200, png())])
            result = fetch_image(session, "https://example.com/a.png", path, pause=lambda _: None)
            self.assertTrue(result['ok'])
            self.assertIn('可解码图片', result['attempts'][0]['error'])
            self.assertTrue(valid_image(path))

    def test_permanent_failure_records_status_without_saving_error_body(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "a.png"
            result = fetch_image(Session([(403,b'x')]*3), "https://example.com/a.png", path, pause=lambda _: None)
            self.assertFalse(result['ok'])
            self.assertEqual(result['error'], 'HTTP 403')
            self.assertFalse(path.exists())

    def test_resolution_fallback_keeps_asset_identity(self):
        with tempfile.TemporaryDirectory() as tmp:
            session = Session([(404,b'x')]*3+[(200,png())])
            result = fetch_image(session, "https://wx3.sinaimg.cn/orj960/abc.jpg", Path(tmp)/'a.jpg', pause=lambda _:None)
            self.assertTrue(result['ok'])
            self.assertEqual(result['download_url'], "https://wx3.sinaimg.cn/large/abc.jpg")

    def test_resolution_duplicates_count_once_and_failure_is_mapped_by_url(self):
        urls = 'https://wx3.sinaimg.cn/orj480/a.jpg | https://wx3.sinaimg.cn/orj1080/a.jpg'
        self.assertEqual(count_expected_images([dict(original_image_urls=urls)]), 1)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'second.png'
            path.write_bytes(png())
            post = dict(post_id='p', image_download_results=[
                dict(ok=False, url='https://example.com/first.png', error='HTTP 403', local_path=''),
                dict(ok=True, url='https://example.com/second.png', local_path=str(path))])
            manifest = build_images_manifest(Path(tmp), [post])
            self.assertEqual(manifest['failed_count'], 1)
            self.assertEqual(manifest['failed'][0]['url'], 'https://example.com/first.png')
            self.assertEqual(manifest['success'][0]['url'], 'https://example.com/second.png')
