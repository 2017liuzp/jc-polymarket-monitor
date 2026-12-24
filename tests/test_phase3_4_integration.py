"""Phase 3 & 4 integration tests: evaluator on real records.csv + monitor adapter + syntax check."""

from __future__ import annotations

import csv
import py_compile
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from modeling.evaluator import (
    brier_score_1x2,
    build_evaluation_html,
    evaluate_settled_records,
    log_loss_1x2,
)
from modeling.monitor_adapter import (
    build_quant_ai_brief,
    build_quant_fallback_strategies,
    build_quant_html,
    run_prematch_quant,
)
from gsheets_manager import validate_and_build_strategies


class TestPhase34Integration(unittest.TestCase):
    def test_evaluator_on_real_records_csv(self) -> None:
        csv_path = ROOT / "records.csv"
        self.assertTrue(csv_path.is_file())
        with csv_path.open("r", encoding="utf-8-sig") as f:
            rows = list(csv.DictReader(f))

        summary = evaluate_settled_records(rows)
        self.assertGreater(summary["sharp_n"], 0)
        self.assertLess(summary["sharp_brier"], 0.80)
        self.assertGreater(summary["sharp_log_loss"], 0.20)

        html = build_evaluation_html(summary)
        self.assertIn("量化模型校准与 CLV 验收", html)
        self.assertIn("Brier", html)

    def test_brier_and_log_loss_bounds(self) -> None:
        bs = brier_score_1x2({"home": 0.6, "draw": 0.25, "away": 0.15}, "主胜")
        self.assertAlmostEqual(bs, 0.4**2 + 0.25**2 + 0.15**2, places=6)
        ll = log_loss_1x2({"home": 0.6, "draw": 0.25, "away": 0.15}, "主胜")
        self.assertAlmostEqual(ll, 0.510826, places=5)

    def test_monitor_adapter_end_to_end(self) -> None:
        jc = {
            "league": "意甲",
            "home": "博洛尼亚",
            "away": "罗马",
            "had": [5.0, 4.0, 1.45],
            "euro_pin": [4.75, 3.76, 1.73],
            "asian": "平博：主(+0.75) 1.93 | 客 2.00",
            "bf500": {"sides": [{"key": "客", "hot": 72}]},
        }
        pm = {
            "total_vol": 339614.0,
            "1x2": {"AS Roma": {"prob": 55.5, "obi": -0.38}, "Draw": {"prob": 24.5, "obi": 0.05}},
        }
        q = run_prematch_quant(jc, pm_data=pm, enable_network=False)
        self.assertIsNotNone(q)
        html = build_quant_html(q)
        self.assertIn("赛前量化模型", html)
        brief = build_quant_ai_brief(q)
        self.assertIsNotNone(brief)
        self.assertIn("博洛尼亚", brief)

    def test_quant_fallback_4tier_strategies(self) -> None:
        items = [
            {
                "jc": {"match_num": "周四001", "home": "马赛", "away": "塞尔塔", "had": [1.92, 3.22, 3.35], "euro": [1.80, 3.50, 4.20], "hhad": [3.85, 3.47, 1.69], "goal_line": "-1"},
                "quant": {"evidence": {"grade": "A"}, "probs": {"blended_1x2": {"home": 0.40, "draw": 0.24, "away": 0.36}}, "upset_alert": {"score": 45, "favorite": "home", "reasons": ["基本面背离"]}},
            },
            {
                "jc": {"match_num": "周四002", "home": "比亚韦", "away": "水晶宫", "had": [4.70, 3.98, 1.65], "euro": [5.00, 4.10, 1.60], "hhad": [2.20, 3.40, 2.56], "goal_line": "+1"},
                "quant": {"evidence": {"grade": "A"}, "probs": {"blended_1x2": {"home": 0.16, "draw": 0.20, "away": 0.64}}, "upset_alert": {"score": 0, "favorite": "away", "reasons": []}},
            },
            {
                "jc": {"match_num": "周四004", "home": "阿尔克马", "away": "格风暴", "had": [1.45, 4.90, 7.20], "euro": [1.40, 5.10, 7.60], "hhad": [1.85, 3.60, 3.10], "goal_line": "-1"},
                "quant": {"evidence": {"grade": "A"}, "probs": {"blended_1x2": {"home": 0.72, "draw": 0.17, "away": 0.11}}, "upset_alert": {"score": 5, "favorite": "home", "reasons": []}},
            },
            {
                "jc": {"match_num": "周四005", "home": "弗赖堡", "away": "帕纳辛纳", "had": [2.15, 3.40, 3.80], "euro": [2.05, 3.50, 3.95], "hhad": [3.10, 3.35, 1.95], "goal_line": "-1"},
                "quant": {"evidence": {"grade": "A"}, "probs": {"blended_1x2": {"home": 0.50, "draw": 0.25, "away": 0.25}}, "upset_alert": {"score": 38, "favorite": "home", "reasons": ["PM卖压"]}},
            },
        ]
        raw = build_quant_fallback_strategies(items)
        self.assertIn("稳胆", raw)
        self.assertIn("二串≥2.0", raw)
        self.assertIn("二串≥3.0", raw)
        self.assertIn("博单≥10.0", raw)
        self.assertIn("风险避坑", raw)
        for it in items:
            it["jc"]["kickoff_ts"] = 4102444800
        validated, html = validate_and_build_strategies(items, raw)
        self.assertEqual(len(validated), 4)
        self.assertIn("二串≥2.0", html)
        self.assertIn("二串≥3.0", html)
        self.assertIn("博单≥10.0", html)

    def test_main_scripts_compile_cleanly(self) -> None:
        py_compile.compile(str(ROOT / "jc_polymarket_monitor.py"), doraise=True)
        py_compile.compile(str(ROOT / "daily_review.py"), doraise=True)


if __name__ == "__main__":
    unittest.main(verbosity=2)
