import os
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
import backup_odds as odds
import jc_polymarket_monitor as monitor
import test_v45
from collector import refresh as r, run


class Race(unittest.TestCase):
    setUp = test_v45.Refresh.setUp

    def advance(self, author="bf43@users.noreply.github.com", corrupt=False):
        base = r.git("rev-parse","HEAD")
        for market,name in r.FILES.items():
            Path(name).parent.mkdir(exist_ok=True)
            Path(name).write_bytes((self.path/(market+".csv")).read_bytes())
        if corrupt:
            Path(r.FILES["亚盘"]).write_bytes(b"")
        r.git("add","bfindex_data")
        r.git("-c","user.name=BFindex Collector","-c","user.email="+author,
              "commit","-m","data: BFindex complete snapshot")
        r.git("push","origin","main")
        return base

    def test_validated_handoff(self):
        with patch.dict(os.environ,GITHUB_OUTPUT=str(self.env),GITHUB_STEP_SUMMARY=str(self.path/"summary")):
            self.assertTrue(r.scheduled_handoff(self.advance()))
            self.assertEqual(self.env.read_text(),"handoff=1\n")

    def test_unrelated_change(self):
        with self.assertRaisesRegex(SystemExit,"其他变更"):
            r.scheduled_handoff(self.advance("someone@example.org"))

    def test_invalid_snapshot(self):
        with self.assertRaisesRegex(SystemExit,"大小异常"):
            r.scheduled_handoff(self.advance(corrupt=True))


class Providers(unittest.TestCase):
    @patch.object(monitor,"ODDS_API_KEY","dummy")
    @patch("requests.get")
    def test_unauthorized(self,get):
        game = dict(league="美职足",kickoff_ts=time.time()+5000)
        for code,label in [("INVALID_KEY","密钥无效"),("OUT_OF_USAGE_CREDITS","额度已用尽"),
                           ("secret","访问被拒")]:
            get.return_value.status_code=401
            get.return_value.headers={}
            get.return_value.json.return_value=dict(error_code=code,message="secret")
            _,cache,note=monitor.fetch_odds_api_smart([game],dict(remaining="报错 HTTP 401"))
            self.assertIn(label,note)
            self.assertNotIn("secret",note)
            self.assertEqual(cache["remaining"],"0" if code=="OUT_OF_USAGE_CREDITS" else "未知")

    @patch.dict(os.environ,dict(API_FOOTBALL_KEY="dummy",ODDS_BACKUP_CALLS="2"))
    @patch("requests.get")
    def test_account(self,get):
        get.return_value.status_code=200
        get.return_value.json.side_effect=[dict(errors={"access":"denied secret"}),
            dict(response=dict(subscription=dict(active=False)))]
        game=dict(home="西布罗姆",away="谢菲联",kickoff_ts=time.time()+5000)
        note=odds.supplement([game],lambda j:{},monitor._get_en_pair,monitor._norm_en_text)
        self.assertIn("订阅未激活",note)
        self.assertNotIn("secret",note)
        self.assertTrue(get.call_args.args[0].endswith("/status"))
        self.assertEqual(get.call_count,2)

    def test_custom_sorter(self):
        page=Mock()
        plain=Mock()
        plain.filter.return_value.count.return_value=0
        custom=Mock()
        custom.count.return_value=1
        custom.get_attribute.return_value="descending"
        page.locator.side_effect=[plain,custom]
        self.assertTrue(run.newest_first(page))
        custom.click.assert_not_called()

    @patch("collector.run.step")
    def test_custom_direction(self,step):
        page=Mock(url="https://www.tycpzs.com/")
        plain=Mock()
        plain.filter.return_value.count.return_value=0
        plain.count.return_value=0
        custom=Mock()
        header=custom.filter.return_value
        header.count.return_value=1
        header.get_attribute.side_effect=["asc","desc","desc"]
        page.locator.side_effect=[plain,plain,custom]
        self.assertTrue(run.newest_first(page))
        self.assertEqual(step.call_count,1)
        self.assertEqual(header.get_attribute.call_args.args[0],"data-sort-direction")
