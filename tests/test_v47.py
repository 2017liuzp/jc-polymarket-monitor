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
        with patch.object(c,'trade_control',side_effect=[(Mock(),'false'),(Mock(),'true')]),patch.object(c,'click') as click:
            c.confirm_trade(page,'亚盘')
            click.assert_called_once_with(page,c.ALIASES['亚盘'])
        with patch.object(c,'trade_control',return_value=(Mock(),'false')),patch.object(c,'click'):
            with self.assertRaises(c.ExportMismatch):
                c.confirm_trade(page,'亚盘')

    def test_prefer_tabs(self):
        cell,tab = Mock(),Mock()
        cell.evaluate.return_value = (0,None)
        tab.evaluate.return_value = (55,"true")
        page = Mock()
        page.get_by_text.return_value.all.return_value = [cell,tab]
        self.assertEqual(c.trade_control(page,["亚盘"]),(tab,"true"))
        cell.evaluate.return_value = (55,"false")
        with self.assertRaises(c.ExportMismatch):
            c.trade_control(page,["亚盘"])
