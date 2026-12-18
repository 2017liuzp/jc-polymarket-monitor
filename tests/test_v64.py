import os
import unittest
from unittest.mock import Mock,patch
import backup_odds as b
import jc_polymarket_monitor as m
from test_v55 import NOW, game, response
from test_v57 import stamp


def batch():
    return [dict(league=l,kickoff_ts=NOW+left,home="尼斯",away="图卢兹")
            for l,left in zip(("法国杯","德乙","意甲","荷乙","德甲","英冠"),
                              (6840,8640,8640,14040,15840,17640))]


def cache(used=27):
    return dict(remaining=str(497-used),daily=dict(day="2026-12-18",used=used))


@patch.dict(os.environ,{},clear=True)
@patch.object(m,"ODDS_API_KEY","demo")
@patch("time.time",return_value=NOW)
@patch("requests.get")
class Budget(unittest.TestCase):
    def test_2306(self,get,clock):
        get.return_value=Mock(status_code=200,headers={},json=lambda:[])
        for trigger in ("schedule","workflow_dispatch"):
            os.environ["BF45_TRIGGER"]=trigger
            get.reset_mock()
            _,state,note=m.fetch_odds_api_smart(batch(),cache())
            self.assertEqual(state["daily"]["used"],32)
            self.assertEqual(get.call_count,5)
            self.assertTrue(all(c.kwargs["params"]["markets"]=="h2h" for c in get.call_args_list))
            self.assertIn("soccer_france_coupe_de_france",get.call_args_list[0].args[0])
            self.assertIn("荷乙",note)
            self.assertNotIn("更新5个联赛",note)
            m.fetch_odds_api_smart(batch(),state)
            self.assertEqual(get.call_count,5)

    def test_limited_batch(self,get,clock):
        get.return_value=Mock(status_code=200,headers={},json=lambda:[])
        games=batch()+[dict(league="西甲",kickoff_ts=NOW+19000)]
        m.fetch_odds_api_smart(games,cache(10))
        self.assertEqual(get.call_count,5)

    def test_borrow_once(self,get,clock):
        games=batch()[1:]
        get.return_value=Mock(status_code=200,headers={"x-requests-remaining":"464"},json=lambda:[])
        _,state,_=m.fetch_odds_api_smart(games,cache(32))
        get.assert_not_called()
        os.environ["BF45_TRIGGER"]="workflow_dispatch"
        _,state,note=m.fetch_odds_api_smart(games,state)
        self.assertEqual(state["daily"]["used"],33)
        self.assertIn("手动调用预留",note)
        self.assertEqual(get.call_count,1)
        clock.return_value=NOW+610
        m.fetch_odds_api_smart(games,state)
        self.assertEqual(get.call_count,1)

    def test_cap(self,get,clock):
        os.environ["BF45_TRIGGER"]="workflow_dispatch"
        m.fetch_odds_api_smart(batch(),cache(36))
        get.assert_not_called()

    def test_half(self,get,clock):
        g=batch()[:2]
        key=m.LEAGUE_TO_ODDS_API["法国杯"]
        ev=dict(home="OGC Nice",away="Toulouse FC",commence_ts=g[0]["kickoff_ts"],
                euro_pin=[2,3,4],euro=[2,3,4],pin_updated=stamp(NOW-40),euro_updated=stamp(NOW-50))
        c={key:dict(ts=NOW-100,events=[ev],separate_books=True)}
        missing,emergency,reserve,_=m.refresh_plan(g,c,NOW,dict(cap=36,used=27))
        self.assertFalse(emergency)
        self.assertEqual(missing,{"soccer_germany_bundesliga2"})
        self.assertEqual(reserve,1)

    def test_failed_refresh_keeps_timestamp(self,get,clock):
        g=batch()[0]
        key=m.LEAGUE_TO_ODDS_API["法国杯"]
        c=cache()
        old=dict(home="Nice",away="Toulouse",euro_pin=[2,3,4],pin_updated=stamp(NOW-5000))
        c["leagues"]={key:dict(ts=NOW-1200,events=[old],separate_books=True)}
        get.return_value=Mock(status_code=503,headers={})
        rows,state,_=m.fetch_odds_api_smart([g],c)
        self.assertEqual(rows[0]["pin_updated"],old["pin_updated"])
        self.assertEqual(state["daily"]["used"],27)
        m.fetch_odds_api_smart([g],state)
        self.assertEqual(get.call_count,1)


class Sources(unittest.TestCase):
    def test_alias_and_ambiguity(self):
        row=dict(home="[1]拜仁慕尼黑",away="云达不莱梅",asian_text="初盘")
        match=lambda rows:m.match_nowscore_odds("拜仁","不来梅",rows)["asian_text"]
        self.assertEqual(match([row]),"初盘")
        self.assertEqual(match([row,row]),"")
        self.assertEqual(match([dict(row,home="拜仁慕尼黑U21")]),"")
        self.assertEqual(match([dict(row,home="拜仁慕尼黑女足")]),"")

    @patch.dict(os.environ,{"API_FOOTBALL_KEY":"fake","BF45_TRIGGER":"workflow_dispatch"},clear=True)
    @patch("time.time",return_value=NOW)
    @patch("requests.get")
    def test_access(self,get,clock):
        denied=response([])
        denied.json.return_value={"errors":{"access":"account suspended secret"}}
        get.side_effect=[denied,denied,response([])]
        h={}
        g=game(1,8000)
        run=lambda:b.supplement([g],lambda j:{},lambda j:(j["home"],j["away"]),str.lower,h)
        self.assertIn("服务端已限制",run())
        self.assertNotIn("secret",str(h))
        self.assertIn("暂停补采",run())
        self.assertEqual(get.call_count,2)
        clock.return_value=NOW+1801
        self.assertIn("已恢复接口访问",run())
        self.assertNotIn("_access",h)
