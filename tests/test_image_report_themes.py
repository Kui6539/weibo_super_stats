import unittest
from pathlib import Path
from unittest.mock import patch

from export.image_report.models import CommentBlock, ImageReportConfig, ImageReportData, PostBlock, PageBlock, default_theme
from export.image_report.paginator import paginate_posts
from export.image_report.renderer import render_preview_html
from export.image_report.renderer_classic import render_preview_html as classic_html


class ReportThemeTests(unittest.TestCase):
    def test_sunny_uses_only_geometry_and_preserves_birthday_rules(self):
        cfg = ImageReportConfig.from_mapping({"theme": "sunny"})
        post = PostBlock(1, "abc", "作者", "2026-10-26", "生贺", birthday_special=True,
                         comments=[CommentBlock("_warma_", "谢谢你")])
        data = ImageReportData("🎂 Warma超话生贺特辑 🎂", "生贺特辑",
                               "2026-10-20 00:00 至 2026-11-01 00:00（截止不含，北京时间）", [post])
        html = render_preview_html(data, paginate_posts(data.posts, cfg), cfg, Path("."))
        self.assertIn("theme-sunny", html)
        self.assertIn('class="report-page birthday-page"', html)
        self.assertIn("2026-11-01 00:00<br>（截止不含，北京时间）", html)
        self.assertIn("decor-ring", html)
        self.assertIn("comment-item is-warma", html)
        self.assertIn("Warma 的评论", html)
        self.assertIn("谢谢你", html)
        self.assertIn('class="page-number"', html)
        for token in ("综合分", "热评", "Made for Weibo", "sunny_header.svg", "data:image", "<svg", "url(", "gradient", "box-shadow"):
            self.assertNotIn(token, html)

    def test_sunny_keeps_issue_and_individual_comments_in_order(self):
        cfg = ImageReportConfig(theme="sunny")
        post = PostBlock(1, "abc", "作者", "2026-11-15", "正文",
                         comments=[CommentBlock("甲", "第一条"), CommentBlock("乙", "第二条")])
        for title, issue, label in (("Warma超话周报", "33", "第33期"), ("Warma超话月刊", "2026年11月", "2026年11月")):
            data = ImageReportData(title, issue, "", [post])
            html = render_preview_html(data, paginate_posts(data.posts, cfg), cfg, Path("."))
            self.assertIn(f'<title>{title} {label}</title>', html)
            self.assertIn(f'<span class="issue">{label}</span>', html)
            self.assertIn('class="comment-title">热评', html)
            self.assertEqual(html.count('class="comment-item"'), 2)
            self.assertLess(html.index("@甲"), html.index("第一条"))
            self.assertLess(html.index("第一条"), html.index("@乙"))
            self.assertLess(html.index("@乙"), html.index("第二条"))
            self.assertIn("综合分", html)
            self.assertNotIn("Made for Weibo", html)

    def test_sunny_balances_equal_length_posts_without_reordering(self):
        posts = [PostBlock(i, str(i), "作者", "", "正文") for i in range(12)]
        pages = paginate_posts(posts, ImageReportConfig(theme="sunny"))
        self.assertEqual([len(page.posts) for page in pages], [4, 4, 4])
        self.assertEqual([p for page in pages for p in page.posts], posts)

    def test_sunny_comments_keep_their_own_rows_at_supported_widths(self):
        from playwright.sync_api import Error, sync_playwright

        post = PostBlock(1, "abc", "长昵称" * 12, "2026-11-02 18:30", "正文" * 60,
                         comments=[CommentBlock("_warma_", "谢谢你！"), CommentBlock("昵称", "评论" * 70)])
        data = ImageReportData("Warma超话月刊", "2026年11月", "2026.11.01 - 2026.11.30", [post])
        with sync_playwright() as pw:
            try:
                browser = pw.chromium.launch(channel="msedge", headless=True)
            except Error:
                try:
                    browser = pw.chromium.launch(headless=True)
                except Error as err:
                    self.skipTest(f"本地未安装截图浏览器：{err}")
            try:
                page = browser.new_page()
                for width in (720, 1080, 1600):
                    with self.subTest(width=width):
                        cfg = ImageReportConfig(theme="sunny", width=width)
                        page.set_viewport_size({"width": width + 96, "height": 1400})
                        page.set_content(render_preview_html(data, paginate_posts(data.posts, cfg), cfg, Path(".")))
                        page.evaluate("document.fonts.ready")
                        self.assertTrue(page.locator(".report-page").evaluate(
                            "e => e.scrollWidth === e.clientWidth && e.scrollHeight <= e.clientHeight + 1"))
                        items = page.locator(".comment-item")
                        self.assertEqual(items.count(), 2)
                        self.assertTrue(items.evaluate_all("""items => items.every(item => {
                            const name = item.querySelector('.comment-meta').getBoundingClientRect();
                            const text = item.querySelector('.comment-text').getBoundingClientRect();
                            return name.bottom <= text.top && text.bottom <= item.getBoundingClientRect().bottom;
                        })"""))
            finally:
                browser.close()

    def test_invalid_theme_settings_fall_back_to_sunny(self):
        for raw in ("{}", "null", "{", '{"theme":"unknown"}'):
            with self.subTest(raw=raw), patch.object(Path, "read_text", return_value=raw):
                self.assertEqual(default_theme(), "sunny")
        with patch.object(Path, "read_text", return_value='{"theme":"editorial"}'):
            self.assertEqual(ImageReportConfig().theme, "editorial")
            self.assertEqual(ImageReportConfig.from_mapping({"theme": "sunny"}).theme, "sunny")

    def test_classic_is_exactly_preserved_and_warm_keeps_birthday_rules(self):
        post = PostBlock(1, 'a', '作者', '2026-10-26', '正文', birthday_special=True)
        data = ImageReportData('Warma 生贺特辑', '生贺特辑', '2026.10.20 - 2026.11.01', [post])
        pages = [PageBlock(1,[post],1000)]
        cfg = ImageReportConfig(theme='classic')
        self.assertEqual(render_preview_html(data,pages,cfg,Path('.')), classic_html(data,pages,cfg,Path('.')))
        cfg.theme = 'warm'
        warm = render_preview_html(data,pages,cfg,Path('.'))
        self.assertIn('header-eyebrow',warm)
        self.assertIn('正文',warm)
        self.assertNotIn('综合分',warm)
        self.assertNotIn('热评',warm)

    def test_legacy_footers_use_publication_topic(self):
        page = PageBlock(1, [], 1000)
        for theme in ("classic", "warm_legacy"):
            cfg = ImageReportConfig(theme=theme)
            data = ImageReportData("明日方舟超话月刊", "2026年6月", "", [])
            html = render_preview_html(data, [page], cfg, Path("."))
            self.assertIn("明日方舟 Super Topic", html)
            self.assertNotIn("Warma Super Topic", html)

    def test_warm_footer_only_contains_page_number(self):
        post = PostBlock(1, 'a', '作者', '2026-10-26', '正文')
        data = ImageReportData('Warma超话周报', '第 1 期', '2026.10.20 - 2026.10.26', [post])
        pages = [PageBlock(1, [post], 1000)]
        warm = render_preview_html(data, pages, ImageReportConfig(theme='warm'), Path('.'))
        self.assertIn('class="page-number"', warm)
        self.assertNotIn('Made for Weibo', warm)
        self.assertNotIn('Warma Super Topic', warm)

    def test_missing_settings_default_to_sunny_and_legacy_remains_selectable(self):
        with patch.object(Path, "read_text", side_effect=FileNotFoundError()):
            cfg = ImageReportConfig.from_mapping()
        self.assertEqual(cfg.theme, "sunny")
        post = PostBlock(1, 'a', '作者', '2026-10-26', '正文')
        data = ImageReportData('Warma超话周报', '第 1 期', '2026.10.20 - 2026.10.26', [post])
        page = PageBlock(1, [post], 1000)
        default_html = render_preview_html(data, [page], cfg, Path('.'))
        self.assertIn('class="theme-sunny"', default_html)
        self.assertIn('--paper: #fcf3d7', default_html)
        legacy = render_preview_html(data, [page], ImageReportConfig(theme='warm_legacy'), Path('.'))
        self.assertIn('Made for Weibo', legacy)

    def test_warm_legacy_keeps_the_rollback_footer(self):
        post = PostBlock(1, 'a', '作者', '2026-10-26', '正文')
        data = ImageReportData('Warma超话周报', '第 1 期', '2026.10.20 - 2026.10.26', [post])
        pages = [PageBlock(1, [post], 1000)]
        legacy = render_preview_html(data, pages, ImageReportConfig(theme='warm_legacy'), Path('.'))
        self.assertIn('Made for Weibo', legacy)
        self.assertIn('Warma Super Topic', legacy)

    def test_editorial_theme_is_selectable_and_keeps_special_rules(self):
        post = PostBlock(1, 'a', '作者', '2026-10-26', '正文', birthday_special=True)
        data = ImageReportData('Warma 生贺特辑', '生贺特辑', '2026.10.20 - 2026.11.01', [post])
        html = render_preview_html(data, [PageBlock(1, [post], 1000)], ImageReportConfig(theme='editorial'), Path('.'))
        self.assertIn('decor-grid', html)
        self.assertIn('decor-ring', html)
        self.assertNotIn('gradient', html)
        self.assertNotIn('box-shadow', html)
        self.assertIn('class="page-number"', html)
        self.assertNotIn('Made for Weibo', html)
        self.assertNotIn('综合分', html)
        self.assertNotIn('post-kind', html)
        self.assertNotIn('图文 ·', html)
