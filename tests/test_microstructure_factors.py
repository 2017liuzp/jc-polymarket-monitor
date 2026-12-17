"""Unit tests for Kaunitz (2017), Franck (2010), and Betfair LOB microstructure factors."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from bfindex_csv_parser import summarize_std_big_trades
from modeling.microstructure_factors import (
    calc_betfair_commission_parity,
    calc_betfair_liquidity_guard,
    calc_betfair_lob_imbalance,
    calc_exchange_bookie_spread,
    calc_kaunitz_factor,
    detect_betfair_turnover_signals,
    evaluate_microstructure_factors,
)
from modeling.monitor_adapter import build_quant_ai_brief, build_quant_html, run_prematch_quant


class TestMicrostructureFactors(unittest.TestCase):
    def test_kaunitz_cross_market_outlier(self) -> None:
        sharp = {"home": 0.40, "draw": 0.27, "away": 0.33}
        # JC away odds 3.35 => EV = 0.33 * 3.35 - 1 = +10.55% >= +5%
        res = calc_kaunitz_factor(sharp, jc_odds=(1.92, 3.22, 3.35))
        self.assertIsNotNone(res)
        self.assertEqual(res["market"], "竞彩")
        self.assertEqual(res["side"], "away")
        self.assertTrue(res["is_signal"])
        self.assertGreater(res["ev"], 0.10)

    def test_franck_exchange_vs_bookie_spread(self) -> None:
        # Bookie thinks home 45%, Betfair prices imply away is much stronger (home 38%)
        bookie = {"home": 0.45, "draw": 0.27, "away": 0.28}
        res = calc_exchange_bookie_spread(bf_prices=(2.60, 3.40, 2.75), bookie_probs=bookie)
        self.assertIsNotNone(res)
        self.assertEqual(res["lead_side"], "away")
        self.assertEqual(res["fade_side"], "home")
        self.assertEqual(res["signal"], "exchange_leads")
        self.assertGreater(res["lead_diff"], 0.05)

    def test_betfair_lob_and_big_ofi(self) -> None:
        bf_sides = [
            {"key": "主", "bid_vol": 1000, "ask_vol": 4000},  # LOB OBI = -0.60
            {"key": "平", "bid_vol": 2000, "ask_vol": 2000},  # 0.00
            {"key": "客", "bid_vol": 5000, "ask_vol": 1000},  # +0.67
        ]
        big_std = {"home": {"buy": 0, "sell": 100000}, "draw": {"buy": 0, "sell": 0}, "away": {"buy": 50000, "sell": 0}}
        res = calc_betfair_lob_imbalance(bf_sides, big_std)
        self.assertIsNotNone(res)
        self.assertEqual(res["strongest_sell"], "home")
        self.assertLess(res["strongest_sell_val"], -0.80)
        self.assertEqual(res["strongest_buy"], "away")
        self.assertGreater(res["strongest_buy_val"], 0.80)

    def test_end_to_end_adapter_renders_microstructure(self) -> None:
        jc = {
            "league": "欧罗巴",
            "home": "马赛",
            "away": "塞尔塔",
            "had": [1.92, 3.22, 3.35],
            "euro_pin": [2.40, 3.64, 2.94],
            "asian": "平博：主(-0.25) 2.09 | 客 1.83",
            "bfindex": {
                "sides": [
                    {"key": "主", "price": 2.65, "bid_vol": 1000, "ask_vol": 5000},
                    {"key": "平", "price": 3.55, "bid_vol": 2000, "ask_vol": 2000},
                    {"key": "客", "price": 2.75, "bid_vol": 6000, "ask_vol": 1000},
                ]
            },
            "bf_big_trades": [
                {"market": "标盘", "option": "主胜", "side": "卖", "amount": 40000},
            ],
        }
        q = run_prematch_quant(jc, pm_data=None, enable_network=False)
        self.assertIsNotNone(q)
        hl = q["microstructure"]["highlights"]
        self.assertTrue(len(hl) >= 2)
        html = build_quant_html(q)
        self.assertIn("微观因子", html)
        self.assertIn("Kaunitz", html)

    def test_bfindex_inverted_bid_ask_spread_detected(self) -> None:
        # BFindex CSV convention: bid_price (买家挂牌/Lay) > ask_price (卖家挂牌/Back)
        inverted_wide_sides = [
            {"key": "主", "bid_price": 2.20, "ask_price": 2.00, "bid_vol": 5000, "ask_vol": 5000, "vol": 80000},
            {"key": "平", "bid_price": 3.80, "ask_price": 3.40, "bid_vol": 3000, "ask_vol": 3000, "vol": 40000},
            {"key": "客", "bid_price": 4.20, "ask_price": 3.70, "bid_vol": 3000, "ask_vol": 3000, "vol": 30000},
        ]
        guard = calc_betfair_liquidity_guard(bf_sides=inverted_wide_sides)
        self.assertIsNotNone(guard)
        self.assertTrue(guard["is_thin_market"])
        self.assertAlmostEqual(guard["fav_rel_spread"], 0.10, places=3)

    def test_betfair_commission_parity(self) -> None:
        # True inversion: raw bf=1.85 <= euro=1.89 * 0.99 (true hot)
        # Equal/slightly higher bf=2.04 vs euro=2.04 must NOT falsely trigger true_hot_sides
        # Draw bf=3.50 vs euro=3.20 => net=3.375 vs 3.20 (+5.47% lay pressure)
        res = calc_betfair_commission_parity(bf_prices=(1.85, 3.50, 4.00), euro_odds=(1.89, 3.20, 3.50))
        self.assertIsNotNone(res)
        self.assertIn("home", res["true_hot_sides"])
        self.assertIn("draw", res["lay_pressure_sides"])

        res_eq = calc_betfair_commission_parity(bf_prices=(3.40, 3.30, 2.04), euro_odds=(3.40, 3.30, 2.04))
        self.assertIsNotNone(res_eq)
        self.assertEqual(res_eq["true_hot_sides"], [])

        # High Betfair net-loss ratio (>=20%) must suppress "true hot" label in evaluate_microstructure_factors
        from modeling.microstructure_factors import evaluate_microstructure_factors
        from modeling.signal_engine import compute_upset_score

        micro = evaluate_microstructure_factors(
            sharp_1x2={"home": 0.30, "draw": 0.284, "away": 0.416},
            bf_prices=(3.50, 3.30, 1.85),
            euro_odds=(3.40, 3.30, 1.95),
            bf_net_loss_ratio=0.798,
        )
        self.assertEqual((micro.get("commission_parity") or {}).get("true_hot_sides"), [])
        self.assertTrue(any("79.8%" in h for h in micro["highlights"]))
        self.assertFalse(any("真热" in h for h in micro["highlights"]))

        # Mid-range favorite (41.6% / -0.25) with extreme 79.8% net-loss ratio must NOT return 0 upset score
        upset = compute_upset_score(
            sharp_1x2={"home": 0.30, "draw": 0.284, "away": 0.416},
            fund_1x2=None,
            tactical={},
            dynamic={},
            weather={},
            pm_fav_obi=-0.37, pm_probs={"away": 0.38},
            microstructure=micro,
            bf_net_loss_ratio=0.798,
        )
        self.assertGreaterEqual(upset["score"], 30)
        self.assertIn(upset["level"], ("MEDIUM", "HIGH"))

    def test_big_trade_major_pct_and_turnover_signals(self) -> None:
        trades = [
            {"market": "标盘", "option": "主胜", "side": "平", "amount": 30000, "pct": 12.0, "price": 1.55},
            {"market": "标盘", "option": "平局", "side": "平", "amount": 20000, "pct": 8.0, "price": 3.40},
            {"market": "标盘", "option": "客胜", "side": "平", "amount": 25000, "pct": 10.5, "price": 4.20},
            {"market": "标盘", "option": "主胜", "side": "买", "amount": 18000, "pct": 6.0, "price": 1.55},
            {"market": "标盘", "option": "主胜", "side": "买", "amount": 16000, "pct": 5.5, "price": 1.54},
            {"market": "标盘", "option": "客胜", "side": "买", "amount": 20000, "pct": 11.0, "price": 4.10},
        ]
        summary = summarize_std_big_trades(trades)
        self.assertEqual(summary["home"]["major_buy"], 34000)  # consecutive >=5%
        self.assertEqual(summary["away"]["major_buy"], 20000)  # single >=10%
        self.assertEqual(summary["home"]["turnover"], 30000)
        signals = detect_betfair_turnover_signals(
            summary,
            bf_prices=(1.55, 3.40, 4.20),
            sharp_1x2={"home": 0.62, "draw": 0.22, "away": 0.16},
        )
        joined = " | ".join(signals)
        self.assertIn("上盘低位换手", joined)
        self.assertIn("平局换手", joined)
        self.assertIn("下盘高位换手", joined)
        self.assertIn("主客双向买单", joined)

    def test_steady_signal_tags_reject_negative_ev_and_sell_pressure(self) -> None:
        from jc_polymarket_monitor import evaluate_signal_tags

        # Case 1: JC single-sided drop with severe negative EV (-18%) & PM sell pressure (-0.20) -> MUST NOT get steady tag
        jc_bad = {
            "had": [1.47, 4.25, 4.48],
            "euro_pin": [1.74, 4.00, 3.93],
            "kelly_var": [0.04, 0.10, 0.12],
            "pin_factor": {"evs": [-18.5, -5.0, 2.0]},
        }
        init_bad = {"had": [1.50, 4.20, 4.40], "euro_pin": [1.74, 4.00, 3.93]}
        pm_bad = {"total_vol": 20000, "1x2": {"Home": {"prob": 54.5, "obi": -0.20}}}
        self.assertEqual(evaluate_signal_tags(jc_bad, init_bad, pm_bad, euro_flag=True, quant=None), [])

        # Case 2: Genuine institutional alignment (pin drops, tight kelly, healthy EV, positive PM OBI)
        jc_good = {
            "had": [1.62, 3.80, 4.80],
            "euro_pin": [1.68, 3.90, 5.10],
            "kelly_var": [0.03, 0.08, 0.12],
            "pin_factor": {"evs": [-4.0, -8.0, -10.0]},
        }
        init_good = {"had": [1.66, 3.75, 4.70], "euro_pin": [1.73, 3.85, 4.95]}
        pm_good = {"total_vol": 25000, "1x2": {"Home": {"prob": 58.0, "obi": 0.15, "vol": 5000}}}
        tags = evaluate_signal_tags(jc_good, init_good, pm_good, euro_flag=False, quant={"upset_alert": {"score": 10}})
        self.assertIn("[稳-低赔防范]", tags)
        self.assertIn("[稳-多维共振]", tags)

    def test_daily_review_extract_pred_and_eval_double_chance(self) -> None:
        from daily_review import extract_pred_and_eval

        row = {
            "home": "欧塞尔",
            "away": "图卢兹",
            "had_h": "4.25",
            "had_d": "3.50",
            "had_a": "1.62",
            "asian": "平博：主(+0.5) 2.05 | 客 1.88",
            "ai_verdict": "【评级与倾向】★高危；竞彩平/主，让球欧塞尔(+1)让胜，亚指欧塞尔受让+0.5（2.05）。 【筹码与资金博弈】...",
            "score": "1:1",
            "result": "平局",
        }
        ev = extract_pred_and_eval(row)
        self.assertEqual(ev["pred_1x2"], "主不败")
        self.assertEqual(ev["pred_hc"], "主(+0.5)")
        self.assertIn("命中", ev["hit_1x2_html"])
        self.assertIn("赢盘", ev["hit_hc_html"])

        # Reversal text "由客不败转主胜优先" should parse as 主胜, not 客不败
        row_rev = {
            "home": "新英格兰",
            "away": "夏洛特FC",
            "had_h": "1.90",
            "had_d": "3.10",
            "had_a": "3.45",
            "asian": "平博：主(-0.5) 1.92 | 客 1.98",
            "ai_verdict": "【评级与倾向】【临场反转】★★防冷：由客不败转主胜优先、防平；竞彩新英格兰胜，让球新英格兰(-1)让胜。 【筹码与资金博弈】...",
            "score": "2:0",
            "result": "主胜",
        }
        ev_rev = extract_pred_and_eval(row_rev)
        self.assertEqual(ev_rev["pred_1x2"], "主胜")
        self.assertIn("命中", ev_rev["hit_1x2_html"])

    def test_pm_negative_obi_without_price_fade_does_not_false_trigger_cold(self) -> None:
        from jc_polymarket_monitor import evaluate_signal_tags

        # Strong favorite (PSG-like): PM prob 68% matches Pinnacle (~68.5%), OBI=-0.38 -> should NOT fire [冷-PM卖压]
        jc = {
            "had": [1.31, 4.90, 5.80],
            "euro_pin": [1.42, 5.10, 6.40],
            "kelly_var": [0.03, 0.08, 0.12],
            "pin_factor": {"evs": [-14.0, -13.5, -14.5]},
        }
        init = {"had": [1.31, 4.90, 5.80], "euro_pin": [1.42, 5.10, 6.40]}
        pm = {"total_vol": 30000, "1x2": {"PSG": {"prob": 68.0, "obi": -0.38}}}
        tags = evaluate_signal_tags(jc, init, pm, euro_flag=False, quant=None)
        self.assertNotIn("[冷-PM卖压]", tags)

    def test_quant_html_downgrades_conflicting_value_bet_and_adds_plain_guide(self) -> None:
        # Reproduce the Cagliari vs Venezia (0-0) card: static model likes home(0), Betfair smart money fades home & backs away
        quant_mock = {
            "model_mode": "summary_stats(espn)",
            "probs": {
                "blended_1x2": {"home": 0.362, "draw": 0.303, "away": 0.335},
                "fundamental_1x2": {"home": 0.431, "draw": 0.305, "away": 0.265},
            },
            "goals": {
                "lambda_home": 1.25,
                "lambda_away": 0.92,
                "expected_total": 2.17,
                "over_under": {"total_line": 2.5, "over_prob": 0.368},
                "asian_handicap": {"home_handicap": 0.0, "home_win_prob": 0.431, "push_prob": 0.304, "away_win_prob": 0.265},
            },
            "best_value_bet": {"market": "asian_handicap", "selection": "home(0)", "ev": 0.213, "kelly": 0.03},
            "upset_alert": {"score": 0, "level": "NONE", "favorite": None, "reasons": []},
            "evidence": {"grade": "A", "label": "证据完整"},
            "coherence": {},
            "microstructure": {
                "liquidity_guard": {"is_thin_market": False},
                "betfair_lob": {"composite": {"home": -0.76, "draw": 0.05, "away": 0.30}},
                "commission_parity": {"true_hot_sides": ["away"], "lay_pressure_sides": []},
                "turnover_signals": [],
                "highlights": ["必发扣佣倒挂真热:客胜(净2.56≤欧2.61)", "LOB卖压:主胜(-0.76)"],
            },
        }
        html = build_quant_html(quant_mock)
        self.assertIn("价值与资金背离", html)
        self.assertNotIn("💎 价值信号", html)
        self.assertIn("白话解读与建议方向", html)
        self.assertIn("客不败（平/负）", html)
        self.assertIn("小2.5球", html)
        quant_mock["match"] = {"league": "意甲", "home": "卡利亚里", "away": "威尼斯"}
        brief = build_quant_ai_brief(quant_mock)
        self.assertIsNotNone(brief)
        self.assertIn("资金反向冲突预警", brief)
        self.assertIn("优先采信必发资金方向", brief)


if __name__ == "__main__":
    unittest.main(verbosity=2)
