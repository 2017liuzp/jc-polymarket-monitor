import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch
from collector import run, window
import jc_polymarket_monitor as monitor


def bj(hour, minute=0):
    return datetime(2026,12,19,hour,minute,tzinfo=window.BJ)


class Window(unittest.TestCase):
    def test_boundaries(self):
        for stamp,expected in [(bj(0),False),(bj(10,59),False),(bj(11),True),
                               (bj(22,59),True),(bj(23),False),(bj(23,59),False)]:
            self.assertEqual(window.is_open(stamp.astimezone(timezone.utc)),expected)
        self.assertEqual(window.next_check(bj(22),bj(23).timestamp()),bj(11).timestamp()+86400)

    def test_timer(self):
        with tempfile.TemporaryDirectory() as d, patch.object(run,"collect") as collect, \
                patch.object(run,"STATE",Path(d)), patch.object(run,"time") as clock, \
                patch.object(run,"validate",return_value=[]):
            for t in [bj(1),bj(10,59),bj(23)]:
                clock.time.return_value=t.timestamp()
                run.run_job("timer",Path(d)/"pause",Path(d)/"status")
            collect.assert_not_called()
            clock.time.return_value=bj(11).timestamp()
            run.run_job("timer",Path(d)/"pause",Path(d)/"status")
            collect.assert_called_once()

    def test_crossing_cutoff(self):
        with tempfile.TemporaryDirectory() as d, patch.object(run,"collect"), \
                patch.object(run,"STATE",Path(d)), patch.object(run,"time") as clock, \
                patch.object(run,"publish") as publish:
            clock.time.side_effect=[bj(22,59).timestamp(),bj(23).timestamp()]
            run.run_job("timer",Path(d)/"pause",Path(d)/"status")
            publish.assert_not_called()

    @patch.dict("os.environ",{"BF45_TRIGGER":"push"},clear=True)
    def test_late_push(self):
        with patch.object(monitor,"datetime") as clock, patch.object(monitor,"load_snapshot") as load:
            clock.now.return_value=bj(23)
            monitor.main()
            load.assert_not_called()
            with patch.dict("os.environ",{"BF45_TRIGGER":"workflow_dispatch"}):
                self.assertFalse(monitor.outside_window())

    @patch.dict("os.environ",{"BF45_TRIGGER":"push"},clear=True)
    def test_issue(self):
        class Clock(datetime):
            @classmethod
            def now(cls,tz=None):
                return bj(20)
        def row(number,stamp):
            return f'<tr data-homesxname="甲" data-awaysxname="乙" data-matchnum="{number}" data-matchtime="{stamp}"></tr>'
        later=row("周日001","2026-12-20 14:00")
        current=row("周六009","2026-12-20 01:00")
        with patch.object(monitor,"datetime",Clock),patch.object(monitor,"fetch_html") as fetch:
            fetch.return_value=(later+current+row("周六001","2026-12-19 19:00"),None)
            games,day,date,*_=monitor.fetch_jc_today()
            self.assertEqual(([x["match_num"] for x in games],day,date),(["周六009"],"周六","2026-12-19"))
            fetch.return_value=(later,None)
            self.assertEqual(monitor.fetch_jc_today()[0],[])
