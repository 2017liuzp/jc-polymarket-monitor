import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
import subprocess
import sys
from collector import run as c


class Collector(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name)
        self.now = c.datetime(2026,12,16,21,45,tzinfo=c.bf.BJ_TZ).timestamp()
        for m in c.MARKETS[:-1]:
            (self.path/(m+'.csv')).write_text(
                '开赛时间,联赛,主队,客队,总成交量,市场,选项,价位,大额,占总成交,属性,纪录时间\n'
                f'"2026/12/17, 04:00",联杯,甲,乙,5510,{m},大,1.7,123,1%,买,"2026/12/16, 21:43"\n')
        (self.path/'足球.csv').write_text(
            '"2026/12/17, 04:00 世俱 周三003",买家挂牌,价位,卖家挂牌,价位,成交量,比例,价位,指数,盈亏,凯利\n'
            + ''.join(team+',1,2,3,4,5,32%,2,3,4,5\n' for team in ['甲','平','乙']))

    def test_validate(self):
        self.assertEqual(len(c.validate(self.path,self.now)),1)
        self.assertEqual(c.validate(self.path,self.now+6*3600+600),[])
        with self.assertRaises(c.Stop):
            c.validate(self.path,self.now+86400)
        (self.path/'大小.csv').write_bytes((self.path/'亚盘.csv').read_bytes())
        with self.assertRaises(c.Stop):
            c.validate(self.path,self.now)

    def test_empty_and_missing(self):
        p=self.path/'大小.csv'
        p.write_text(p.read_text().splitlines()[0]+'\n')
        self.assertTrue(c.validate(self.path,self.now))
        p.unlink()
        with self.assertRaises(c.Stop):
            c.validate(self.path,self.now)

    def test_timer(self):
        self.assertEqual([c.interval(t) for t in [45,90,210,500,800]],[30,45,60,90,120])

    def test_pause(self):
        with patch.object(c,'STATE',self.path), patch.object(sys,'argv',['run','once']), \
             patch.object(c,'collect',side_effect=c.LoginRequired('掉线')) as attempt,patch.object(c.os,'umask'):
            with self.assertRaises(SystemExit):
                c.main()
            c.main()
            attempt.assert_called_once()

    def test_atomic_push(self):
        root=self.path/'git'
        root.mkdir()
        def git(*args):
            return subprocess.check_output(['git',*args],cwd=root,stderr=subprocess.PIPE).decode().strip()
        git('init','-b','main')
        git('-c','user.name=test','-c','user.email=test@example.com','commit','--allow-empty','-m','init')
        git('clone','--bare','.',str(self.path/'remote'))
        git('remote','add','origin',str(self.path/'remote'))
        (root/'secret').write_text('never commit')
        real=subprocess.run
        def local(cmd,**opts):
            if cmd[1]=='remote':
                return subprocess.CompletedProcess(cmd,0,b'git@github.com:2017liuzp/jc-polymarket-monitor.git')
            return real(cmd,**opts)
        with patch.object(c,'ROOT',root),patch.object(subprocess,'run',local):
            self.assertIn('已提交',c.publish(self.path))
            self.assertIn('未变化',c.publish(self.path))
        self.assertEqual(git('rev-list','--count','FETCH_HEAD'),'2')
        self.assertEqual(set(git('-c','core.quotePath=false','ls-tree','-r','--name-only','FETCH_HEAD').splitlines()),set(c.FILES.values()))

    @unittest.skipUnless(c.os.getenv('BF43_TEST_BROWSER'),'optional browser test')
    def test_download(self):
        from playwright.sync_api import sync_playwright
        with sync_playwright() as pw:
            browser=pw.chromium.launch(chromium_sandbox=True)
            page=browser.new_page()
            page.route('**/*',lambda route:route.fulfill(content_type='text/html; charset=utf-8',body="""
            <button onclick="this.remove()">PC 精细版</button><button onclick="m='足球'">足球</button>
            <button>大额交易</button><button>未开赛</button>
            <button onclick="m='亚盘'">亚盘</button><button onclick="m='大小'">大小球</button>
            <button onclick="m='标盘'">标盘</button>
            <select><option>今日赛事</option><option>竞彩赛事</option></select>
            <button onclick="startExport()">导出数据</button>
            <dialog>温馨提示 此级别会籍只能导出最早10笔数据，要导出更多数据用于AI助手或其他个人分析程序，请联系客服申请升级。是否继续导出当前数据？<button>取消</button>
            <button onclick="this.parentElement.close();downloadCSV()">确认</button></dialog>
            <script>function startExport(){
              if(m==='亚盘'||m==='足球')return document.querySelector('dialog').showModal();
              if(m==='大小' && !confirm('当前会籍只能获取近10笔交易，是否继续？'))return;
              downloadCSV();
            }</script>
            <script>let m;function downloadCSV(){let a=document.createElement('a');
            a.href=URL.createObjectURL(new Blob([m]));a.download=m+'_'+document.querySelector('select').value+'_1.csv';a.click()}</script>"""))
            c.enter(page,False)
            c.export(page,self.path)
            for m in c.MARKETS:
                self.assertEqual((self.path/(m+'.csv')).read_text(),m)
            page.set_content('<input type=password><button>登录</button>')
            with self.assertRaises(c.LoginRequired):
                c.click(page,['足球'])
            browser.close()

    @unittest.skipUnless(c.os.getenv('BF43_TEST_BROWSER'),'optional browser test')
    def test_delayed_login(self):
        from playwright.sync_api import sync_playwright
        with sync_playwright() as pw:
            browser=pw.chromium.launch(chromium_sandbox=True)
            page=browser.new_page()
            page.route('**/*',lambda route:route.fulfill(content_type='text/html; charset=utf-8',body="""
            <input type=email><input type=password>
            <button>visibility_off</button>
            <button type=button onclick="start()">login AUTH.LOGIN_NOW</button>
            <script>
            window.calls=0;
            function start(){
              window.calls++;
              setTimeout(()=>document.body.innerHTML=
                '<button onclick="desktop()">PC 精细版 Professional Desktop Experience</button>',2800);
            }
            function desktop(){document.body.innerHTML='<button>足球</button><button>大额交易</button>'}
            </script>"""))
            with patch('builtins.input',return_value='example'),patch.object(c.getpass,'getpass',return_value='dummy'):
                c.enter(page,True)
            self.assertEqual(page.evaluate('window.calls'),1)
            browser.close()

    def test_trade_notice(self):
        text='当前会籍只能获取近 10 笔交易，是否继续？'
        self.assertTrue(c.trade_notice(text))
        self.assertTrue(c.trade_notice('會員僅可取得最近十筆交易'))
        for msg in [text+'请支付', text.replace('10','110'), '请同意', '会员交易提示']:
            self.assertFalse(c.trade_notice(msg))

    def test_earliest_export(self):
        notice = ('温馨提示\n此级别会籍只能导出最早10笔数据，要导出更多数据用于AI助手或其他个人分析程序，'
                  '请联系客服申请升级。是否继续导出当前数据？\n取消\n确认')
        self.assertTrue(c.trade_notice(notice))
        for other in ('是否确认升级？','是否继续支付？','是否继续导出当前数据并授权？'):
            self.assertFalse(c.trade_notice(notice.replace('是否继续导出当前数据？',other)))

    def test_notice_variants(self):
        msg = ("温馨提示\n\n此级别会籍只能导出最早１０笔数据，要导出更多数据用于ＡＩ助手或其它个人分析程序，"
               "请联系客服申请升级。是否继续导出当前数据？ \n\n取消\n确认")
        self.assertTrue(c.trade_notice(msg))
        self.assertTrue(c.trade_notice(msg.replace('当前','当\u200b前')))
        for extra in ['需支付费用','立即升级','授权','是否开通','购买会员','扣款','确认升级']:
            self.assertFalse(c.trade_notice(extra+msg))
        self.assertFalse(c.trade_notice(msg.replace('１０','１１０')))

    def test_football_export_notice(self):
        notice = ('温馨提示\n\n此级别会籍只能导出最早10笔数据，要导出更多数据用于AI助手或其他个人分析程序，'
                  '请联系客服申请升级。是否继续导出当前数据？\n\n取消\n确认')
        self.assertTrue(c.export_notice('足球',notice))
        self.assertFalse(c.export_notice('足球',notice.replace('继续导出当前数据','确认升级')))
        self.assertFalse(c.export_notice('足球','会员只能查看10笔交易，是否继续？'))

    def test_filter_inplay_rows(self):
        p = self.path/'大小.csv'
        p.write_text(
            '开赛时间,联赛,主队,客队,总成交量,市场,选项,价位,大额,占总成交,属性,纪录时间\n'
            '"2026/12/16, 20:00",葡超,旧主,旧客,5510,大小,大,1.7,500,9%,买,"2026/12/16, 20:25"\n'
            '"2026/12/17, 04:00",联杯,甲,乙,5510,大小,大,1.7,123,1%,买,"2026/12/16, 21:43"\n',
            encoding='utf-8-sig',
        )
        trades = c.validate_export(p, '大小', self.now)
        self.assertEqual(len(trades), 1)
        self.assertEqual(trades[0]['home'], '甲')
        self.assertEqual(len(c.validate_export(p, '大小', self.now)), 1)
