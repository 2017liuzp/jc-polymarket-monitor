import os
import time
import unittest
from unittest.mock import patch
import test_collector
import ai_channels
import backup_odds
import jc_polymarket_monitor as m
from collector import run


class Guard(unittest.TestCase):
    def setUp(self):
        self.trade=dict(option="Perth Glory FC 1.25",market="亚盘",amount=5247,
                        side="卖",record_ts=9100,kickoff_ts=20000)
        self.j=dict(match_num="周五001",key="s",bf_big_trades=[self.trade])
        self.claim="周五001 悉尼FC：BF亚盘-0.75档珀斯受让84%资金且临场见$5247大卖单，PM主胜卖压重。"

    def test_claims(self):
        data={"s":{"text":self.claim,"confidence":4},"_strategies":{"风险避坑":self.claim,
              "稳胆":{"reason":self.claim}}}
        m.check_trade_claims(data,[{"jc":self.j}],10000)
        self.assertEqual(data["s"]["confidence"],4)
        for txt in (data["s"]["text"],data["_strategies"]["风险避坑"],data["_strategies"]["稳胆"]["reason"]):
            self.assertIn("Perth Glory FC 1.25 卖 $5,247",txt)
            self.assertNotIn("0.75",txt)
            self.assertIn("PM主胜卖压重",txt)

    def test_ambiguous_and_expired(self):
        for games,now in [([self.j],14000),([self.j,self.j],10000),
                          ([dict(self.j,bf_big_trades=[self.trade,dict(self.trade,option="other")])],10000)]:
            self.assertNotIn("$",m.checked_trade_text(self.claim,games,now))
        self.assertNotIn("$",m.checked_trade_text("周五002 亚盘大单$5247",[self.j],10000))
        self.assertEqual("PM大单$100",m.checked_trade_text("PM大单$100",[self.j],10000))

    def test_badges(self):
        html=m.source_badges([dict(jc=dict(euro=[2,3,4]))],"额度已用尽 · 补采异常","DEEPSEEK HTTP 402",1)
        for s in ("平博 0/1","综合欧赔 1/1","PM三项 1/1","计费异常","补采受限","额度用尽"):
            self.assertIn(s,html)

    @patch.object(m,"ODDS_API_KEY","demo")
    @patch("requests.get")
    def test_quota(self,get):
        get.return_value.status_code=401
        get.return_value.headers={}
        get.return_value.json.return_value={"error_code":"OUT_OF_USAGE_CREDITS"}
        games=[dict(league="美职足",kickoff_ts=time.time()+5000)]
        _,cache,_=m.fetch_odds_api_smart(games,{})
        self.assertIn("暂停探测",m.fetch_odds_api_smart(games,cache)[2])
        self.assertEqual(get.call_count,1)
        cache["quota_retry"]=time.time()-1
        m.fetch_odds_api_smart(games,cache)
        self.assertEqual(get.call_count,2)

    @patch.dict(os.environ,{"API_FOOTBALL_KEY":"demo","ODDS_BACKUP_CALLS":"2"},clear=True)
    @patch("requests.get")
    def test_denial(self,get):
        get.return_value.status_code=200
        get.return_value.json.return_value={"errors":{"access":"private"}}
        game=dict(home="西布罗姆",away="谢菲联",kickoff_ts=time.time()+5000)
        args=([game],lambda j:{},m._get_en_pair,m._norm_en_text,{})
        self.assertIn("出口IP",backup_odds.supplement(*args))
        self.assertIn("暂停补采",backup_odds.supplement(*args))
        self.assertEqual(get.call_count,2)

    @patch.dict(os.environ,{"DEEPSEEK_API_KEY":"demo"},clear=True)
    @patch("requests.post")
    def test_balance(self,post):
        post.return_value.status_code=402
        c=ai_channels.Channels()
        self.assertIn("余额不足",c.post("DEEPSEEK","/chat/completions",{},c.deadline)[1])
        self.assertIn("DEEPSEEK",c.disabled)


class Compare(unittest.TestCase):
    setUp=test_collector.Collector.setUp

    def test_missing_in_same_minute(self):
        stamp=self.now-120
        with patch("builtins.print") as log:
            run.compare_latest(self.path,"亚盘",stamp,[stamp,stamp,stamp,stamp-60])
            self.assertIn("多2笔",str(log.call_args))
