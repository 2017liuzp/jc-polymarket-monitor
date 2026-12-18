import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock,patch
import test_collector
from collector import run as c


class MarketRecovery(unittest.TestCase):
    def setUp(self):
        test_collector.Collector.setUp(self)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.out = Path(tmp.name)

    def check(self, csv):
        download = Mock(suggested_filename='足球_竞彩赛事_2026-12-18.csv')
        download.save_as.side_effect = lambda path: path.write_bytes(csv)
        with patch.object(c.time,'time',return_value=self.now):
            return c.check_football_name(download,self.out,"亚盘")

    def test_generic_name_trade(self):
        data = (self.path/'亚盘.csv').read_bytes()
        self.assertTrue(self.check(data))
        self.assertEqual((self.out/'亚盘.csv').read_bytes(),data)

    def test_wrong_market_and_empty(self):
        good = (self.path/'亚盘.csv').read_bytes()
        bad = (self.path/'标盘.csv').read_bytes()
        for data in (bad,(self.path/'足球.csv').read_bytes(),good.splitlines()[0],
                     good+bad.splitlines()[1],b'<!DOCTYPE html>'):
            self.assertFalse(self.check(data))
            self.assertFalse(list(self.out.iterdir()))

    def test_filter_reset(self):
        page = Mock()
        with patch.object(c,'trade_control',side_effect=[(Mock(),'false')]*6+[(Mock(),'true')]),patch.object(c,'click') as click:
            c.confirm_trade(page,'亚盘')
            click.assert_called_once_with(page,c.ALIASES['亚盘'])
        with patch.object(c,'trade_control',return_value=(Mock(),'false')),patch.object(c,'click'):
            with self.assertRaises(c.ExportMismatch):
                c.confirm_trade(page,'亚盘')

    def test_prefer_tabs(self):
        page = Mock()
        bar = page.locator.return_value
        bar.count.return_value = 1
        bar.filter.return_value = bar
        buttons = bar.locator.return_value
        exact = buttons.filter.return_value
        exact.count.return_value = 1
        exact.evaluate.return_value = "true"
        self.assertEqual(c.trade_control(page,c.ALIASES["亚盘"]),(exact,"true"))
        buttons.filter.assert_called_once()
        page.get_by_text.assert_not_called()
        exact.count.return_value = 2
        with self.assertRaisesRegex(c.ExportMismatch,"同名按钮 2"):
            c.trade_control(page,c.ALIASES["亚盘"])

    def test_transition(self):
        page = Mock(url="https://www.tycpzs.com/")
        with patch.object(c,"trade_control",side_effect=[c.ExportMismatch("重绘"),(Mock(),"true")]), \
             patch.object(c,"step") as step:
            c.click(page,c.ALIASES["亚盘"])
            page.wait_for_timeout.assert_called_once()
            step.assert_not_called()

    @unittest.skipUnless(c.os.getenv("BF43_TEST_BROWSER"),"optional browser test")
    def test_actual_controls(self):
        from playwright.sync_api import sync_playwright
        with sync_playwright() as pw:
            browser = pw.chromium.launch(chromium_sandbox=True)
            page = browser.new_page()
            page.route("**/*",lambda route:route.fulfill(content_type="text/html; charset=utf-8",body="""
                <button>亚盘</button><button>导出数据</button>
                <table><tr><td>亚盘</td><td>亚盘</td></tr></table>
                <div class="breadcrumb-actions-flex-container"><button class="customBtn">亚盘</button></div>
                <div class="breadcrumb-actions-flex-container">
                <button class="customBtn active">标盘</button><button class="customBtn">大小</button>
                <button class="customBtn" onclick="this.previousElementSibling.previousElementSibling.classList.remove('active');this.classList.add('active')">亚盘</button></div>
                <script>
                const bar = document.querySelectorAll('.breadcrumb-actions-flex-container')[1];
                bar.insertAdjacentHTML('beforeend','<button class="customBtn">亚指</button>');
                </script>
                <div class="filter-actions-dock">
                    <span class="filter-btn"><span>导出数据</span></span>
                </div>
                <script>
                document.querySelector('.filter-btn').addEventListener('click', () => {
                    const link = document.createElement('a');
                    link.download = 'trade.csv';
                    const data = new Blob(['sample'], {type: 'text/csv'});
                    link.href = window.URL.createObjectURL(data);
                    document.body.appendChild(link);
                    link.click();
                    link.remove();
                });
                </script>
            """))
            page.goto("https://www.tycpzs.com/")
            self.assertEqual(c.trade_control(page,c.ALIASES["亚盘"])[1],"false")
            c.confirm_trade(page,"亚盘")
            self.assertEqual(c.trade_control(page,c.ALIASES["亚盘"])[1],"true")
            download = c.download_market(page,"亚盘")
            self.assertEqual(download.suggested_filename,"trade.csv")
            download.save_as(self.out/"trade.csv")
            self.assertEqual((self.out/"trade.csv").read_bytes(),b"sample")
            browser.close()
