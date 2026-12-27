"""Smoke-test the collapsed help drawer and its lazy loading contract."""
import unittest
from pathlib import Path


class HelpDrawerUITests(unittest.TestCase):
    def test_help_loads_only_after_click_and_reuses_content(self):
        from playwright.sync_api import sync_playwright

        root = Path(__file__).resolve().parents[1]
        with sync_playwright() as pw:
            try:
                browser = pw.chromium.launch(channel="msedge", headless=True)
            except Exception:
                try:
                    browser = pw.chromium.launch(headless=True)
                except Exception as err:
                    self.skipTest(f"Playwright browser unavailable: {err}")
            try:
                page = browser.new_page(viewport={"width": 900, "height": 700})
                page.set_content(
                    '<div id="helpOverlay" class="help-overlay" aria-hidden="true">'
                    '<aside id="helpDialog" class="help-dialog">'
                    '<button id="helpCloseBtn">关闭</button><article id="helpContent"></article>'
                    "</aside></div>"
                )
                page.add_script_tag(content=(root / "web/js/help.js").read_text(encoding="utf-8"))
                page.evaluate(
                    """
                    () => {
                      let calls = 0;
                      const ui = {
                        helpOverlay: document.getElementById('helpOverlay'),
                        helpClose: document.getElementById('helpCloseBtn'),
                        helpContent: document.getElementById('helpContent'),
                      };
                      window.helpCalls = () => calls;
                      window.help = WeiboHelp.createController({
                        ui,
                        api: async () => { calls += 1; return {markdown: '# 教程'}; },
                        previewController: {renderMarkdown: text => `<h1>${text.slice(2)}</h1>`, bindImages: () => {}},
                        appendClientLog: () => {},
                      });
                    }
                    """
                )
                self.assertEqual(page.locator("#helpOverlay").get_attribute("aria-hidden"), "true")
                self.assertEqual(page.evaluate("helpCalls()"), 0)
                page.evaluate("help.load()")
                page.wait_for_function("helpCalls() === 1")
                self.assertEqual(page.locator("#helpOverlay").get_attribute("aria-hidden"), "false")
                self.assertIn("教程", page.locator("#helpContent").inner_text())
                page.evaluate("help.close()")
                page.evaluate("help.load()")
                self.assertEqual(page.evaluate("helpCalls()"), 1)
            finally:
                browser.close()


if __name__ == "__main__":
    unittest.main()
