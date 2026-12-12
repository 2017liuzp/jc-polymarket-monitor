"""Unit tests for market-implied lambda inversion, AH x O/U coherence, Betfair liquidity guard, evidence grading, and calibration bins."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from modeling.dixon_coles import (
    build_score_matrix,
    derive_asian_handicap_from_matrix,
    derive_over_under_from_matrix,
    diagnose_market_coherence,
    infer_lambdas_from_markets,
)
from modeling.evaluator import compute_calibration_bins
from modeling.microstructure_factors import calc_betfair_liquidity_guard, evaluate_microstructure_factors
from modeling.monitor_adapter import build_quant_ai_brief, build_quant_html, run_prematch_quant


class TestMarketCoherenceRules(unittest.TestCase):
    def test_exact_asian_fair_odds(self) -> None:
        mat = build_score_matrix(1.65, 1.10, rho=0.0)
        ah = derive_asian_handicap_from_matrix(mat, -0.25)
        # Quarter-ball fair odds must satisfy EV = 0 at fair odds
        h_ev_at_fair = ah["home_win_prob"] * (ah["home_fair_odds"] - 1.0) - ah["away_win_prob"]
        self.assertAlmostEqual(h_ev_at_fair, 0.0, places=3)
        ou = derive_over_under_from_matrix(mat, 2.75)
        o_ev_at_fair = ou["over_prob"] * (ou["over_fair_odds"] - 1.0) - ou["under_prob"]
        self.assertAlmostEqual(o_ev_at_fair, 0.0, places=3)

    def test_infer_lambdas_from_ah_and_ou(self) -> None:
        # Classic example: AH -0.5 @ 1.90/2.02, OU 2.5 @ 1.90/2.00
        res = infer_lambdas_from_markets(
            handicap_line=-0.5,
            handicap_odds=(1.90, 2.02),
            total_line=2.5,
            total_odds=(1.90, 2.00),
            rho=0.0,
        )
        self.assertIsNotNone(res)
        self.assertAlmostEqual(res["lambda_home"], 1.67, delta=0.06)
        self.assertAlmostEqual(res["lambda_away"], 1.06, delta=0.06)
        self.assertAlmostEqual(res["expected_total"], 2.73, delta=0.06)
        self.assertGreater(res["btts_prob"], 0.48)
        self.assertLess(res["fit_rmse"], 0.01)

    def test_coherence_profiles_and_divergence(self) -> None:
        # Deep handicap + low total -> narrow win warning
        coh1 = diagnose_market_coherence(
            sharp_1x2=None,
            market_implied={"expected_total": 2.30, "sources": ["AH", "OU"]},
            handicap_line=-1.25,
        )
        self.assertIn("深让低总球", coh1["profile"])

        # Shallow handicap + high total -> open game profile
        coh2 = diagnose_market_coherence(
            sharp_1x2={"home": 0.45, "draw": 0.25, "away": 0.30},
            market_implied={
                "expected_total": 3.05,
                "probs_1x2": {"home": 0.37, "draw": 0.27, "away": 0.36},
                "sources": ["1X2", "AH", "OU"],
            },
            handicap_line=-0.25,
        )
        self.assertIn("浅让高总球", coh2["profile"])
        self.assertTrue(coh2["has_divergence"])
        self.assertTrue(any("三市场背离" in w for w in coh2["warnings"]))

    def test_betfair_liquidity_guard_dampens_thin_market(self) -> None:
        thin_sides = [
            {"key": "主", "bid_price": 2.00, "ask_price": 2.20, "bid_vol": 200, "ask_vol": 800, "vol": 4000},
            {"key": "平", "bid_price": 3.40, "ask_price": 3.80, "bid_vol": 100, "ask_vol": 200, "vol": 1000},
            {"key": "客", "bid_price": 3.60, "ask_price": 4.10, "bid_vol": 100, "ask_vol": 300, "vol": 1500},
        ]
        guard = calc_betfair_liquidity_guard(bf_sides=thin_sides)
        self.assertIsNotNone(guard)
        self.assertTrue(guard["is_thin_market"])

        micro = evaluate_microstructure_factors(
            sharp_1x2={"home": 0.50, "draw": 0.26, "away": 0.24},
            bf_prices=(2.00, 3.40, 3.60),
            bf_sides=thin_sides,
        )
        self.assertTrue(any("必发低流动性降权" in h for h in micro["highlights"]))

    def test_calibration_bins(self) -> None:
        pairs = [(0.20, 0), (0.25, 1), (0.60, 1), (0.65, 1), (0.55, 0), (0.80, 1)]
        bins = compute_calibration_bins(pairs)
        self.assertEqual(len(bins), 3)
        self.assertEqual(bins[0]["range"], "0-30%")
        self.assertAlmostEqual(bins[0]["actual_rate"], 0.50, places=4)

    def test_end_to_end_adapter_ou_and_evidence_grade(self) -> None:
        jc = {
            "league": "未知杯赛",
            "home": "主队测试",
            "away": "客队测试",
            "had": [1.80, 3.50, 4.20],
            "euro_pin": [1.88, 3.60, 4.30],
            "asian": "平博：主(-0.5) 1.90 | 客 2.02",
            "bfindex": {
                "sides": [
                    {"key": "主", "price": 1.90, "bid_price": 1.90, "ask_price": 1.92, "bid_vol": 12000, "ask_vol": 8000, "vol": 120000},
                    {"key": "平", "price": 3.65, "bid_price": 3.65, "ask_price": 3.70, "bid_vol": 5000, "ask_vol": 5000, "vol": 40000},
                    {"key": "客", "price": 4.30, "bid_price": 4.30, "ask_price": 4.40, "bid_vol": 4000, "ask_vol": 4000, "vol": 30000},
                ],
                "ou": {
                    "line": "2.5球",
                    "total_vol": 50000,
                    "over": {"price": 1.90},
                    "under": {"price": 2.00},
                },
            },
        }
        q = run_prematch_quant(jc, pm_data=None, enable_network=False)
        self.assertIsNotNone(q)
        self.assertTrue(q["model_mode"].startswith("market_implied("))
        self.assertIsNotNone(q["goals"])
        self.assertIn(q["evidence"]["grade"], ("A", "B", "C", "D"))
        brief = build_quant_ai_brief(q)
        self.assertIn("证据等级", brief)
        html = build_quant_html(q)
        self.assertIn("证据", html)


if __name__ == "__main__":
    unittest.main(verbosity=2)
