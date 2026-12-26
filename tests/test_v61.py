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

    def test_double_chance_ev_and_observation_preserves_analysis_body(self):
        it = fixture()
        it["ai_history"] = []
        it["jc"]["had"] = [1.85, 3.40, 3.80]
        it["quant"]["probs"]["blended_1x2"] = dict(home=0.46, draw=0.28, away=0.26)
        it["quant"]["best_value_bet"] = {"market": "asian_handicap", "selection": "home(-0.5)", "ev": 0.052}
        rich_draft = (
            "【评级与倾向】★★★★主不败正路可博【内联注释】\n"
            "【筹码与资金博弈】必发主胜挂单承接良好，平博水位稳定，无机构诱上迹象。\n"
            "【实战策略与比分】建议单博防平双选，倾向小2.5球，参考比分1:0、1:1。"
        )
        # 1. Strong evidence (A-grade) unblocked directional verdict stays decoupled from Jingcai vig negative EV
        text, dec = v.guard(it, rich_draft, dict(primary_1x2="HOME_DRAW", confidence=4, risk_level="MEDIUM"))
        self.assertEqual(dec["primary_1x2"], "HOME_DRAW")
        self.assertIn("主不败合成EV", text)
        self.assertNotIn("无可核算的单项EV", text)
        self.assertIn("★★★★", text)
        self.assertNotIn("（观察）", text)
        self.assertIn("竞彩胜平负抽水偏深", text)
        self.assertIn("替代价值参考：亚盘home(-0.5) EV +5.2%", text)
        self.assertIn("【筹码与资金博弈】必发主胜挂单承接良好", text)
        self.assertIn("【实战策略与比分】", text)

        # 2. C-grade weak evidence forces observation, scrubs stake language, preserves body sections without leaking inline tags
        it_weak = fixture()
        it_weak["ai_history"] = []
        it_weak["jc"]["had"] = [1.85, 3.40, 3.80]
        it_weak["quant"]["evidence"]["grade"] = "C"
        it_weak["quant"]["probs"]["blended_1x2"] = dict(home=0.46, draw=0.28, away=0.26)
        w_text, w_dec = v.guard(it_weak, rich_draft, dict(primary_1x2="HOME_DRAW", confidence=4, risk_level="MEDIUM"))
        self.assertEqual(w_dec["confidence"], 2)
        self.assertIn("（观察）", w_text)
        self.assertNotIn("【内联注释】", w_text)
        self.assertIn("【筹码与资金博弈】必发主胜挂单承接良好", w_text)
        self.assertIn("【实战策略与比分】", w_text)
        self.assertNotIn("可博", w_text)
        self.assertNotIn("单博", w_text)

        # 3. Hard no_bet_gate (stale/warning benchmark) forces observation even on A-grade evidence
        it_nb = fixture()
        it_nb["ai_history"] = []
        it_nb["jc"]["had"] = [1.85, 3.40, 3.80]
        it_nb["quant"]["no_bet_gate"] = {"triggered": True, "reasons": ["基准报价陈旧或缺失(平博偏旧75分钟)"]}
        nb_text, _ = v.guard(it_nb, rich_draft, dict(primary_1x2="HOME_DRAW", confidence=4, risk_level="MEDIUM"))
        self.assertIn("（观察）", nb_text)
        self.assertIn("基准报价陈旧或缺失", nb_text)

    def test_handicap_respects_bivariate_lam_shared(self):
        q0 = dict(model_mode="summary_stats(espn)", goals=dict(lambda_home=1.6, lambda_away=1.2, rho=-0.05, lam_shared=0.0))
        q1 = dict(model_mode="summary_stats(espn)", goals=dict(lambda_home=1.6, lambda_away=1.2, rho=-0.05, lam_shared=0.14))
        hc0, hc1 = v.handicap(q0, "-1"), v.handicap(q1, "-1")
        # Positive shared tempo reduces Var(X - Y), increasing 0/1-goal margins and lowering 2+-goal cover rate
        self.assertLess(hc1["home"], hc0["home"])

    def test_audit_regressions_90m_aet_v67_bias_and_team_matching(self):
        import daily_review as dr
        from modeling.evaluator import evaluate_settled_records
        from modeling.data_fetchers.lineup_fatigue import estimate_motivation

        # 1. Cup AET 120m 2:1 with 90m halves (1+0) vs (0+1) must settle as 1:1 draw, never 2:1
        comp_aet = {"status": {"type": {"name": "STATUS_FINAL_AET", "detail": "Final/AET", "completed": True}}}
        hc_aet = {"score": "2", "linescores": [{"value": 1.0}, {"value": 0.0}, {"value": 1.0}, {"value": 0.0}]}
        ac_aet = {"score": "1", "linescores": [{"value": 0.0}, {"value": 1.0}, {"value": 0.0}, {"value": 0.0}]}
        self.assertEqual(dr._extract_espn_90m_score(comp_aet, hc_aet, ac_aet), ("1", "1"))
        # AET without half linescores must return None so 500.com 90m fallback is used
        self.assertIsNone(dr._extract_espn_90m_score(comp_aet, {"score": "2"}, {"score": "1"}))

        # 2. v6.7 uses frozen risk_favorite in daily_review & evaluator, and Top-1 calibration bias != 0
        self.assertEqual(dr._favorite_index({"model_version": "v6.7", "risk_favorite": "AWAY"}, [2.0, 3.2, 3.5]), 2)
        rows = [
            {"status": "settled", "result": "主胜" if i < 5 else "客胜", "model_version": "v6.7",
             "risk_favorite": "HOME", "upset_score": "60", "model_h": "0.75", "model_d": "0.15", "model_a": "0.10"}
            for i in range(15)
        ]
        ev = evaluate_settled_records(rows)
        self.assertEqual(ev["upset_high_total"], 15)
        self.assertEqual(ev["upset_high_hits"], 10)
        self.assertGreater(ev["ece_1x2"]["bias"], 0.30)
        self.assertEqual(ev["ece_1x2"]["status"], "overconfident")

        # 3. Token-boundary team matching & ESPN Women/U21 rejection
        self.assertFalse(m._en_team_match("nice", "Venice"))
        self.assertFalse(m._en_team_match("paris", "Paris FC"))
        self.assertTrue(m._en_team_match("paris", "Paris Saint-Germain"))
        self.assertFalse(m._en_team_match("inter", "Inter Miami CF"))
        self.assertFalse(m._en_team_match("ac milan", "Inter Milan"))
        espn_evs = [
            {"event_id": "w1", "title": "UEFA Women's Champions League", "home": "Arsenal Women", "home_short": "Arsenal W",
             "away": "Chelsea Women", "away_short": "Chelsea W", "home_logo": "w_h", "away_logo": "w_a"},
            {"event_id": "m1", "title": "English Premier League", "home": "Arsenal", "home_short": "Arsenal",
             "away": "Chelsea", "away_short": "Chelsea", "home_logo": "m_h", "away_logo": "m_a"},
        ]
        matched = m.match_espn_event({"league": "英超", "home": "阿森纳", "away": "切尔西", "en_home": "Arsenal", "en_away": "Chelsea"}, espn_evs)
        self.assertEqual(matched["event_id"], "m1")

        # 4. UCL Swiss table must not trigger domestic relegation_battle motivation
        fake_ucl_table = [{"team_name": f"Club{i}", "rank": i, "played": 6, "points": float(18 - i // 2), "gd": 0.0} for i in range(1, 37)]
        self.assertEqual(estimate_motivation(fake_ucl_table, "Club35", league_code="UCL")["zone"], "cup_competition")
