import json
import unittest
from unittest.mock import patch

import backup_odds as b
import gsheets_manager as sheets
import jc_polymarket_monitor as m
from test_v42 import reply
from test_v55 import NOW, game, book, fixtures, response
from test_v57 import stamp
from test_v58 import sample


def prices(age, ids=(1,2,3,4)):
    return dict(fixture=dict(id=1),update=stamp(NOW-age),bookmakers=[book(i) for i in ids])


class Quotes(unittest.TestCase):
    @patch.dict("os.environ",{"API_FOOTBALL_KEY":"mock","ODDS_BACKUP_CALLS":"2"},clear=True)
    @patch("time.time",return_value=NOW)
    @patch("requests.get")
    def test_observation_only(self,get,clock):
        for age in (3600,98*60,102*60):
            g=game(1,6000)
            get.side_effect=[response(fixtures([g])),response([prices(age)])]
            status=b.supplement([g],lambda j:{},lambda j:(j["home"],j["away"]),str.lower,{})
            self.assertIn("补齐平博0场",status)
            self.assertIn("平博旧报价仅观察1场",status)
            self.assertIn("综合欧赔旧报价仅观察1场",status)
            m.select_quotes(g,{},NOW)
            m.apply_price_quality(g,NOW)
            self.assertEqual(g["price_quality"]["valid_count"],0)
            self.assertTrue(g["raw_pin"] and g["raw_consensus"])

    def test_unsorted(self):
        for rows in ([prices(60),prices(6300,(1,2,3,4,5))],[prices(6300,(1,2,3,4,5)),prices(60)]):
            pin,median,oldest=b._quotes_with_time(rows,1,NOW)
            self.assertEqual((pin[1],median,oldest),(stamp(NOW-60),[2.2,3.2,4.2],NOW-60))

    def test_newer_observation(self):
        g=dict(backup_pin=[3,4,5],pin_updated=stamp(NOW-3900))
        m.select_quotes(g,dict(euro_pin=[2,3,4],pin_updated=stamp(NOW-7000)),NOW)
        self.assertEqual(g["euro_pin"],[3,4,5])
        m.apply_price_quality(g,NOW)
        self.assertIsNone(g["euro_pin"])

    def test_skew(self):
        jc=dict(backup_pin=[2,3,4],pin_updated=stamp(NOW-60),backup_euro=[2,3,4],
                backup_euro_updated=stamp(NOW-2000))
        self.assertTrue(m.needs_extra_consensus(jc,{},NOW))
        jc["euro_pin"]=jc["backup_pin"]
        self.assertFalse(m.compatible_extra(jc,([2,3,4],stamp(NOW-2000)),NOW))
        self.assertTrue(m.compatible_extra(jc,([2,3,4],stamp(NOW-120)),NOW))

    def test_pm(self):
        it=dict(jc={"match_num":"周五005"},pm=dict(by_side={k:dict(prob=30,vol=359) for k in m.market.SIDES}))
        self.assertIn("成交不足",m.coverage_details([it])[1])


class Diagnostics(unittest.TestCase):
    def test_each_leg(self):
        item=sample(1)
        legs=[dict(match_num="1",pick="胜"),dict(match_num="1",pick="平"),
              dict(match_num="2",pick="负"),dict(match_num="1",pick="bad")]
        selected,html=sheets.validate_and_build_strategies([item],{"二串≥3.0":dict(legs=legs)})
        self.assertFalse(selected)
        for reason in ("同场重复","不在本轮临场名单","选项无法识别","需2场，有效1场"):
            self.assertIn(reason,html)
            self.assertIn(reason,item["strategy_blocks"][0]["reason"])

    @patch.dict("os.environ",{"DASHSCOPE_API_KEY":"q"},clear=True)
    @patch("requests.post")
    def test_split_and_verify(self,post):
        games=[dict(jc=dict(key=i,match_num=i,web_injury_status="known")) for i in ("a","b")]
        draft={i:dict(text="【评级与倾向】主胜",primary_1x2="HOME") for i in ("a","b")}
        draft["_strategies"]={"稳胆":"空仓"}
        bad=dict(revised_verdicts={"a":dict(text="【评级与倾向】字段缺失")},revised_strategies={})
        ok=reply(json.dumps(dict(revised_verdicts={},revised_strategies={})))
        post.side_effect=[reply(json.dumps(draft)),reply("{"),reply(json.dumps(bad)),ok,ok,ok]
        with patch.object(m,"_build_match_brief",side_effect=lambda it:dict(key=it["jc"]["key"],signal_tags=["x"])):
            data,status=m.fetch_batch_analysis(games)
        self.assertIn("拆分单场复核恢复2场",status)
        self.assertEqual(post.call_count,6)
        self.assertEqual(data["a"]["primary_1x2"],"HOME")
        for it in games:
            self.assertIn("review_trace",it)

    def test_nowscore(self):
        item=dict(jc=dict(match_num="周五006",home="拜仁",away="不来梅"))
        self.assertIn("无匹配对阵",m.nowscore_gaps([item],[dict(home="不来梅",away="拜仁")]))
        self.assertIn("匹配行缺盘口",m.nowscore_gaps([item],[dict(home="拜仁慕尼黑",away="不来梅")]))
        item["jc"]["ns_asian"]="有记录"
        self.assertEqual(m.nowscore_gaps([item],[]),"")

    @patch.dict("os.environ",{"DASHSCOPE_API_KEY":"q","AI_MAX_CALLS":"3"},clear=True)
    @patch("requests.post")
    def test_budget(self,post):
        games=[dict(jc=dict(key=i,match_num=i,web_injury_status="known")) for i in ("a","b")]
        draft={i:dict(text="【评级与倾向】主胜",primary_1x2="HOME") for i in ("a","b")}
        post.side_effect=[reply(json.dumps(draft)),reply("{"),reply("{")]
        with patch.object(m,"_build_match_brief",side_effect=lambda it:dict(key=it["jc"]["key"],signal_tags=["x"])):
            data,status=m.fetch_batch_analysis(games)
        self.assertEqual(post.call_count,3)
        self.assertIn("保留初判",status)
        self.assertNotIn("复核通过",status)
        self.assertEqual(data,draft)
