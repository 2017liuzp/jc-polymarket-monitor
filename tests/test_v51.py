import os
import unittest
from unittest.mock import Mock,patch
import test_collector
from collector import run as c


class RecordTime(unittest.TestCase):
    setUp = test_collector.Collector.setUp

    def page(self, snapshots):
        p=Mock(url="https://www.tycpzs.com/")
        loc=p.get_by_text.return_value
        header=loc.and_.return_value
        header.count.return_value=1
        header.bounding_box.return_value={"width":100}
        loc.evaluate_all.side_effect=snapshots
        return p,header

    def test_amount_then_ascending_then_descending(self):
        times=["12/18 11:34","12/18 12:44","12/18 12:59","12/18 12:59","12/18 12:59"]
        p,h=self.page([[times[1],times[0],times[2]],times,times[::-1]])
        with patch.object(c,"step",side_effect=lambda label,fn,**kw:fn(**kw)):
            self.assertTrue(c.sort_record_column(p))
        self.assertEqual(h.click.call_count,2)
        self.assertTrue(c._RECORD_HEADER.fullmatch("纪录时间"))
        self.assertFalse(c._RECORD_HEADER.fullmatch("开赛时间"))

    def test_new_year(self):
        p,h=self.page([["01/01 00:03","12/31 23:58"]])
        with patch.object(c.time,"time",return_value=self.now):
            self.assertTrue(c.sort_record_column(p))
        h.click.assert_not_called()

    def test_ambiguous(self):
        p,h=self.page([])
        h.count.return_value=2
        self.assertFalse(c.sort_record_column(p))
        h.click.assert_not_called()

    def test_lag(self):
        with patch("builtins.print") as log:
            c.compare_latest(self.path,"亚盘",self.now+83*60)
            self.assertIn("CSV落后网页85分钟",log.call_args.args)

    @unittest.skipUnless(os.getenv("BF43_TEST_BROWSER")=="1","requires Chromium")
    def test_grid(self):
        from playwright.sync_api import sync_playwright
        with sync_playwright() as pw:
            browser=pw.chromium.launch(chromium_sandbox=True)
            page=browser.new_page()
            page.route("**/*",lambda route:route.fulfill(content_type="text/html; charset=utf-8",body="""
            <meta charset="utf-8">
            <style>span{display:inline-block;width:120px}</style>
            <span>开赛时间</span><span onclick="document.querySelector('main').prepend(document.querySelector('main').lastElementChild)">纪录时间</span>
            <main><div><span>12/18 16:40</span><span>12/18 11:34</span></div>
            <div><span>12/18 16:40</span><span>12/18 12:59</span></div></main>"""))
            page.goto("https://www.tycpzs.com/")
            self.assertEqual(page.evaluate("document.characterSet"),"UTF-8")
            self.assertEqual(page.get_by_text("纪录时间",exact=True).count(),1,"中文表头解码异常")
            header,before=c.visible_records(page)
            self.assertIsNotNone(header,"未定位唯一可见的纪录时间表头")
            self.assertEqual(len(before),2,"未识别两笔交易时间")
            self.assertEqual(before[1]-before[0],85*60,"排序前应为11:34、12:59")
            self.assertTrue(c.newest_first(page),"点击表头后未确认降序")
            self.assertEqual(c.visible_records(page)[1],before[::-1],"排序后应为12:59、11:34")
            browser.close()
