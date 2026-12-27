"""Exercise the real selection controller in a local, isolated browser page."""
import unittest
from pathlib import Path

from modules.comments.selection import build_comment_review
from tests.test_comment_selection import fixture_posts


class CommentReviewUITests(unittest.TestCase):
    def test_people_order_search_and_polling(self):
        from bs4 import BeautifulSoup
        from playwright.sync_api import sync_playwright
        root = Path(__file__).resolve().parents[1]
        panel = BeautifulSoup((root/'web/index.html').read_text(encoding='utf-8'), 'html.parser').find(id='candidatePanel')
        with sync_playwright() as pw:
            try:
                browser = pw.chromium.launch(channel='msedge', headless=True)
            except Exception:
                try:
                    browser = pw.chromium.launch(headless=True)
                except Exception as err:
                    self.skipTest(f'Playwright browser unavailable: {err}')
            try:
                page = browser.new_page(viewport={'width':1000,'height':900})
                page.set_content('<div id="layout">'+str(panel)+'</div>')
                page.add_style_tag(content=(root/'web/css/candidates.css').read_text(encoding='utf-8'))
                for name in ['utils','comment_review','candidates','task']:
                    page.add_script_tag(content=(root/f'web/js/{name}.js').read_text(encoding='utf-8'))
                job = dict(id='fixture', status='awaiting_selection', required_pick_count=1,
                           candidates=[dict(index=0,rank=1,user_name='作者',content='正文')],
                           comment_candidates=build_comment_review(fixture_posts()))
                page.evaluate('''job => {
                  window.job = job;
                  const ids = ['layout','candidatePanel','candidateList','candidateFilterbar','commentTabs','commentSearch','pickCount'];
                  const ui = Object.fromEntries(ids.map(id => [id, document.getElementById(id)]));
                  const controls = {select:document.getElementById('selectBtn'), candidateFilter:document.getElementById('candidateFilter'),candidateSort:document.getElementById('candidateSort')};
                  window.controller = WeiboCandidates.createController({ui,controls,
                    escapeHtml: v => WeiboUtils.escapeHtml(v),escapeAttr:v => WeiboUtils.escapeAttr(v),getCurrentJob:() => window.job});
                  ui.candidateList.addEventListener('click', e => controller.handleClick(e));
                  ui.candidateList.addEventListener('change', e => controller.handleChange(e));
                  controller.render(job);
                }''', job)
                self.assertTrue(page.locator('#selectBtn').is_enabled())
                page.locator('[data-review-tab="comment_count_top3"]').click()
                original = page.evaluate('controller.commentSelection().comment_count_top3')
                page.locator('[data-review-remove]').first.click()
                available = page.locator('[data-review-pick]:not([disabled])').filter(has_text='加入榜单').first
                new_key = available.get_attribute('data-review-pick')
                available.click()
                self.assertEqual(page.evaluate('controller.commentSelection().comment_count_top3'), original[1:]+[new_key])
                page.locator('[data-review-move][data-direction="-1"]').nth(2).click()
                self.assertEqual(page.evaluate('controller.commentSelection().comment_count_top3')[1], new_key)
                page.locator('#commentSearch').fill('用户5')
                page.evaluate('controller.render(job)')
                self.assertEqual(page.locator('#commentSearch').input_value(), '用户5')
                self.assertEqual(page.locator('.review-person').count(), 1)
                page.locator('[data-review-samples]').click()
                page.evaluate('controller.render(job)')
                self.assertIn('评论内容5', page.locator('.review-samples').inner_text())
                page.locator('[data-review-tab="comment_quality_top3"]').click()
                page.locator('[data-review-clear]').click()
                self.assertTrue(page.locator('#selectBtn').is_enabled())
                page.evaluate('controller.render(job)')
                self.assertEqual(page.evaluate('controller.commentSelection().comment_quality_top3'), [])
                page.locator('[data-review-pick]').first.click()
                self.assertTrue(page.locator('#selectBtn').is_enabled())
                # Routine unchanged polls must not replace the user's controls.
                # A delayed reply must not restore the panel after submission.
                result = page.evaluate('''async () => {
                  const noop = () => {};
                  let renders = 0, resolve, url;
                  const task = WeiboTask.createController({
                    api: path => { url = path; return new Promise(done => { resolve = done; }); },
                    controls:{start: document.createElement('button'), cancelJob: document.createElement('button')},
                    progressController:{updateStatus:noop,render:noop},logsController:{render:noop},
                    cacheController:{renderResult:noop},appendClientLog:err=>{throw Error(err)},
                    candidatesController:{render(value){renders++;controller.render(value);}}
                  });
                  task.renderJob({...job, revision:"fixture:4"});
                  const first = task.refreshStatus();
                  resolve({data:{job:{unchanged:true}}});
                  await first;
                  const pending = task.refreshStatus();
                  task.renderJob({id:"fixture",revision:"fixture:5",status:"exporting"});
                  resolve({job});
                  await pending;
                  const status = task.getCurrentJob().status;
                  task.renderJob(null);
                  return {url, status, renders};
                }''')
                self.assertEqual(result, dict(url="/api/status?since=fixture%3A4", status="exporting", renders=3))
            finally:
                browser.close()


if __name__ == '__main__':
    unittest.main()
