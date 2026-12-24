import os
import unittest
from unittest.mock import patch
import jc_polymarket_monitor as m


class AutoRunCooldownTests(unittest.TestCase):
    @patch.dict(os.environ, {"BF45_TRIGGER": "push"}, clear=True)
    def test_push_within_default_45m_is_skipped(self):
        skip, reason = m._auto_run_cooldown_skip({"_last_auto_run_ts": 10000.0}, now_ts=10000.0 + 20 * 60)
        self.assertTrue(skip)
        self.assertIn("20.0 分钟", reason)
        self.assertIn("45 分钟", reason)

    @patch.dict(os.environ, {"BF45_TRIGGER": "push"}, clear=True)
    def test_push_after_default_45m_is_allowed(self):
        skip, _ = m._auto_run_cooldown_skip({"_last_auto_run_ts": 10000.0}, now_ts=10000.0 + 46 * 60)
        self.assertFalse(skip)

    @patch.dict(os.environ, {"BF45_TRIGGER": "workflow_dispatch"}, clear=True)
    def test_manual_dispatch_never_skipped(self):
        skip, _ = m._auto_run_cooldown_skip({"_last_auto_run_ts": 10000.0}, now_ts=10000.0 + 60)
        self.assertFalse(skip)

    @patch.dict(os.environ, {"BF45_TRIGGER": "push", "AUTO_RUN_MIN_INTERVAL_MIN": "0"}, clear=True)
    def test_zero_disables_cooldown(self):
        skip, _ = m._auto_run_cooldown_skip({"_last_auto_run_ts": 10000.0}, now_ts=10000.0 + 60)
        self.assertFalse(skip)

    @patch.dict(os.environ, {"BF45_TRIGGER": "push", "AUTO_RUN_MIN_INTERVAL_MIN": "60"}, clear=True)
    def test_custom_interval_respected(self):
        skip, reason = m._auto_run_cooldown_skip({"_last_auto_run_ts": 10000.0}, now_ts=10000.0 + 50 * 60)
        self.assertTrue(skip)
        self.assertIn("60 分钟", reason)


class AhOuCrossSignalTests(unittest.TestCase):
    def test_deep_ah_low_ou_quadrant_and_divergence(self):
        jc = {"asian": "-1.25", "asian_lean": "主升盘"}
        quant = {"goals": {"expected_total": 2.15, "lambda_home": 1.55, "lambda_away": 0.60,
                           "btts_prob": 0.34, "over_under": {"total_line": 2.25}}}
        sig = m.build_ah_ou_cross_signal(jc, quant)
        self.assertEqual(sig["quadrant"], "强队深让×低总进球")
        self.assertEqual(sig["ah_line"], -1.25)
        self.assertEqual(sig["expected_total"], 2.15)
        self.assertTrue(any("深让低总进球背离" in d for d in sig.get("divergence", [])))

    def test_shallow_ah_high_ou_quadrant(self):
        jc = {"asian": "-0.25"}
        quant = {"goals": {"expected_total": 3.05, "lambda_home": 1.65, "lambda_away": 1.40,
                           "btts_prob": 0.64, "over_under": {"total_line": 2.75}}}
        sig = m.build_ah_ou_cross_signal(jc, quant)
        self.assertEqual(sig["quadrant"], "平手浅让×高总进球")
        self.assertTrue(any("开放对攻" in d for d in sig.get("divergence", [])))

    def test_deep_ah_high_ou_quadrant(self):
        jc = {"asian": "主让1.5"}
        quant = {"goals": {"expected_total": 3.20, "over_under": {"total_line": 3.0}}}
        sig = m.build_ah_ou_cross_signal(jc, quant)
        self.assertEqual(sig["quadrant"], "强队深让×高总进球")
        self.assertEqual(sig["ah_line"], -1.5)

    def test_level_ah_low_ou_quadrant(self):
        jc = {"asian": "平手"}
        quant = {"goals": {"expected_total": 2.10, "over_under": {"total_line": 2.25}}}
        sig = m.build_ah_ou_cross_signal(jc, quant)
        self.assertEqual(sig["quadrant"], "平手浅让×低总进球")
        self.assertEqual(sig["ah_line"], 0.0)

    def test_empty_returns_none(self):
        self.assertIsNone(m.build_ah_ou_cross_signal({}))

    def test_1xbet_prefix_nowscore_and_no_jc_goalline_false_deep_ah(self):
        # '1xBet' digit '1' must NOT pollute -0.25 into +1.0
        self.assertEqual(m._parse_signed_ah_line("1xBet：主(-0.25) 1.90 | 客 1.95"), -0.25)
        # Nowscore positive Chinese line 1/1.5 means home -1.25
        self.assertEqual(m._parse_signed_ah_line("初(1/1.5 | 0.90/0.95) -> 即(1/1.5 | 1.03/0.83)"), -1.25)
        # Pick'em match with only Jingcai integer goal_line=-1 must NOT be misclassified as 强队深让
        jc_shallow = {
            "goal_line": "-1",
            "ns_asian": "初(0/0.5 | 0.92/0.96) -> 即(0/0.5 | 0.95/0.93)",
        }
        quant = {"goals": {"expected_total": 2.15, "over_under": {"total_line": 2.25}}}
        sig = m.build_ah_ou_cross_signal(jc_shallow, quant)
        self.assertEqual(sig["ah_line"], -0.25)
        self.assertEqual(sig["quadrant"], "平手浅让×低总进球")
        # BFindex ah_top fallback works when asian/ns_asian are absent
        jc_bfi = {"goal_line": "-1", "bfindex": {"ah_top": [{"line": "0"}]}}
        sig2 = m.build_ah_ou_cross_signal(jc_bfi, quant)
        self.assertEqual(sig2["ah_line"], 0.0)
        self.assertEqual(sig2["quadrant"], "平手浅让×低总进球")

    def test_trade_rule_includes_causal_boundary(self):
        self.assertIn("价格重定价", m.TRADE_RULE)
        self.assertIn("ah_ou_cross", m.TRADE_RULE)


class FiveStateAndNoBetGateTests(unittest.TestCase):
    def test_calc_asian_fair_odds_and_ev_handbook_examples(self):
        from modeling.devig import calc_asian_ev, calc_asian_fair_odds
        # Handbook p.20: -0.25 with P_W=0.5019, P_HL=0.2445, P_L=0.2536 -> O_fair ~= 1.75
        fair = calc_asian_fair_odds(p_win=0.5019, p_half_win=0.0, p_half_loss=0.2445, p_loss=0.2536)
        self.assertAlmostEqual(fair, 1.7489, places=3)
        self.assertLess(calc_asian_ev(1.70, 0.5019, 0.0, 0.2445, 0.2536), 0.0)
        self.assertGreater(calc_asian_ev(1.80, 0.5019, 0.0, 0.2445, 0.2536), 0.0)
        # Handbook p.21: Over 2.75 with P_W=0.2969, P_HW=0.2216, P_L=0.4815 -> O_fair ~= 2.18
        fair_ou = calc_asian_fair_odds(p_win=0.2969, p_half_win=0.2216, p_half_loss=0.0, p_loss=0.4815)
        self.assertAlmostEqual(fair_ou, 2.1810, places=3)

    def test_dixon_coles_five_state_ah_and_ou_sum_to_one(self):
        from modeling.dixon_coles import build_score_matrix, derive_asian_handicap_from_matrix, derive_over_under_from_matrix
        mat = build_score_matrix(1.65, 1.10, rho=0.0)
        ah = derive_asian_handicap_from_matrix(mat, -0.75, home_odds=2.05, away_odds=1.85)
        self.assertGreater(ah["home_half_win_prob"], 0.15)
        self.assertEqual(ah["home_half_loss_prob"], 0.0)
        total_ah = (ah["home_full_win_prob"] + ah["home_half_win_prob"] +
                    ah["home_exact_push_prob"] + ah["home_half_loss_prob"] + ah["home_full_loss_prob"])
        self.assertAlmostEqual(total_ah, 1.0, places=4)

        ou = derive_over_under_from_matrix(mat, 2.75, over_odds=2.25, under_odds=1.70)
        self.assertGreater(ou["over_half_win_prob"], 0.15)
        self.assertAlmostEqual(ou["over_fair_odds"], 2.18, delta=0.03)
        total_ou = (ou["over_full_win_prob"] + ou["over_half_win_prob"] +
                    ou["over_exact_push_prob"] + ou["over_half_loss_prob"] + ou["over_full_loss_prob"])
        self.assertAlmostEqual(total_ou, 1.0, places=4)

    def test_no_bet_gate_and_ou_value_bet(self):
        from modeling.signal_engine import _pick_best_value_bet, evaluate_no_bet_gate
        vb = _pick_best_value_bet({}, {"over_under": {"total_line": 2.75, "over_ev": 0.06, "under_ev": -0.04}})
        self.assertIsNotNone(vb)
        self.assertEqual(vb["market"], "over_under")
        self.assertEqual(vb["selection"], "over(2.75)")

        gate_low_ev = evaluate_no_bet_gate({"grade": "C"}, None, vb, pm_vol=0.0, price_warning="Pinnacle过期")
        self.assertTrue(gate_low_ev["triggered"])
        self.assertEqual(gate_low_ev["action"], "放弃/仅观察")
        self.assertGreaterEqual(len(gate_low_ev["reasons"]), 2)

        gate_low_liq = evaluate_no_bet_gate({"grade": "A"}, None, {"market": "polymarket", "ev": 0.08}, pm_vol=120.0)
        self.assertTrue(gate_low_liq["triggered"])
        self.assertTrue(any("流动性不足" in r for r in gate_low_liq["reasons"]))

        gate_ok = evaluate_no_bet_gate({"grade": "A"}, {"warnings": []}, vb, pm_vol=2000.0)
        self.assertFalse(gate_ok["triggered"])

    def test_quant_email_html_renders_no_bet_quadrant_and_five_state(self):
        from modeling.monitor_adapter import build_quant_html
        quant = {
            "source_label": "市场反演 · 平博",
            "probs": {"blended_1x2": {"home": 0.62, "draw": 0.23, "away": 0.15}},
            "goals": {
                "lambda_home": 1.60, "lambda_away": 0.60, "expected_total": 2.20,
                "over_under": {
                    "total_line": 2.25, "over_prob": 0.44, "over_full_win_prob": 0.36,
                    "over_half_win_prob": 0.0, "over_half_loss_prob": 0.22, "over_fair_odds": 2.15,
                },
                "asian_handicap": {
                    "home_handicap": -1.25, "home_win_prob": 0.42, "away_win_prob": 0.58,
                    "home_full_win_prob": 0.34, "home_half_win_prob": 0.0, "home_half_loss_prob": 0.26,
                    "home_full_loss_prob": 0.40, "home_fair_odds": 2.38, "away_fair_odds": 1.72,
                },
            },
            "evidence": {"grade": "C", "label": "单源"},
            "no_bet_gate": {"triggered": True, "action": "放弃/仅观察", "reasons": ["证据等级偏低(C级)"]},
            "best_value_bet": {"market": "over_under", "selection": "over(2.25)", "ev": 0.05, "kelly": 0.0, "suppressed_by_no_bet": True},
            "upset_alert": {"score": 15, "level": "LOW", "favorite": "home", "reasons": []},
        }
        html = build_quant_html(quant)
        self.assertIn("⛔ 建议放弃/观察", html)
        self.assertIn("⛔ No-Bet 放弃门控：证据等级偏低(C级)", html)
        self.assertIn("No-Bet已抑制仓位", html)
        self.assertIn("大小球 大2.25球", html)
        self.assertIn("深让×低总球·防赢球输盘", html)
        self.assertIn("全赢<b>34.0%</b>", html)

    def test_plain_guide_removed_from_quant_email_html(self):
        from modeling.monitor_adapter import build_quant_html
        quant = {
            "source_label": "基本面融合 · Pinnacle",
            "probs": {
                "blended_1x2": {"home": 0.399, "draw": 0.274, "away": 0.327},
                "fundamental_1x2": {"home": 0.305, "draw": 0.256, "away": 0.439},
            },
            "goals": {
                "lambda_home": 1.32, "lambda_away": 1.62, "expected_total": 2.94,
                "over_under": {"total_line": 2.5, "over_prob": 0.565},
            },
            "evidence": {"grade": "A", "label": "高"},
            "no_bet_gate": {"triggered": False, "action": "可进入研判", "reasons": []},
            "best_value_bet": {"market": "asian_handicap", "selection": "away(-0.25)", "ev": 0.289, "kelly": 0.03},
            "microstructure": {"betfair_lob": {"composite": {"home": 0.87, "away": -0.10}}, "liquidity_guard": {"is_thin_market": False}},
            "upset_alert": {"score": 36, "level": "MEDIUM", "favorite": "home", "reasons": ["基本面看淡强队"]},
        }
        html = build_quant_html(quant)
        self.assertNotIn("白话解读与建议方向", html)
