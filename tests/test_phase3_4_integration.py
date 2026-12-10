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
    build_quant_html,
    run_prematch_quant,
)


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
        self.assertIn("赛前量化底模", html)
        brief = build_quant_ai_brief(q)
        self.assertIsNotNone(brief)
        self.assertIn("summary_text", brief)

    def test_main_scripts_compile_cleanly(self) -> None:
        py_compile.compile(str(ROOT / "jc_polymarket_monitor.py"), doraise=True)
        py_compile.compile(str(ROOT / "daily_review.py"), doraise=True)


if __name__ == "__main__":
    unittest.main(verbosity=2)
