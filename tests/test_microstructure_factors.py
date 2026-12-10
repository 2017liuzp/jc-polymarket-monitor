"""Unit tests for Kaunitz (2017), Franck (2010), and Betfair LOB microstructure factors."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from modeling.microstructure_factors import (
    calc_betfair_lob_imbalance,
    calc_exchange_bookie_spread,
    calc_kaunitz_factor,
    evaluate_microstructure_factors,
)
from modeling.monitor_adapter import build_quant_html, run_prematch_quant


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


if __name__ == "__main__":
    unittest.main(verbosity=2)
