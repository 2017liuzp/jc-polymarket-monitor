import json
import unittest
from unittest.mock import patch
import jc_polymarket_monitor as m
import verdict_v61 as v
from gsheets_manager import estimate_strategy
from test_v42 import reply
from test_v58 import validate, sample


def fixture():
    it = sample(1,.55,"A")
    it["quant"]["model_mode"] = "summary_stats(espn)"
    it["jc"].update(key="a",web_injury_status="known",anchor_source="Pinnacle",
                    anchor_feed="main",pin_factor=dict(pin_probs=[54,22,24]))
    it.update(cross_review=True,ai_history=[dict(accepted=dict(side="DRAW_AWAY",
              mode="summary_stats(espn)",model=[50,25,25],source="Pinnacle",
              feed="main",price=[50,25,25],risk="LOW",stars=2))])
    return it


def run_guard(item, side="HOME"):
    return v.guard(item,"【评级与倾向】【观点微调】★★★★主胜正路可博",
                   dict(primary_1x2=side,confidence=4,risk_level="MEDIUM"))


class Decisions(unittest.TestCase):
    def test_nice_repeat(self):
        it=fixture()
        it["quant"]["evidence"]["grade"]="C"
        it["jc"]["had"]=[2.11,3.06,2.95]
        it["quant"]["probs"]["blended_1x2"]=dict(home=.446503,draw=.252274,away=.301223)
        it["ai_history"]=[dict(dir="客不败",stars="★★")]
        for _ in range(2):
            text,decision=run_guard(it)
            self.assertIn("反转待核",text)
            self.assertIn("-5.79%",text)
            self.assertNotIn("可博",text)
            self.assertNotIn("primary_1x2",decision)
            self.assertFalse(validate([it])[0])
            it["ai_history"].append(dict(accepted=it["accepted"],dir="未判定"))

    def test_confirmed(self):
        text,d=run_guard(fixture())
        self.assertIn("方向反转",text)
        self.assertIn("风险升级",text)
        self.assertIn("5.0个百分点",text)
        self.assertNotIn("微调",text)
        self.assertEqual(d["primary_1x2"],"HOME")

    def test_one_condition_missing(self):
        for field,value in (("price",[54,22,24]),("model",[55,20,25]),("mode","other"),("feed","other")):
            it=fixture()
            it["ai_history"][0]["accepted"][field]=value
            self.assertIn("反转待核",run_guard(it)[0])
        it=fixture()
        it["cross_review"]=False
        self.assertIn("反转待核",run_guard(it)[0])

    def test_grade_and_anchor(self):
        it=fixture()
        it["ai_history"]=[]
        it["quant"]["evidence"]["grade"]="C"
        text,d=run_guard(it)
        self.assertEqual(d["confidence"],2)
        self.assertNotIn("★★★",text)
        self.assertNotIn("可博",text)
        it["quant"]["evidence"]["grade"]="A"
        it["jc"]["pin_factor"]["jc_evs"]=[-3,2,5]
        self.assertIn("估值分歧",run_guard(it)[0])

    def test_overlap(self):
        it=fixture()
        self.assertIn("观点微调",run_guard(it,"DRAW")[0])

    def test_report(self):
        info=dict(previous="DRAW_AWAY",proposed="HOME",change="方向反转")
        report=v.reversal_report([(info,"主胜"),(dict(info,change="反转待核"),"平局")])
        self.assertEqual(report,dict(accepted=1,held=1,old_hits=0,new_hits=1))

    def test_combo_cannot_hide_a_negative_leg(self):
        rows = [sample(1,.75),sample(2,.45)]
        accepted, html = validate(rows)
        self.assertFalse(accepted)
        self.assertIn("单项EV未达正值",html)

    def test_matrix(self):
        q=fixture()["quant"]
        q["goals"]=dict(lambda_home=1.4,lambda_away=1.4,rho=-.06)
        minus,plus=v.handicap(q,"-1"),v.handicap(q,"+1")
        self.assertAlmostEqual(sum(minus.values()),1)
        self.assertAlmostEqual(minus["home"],plus["away"])
        self.assertGreater(plus["home"],minus["home"])
        leg=dict(match_num="1",goal_line="+1",pool="hhad",odd=2,pick="让胜")
        self.assertAlmostEqual(estimate_strategy([leg],{"1":q})[0],plus["home"]*2-1)
        for line in ("",0,"-0.25",None):
            self.assertIsNone(v.handicap(q,line))
        q["model_mode"]="market_implied(1X2)"
        self.assertIsNone(estimate_strategy([leg],{"1":q})[0])

    def test_json(self):
        self.assertEqual(m._parse_review('{"a":"x,}",}')["a"],"x,}")
        for raw in ('{,}','{"a":1,,}','{"a":1,"a":2,}','{"a":1,'):
            self.assertIsNone(m._parse_review(raw))

    @patch.dict("os.environ",{"DEEPSEEK_API_KEY":"d","DASHSCOPE_API_KEY":"q"},clear=True)
    @patch("requests.post")
    def test_explicit_review(self,post):
        for confirmed in ({},{"a":"HOME"}):
            it=fixture()
            it.pop("cross_review")
            draft={"a":{"text":"【评级与倾向】主胜","primary_1x2":"HOME"}}
            post.side_effect=[reply(json.dumps(draft)),reply(json.dumps(dict(
                revised_verdicts={},revised_strategies={},confirmed_directions=confirmed)))]
            with patch.object(m,"_build_match_brief",return_value=dict(key="a",signal_tags=["test"])):
                m.fetch_batch_analysis([it])
            self.assertEqual(it["cross_review"],bool(confirmed))
