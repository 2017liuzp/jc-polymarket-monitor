import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
from collector import run as c, watch


class Recovery(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.pause = self.root/"paused"
        self.status = self.root/"status"
        state = patch.object(c,"STATE",self.root)
        state.start()
        self.addCleanup(state.stop)

    def test_scope(self):
        for name in ("亚盘_竞彩赛事_20261218.csv", "亞盤-競彩賽事-2026-12-18.CSV",
                     "亚指 竞彩赛事 123 (1).csv","亚盘＿竞彩赛事.csv"):
            self.assertTrue(c.export_name_ok(name,"亚盘"),name)
        for name in ("标盘_竞彩赛事_123.csv","亚盘_全部赛事_123.csv","亚盘_非竞彩赛事_123.csv",
                     "亚盘_竞彩赛事_今日赛事.csv","亚盘_竞彩赛事_1.csv.exe","亚盘_竞彩赛事_../a.csv"):
            self.assertFalse(c.export_name_ok(name,"亚盘"),name)

    def test_reselection(self):
        wrong = Mock(suggested_filename="亚盘_全部赛事_1.csv")
        good = Mock(suggested_filename="亚盘_竞彩赛事_2.csv")
        with patch.object(c,"MARKETS",("亚盘",)),patch.object(c,"click"),patch.object(c,"select_competition"),patch.object(c,"confirm_trade"), \
             patch.object(c,"download_market",side_effect=[wrong,good,wrong,wrong]) as fetch:
            c.export(Mock(),self.root)
            good.save_as.assert_called_once()
            with self.assertRaises(c.ExportMismatch):
                c.export(Mock(),self.root)
            wrong.save_as.assert_not_called()
            self.assertEqual(fetch.call_count,4)

    def test_midnight(self):
        d = Mock(suggested_filename="亚盘_竞彩赛事_1.csv")
        with patch.object(c,"click"),patch.object(c,"select_competition"),patch.object(c,"confirm_trade"), \
             patch.object(c,"business_day",side_effect=[17,18]),patch.object(c,"download_market",return_value=d):
            with self.assertRaises(c.MidnightChange):
                c.export(Mock(),self.root)
            d.save_as.assert_not_called()

    def test_backoff_and_recovery(self):
        with patch.object(c,"collect",side_effect=[c.ExportMismatch("亚盘 导出文件名或筛选条件不符")]*4+[None]) as collect, \
             patch.object(c,"validate",return_value=[c.time.time()+7200]),patch.object(c,"publish",return_value="ok") as publish:
            for mins in (10,20,30,60):
                with self.assertRaises(SystemExit):
                    c.run_job("once",self.pause,self.status)
                self.assertFalse(self.pause.exists())
                record = json.loads(self.status.read_text())
                self.assertAlmostEqual(record["next"]-c.time.time(),mins*60,delta=3)
                self.assertEqual(record["detail"],"filter_asian")
                publish.assert_not_called()
            c.run_job("once",self.pause,self.status)
            publish.assert_called_once()
            self.assertNotIn("failures",json.loads(self.status.read_text()))

    @patch("collector.heartbeat.report")
    @patch("collector.refresh.pending",return_value=None)
    def test_login_pause(self,pending,report):
        with patch.object(c,"collect",side_effect=c.LoginRequired("请登录")),patch.object(c,"time") as clock:
            clock.time.return_value = c.datetime(2026,12,18,11,10,tzinfo=c.bf.BJ_TZ).timestamp()
            with (self.root/"lock").open("w") as lock, self.assertRaises(SystemExit):
                c.run_locked("timer",lock)
        self.assertTrue(self.pause.exists())
        report.assert_called_once_with(self.root,"paused","login","")

    def test_alert(self):
        state=dict(time=100,incident=99,code="failed",detail="filter_asian",run="123")
        with patch.dict(os.environ,{"FAILED_RUN":"123"}),patch("subprocess.check_output",return_value=json.dumps(state)),patch.object(watch.time,"time",return_value=110):
            self.assertIn("亚盘导出",watch.check()[1])
            os.environ["FAILED_RUN"]="124"
            self.assertNotIn("筛选",watch.check()[1])
