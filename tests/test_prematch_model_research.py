"""Walk-forward pre-match research must not train on the day it scores."""
from __future__ import annotations

import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import prematch_model_research as research


def _row(day, event, result, euro, had, predicted_hours=3, version="v6.7", phase="临场"):
    kick = datetime(2026, 12, day, 12, 0, tzinfo=timezone.utc)
    return {
        "biz_date": f"2026-12-{day:02d}",
        "match_num": event,
        "league": "测试",
        "home": "主队",
        "away": "客队",
        "kickoff": f"12-{day:02d} 20:00",
        "status": "settled",
        "result": result,
        "score": "1:0" if result == "主胜" else "0:1",
        "euro_h": euro[0], "euro_d": euro[1], "euro_a": euro[2],
        "had_h": had[0], "had_d": had[1], "had_a": had[2],
        "model_h": "0.55", "model_d": "0.25", "model_a": "0.20",
        "model_version": version,
        "phase": phase,
        "event_id": f"t:{event}-{day}",
        "kickoff_ts": str(kick.timestamp()),
        "predicted_at": (kick - timedelta(hours=predicted_hours)).isoformat(),
    }


class TestPrematchModelResearch(unittest.TestCase):
    def test_favorite_follows_v4_price_rule(self):
        self.assertEqual(research.favorite_from_odds((2.1, 3.2, 3.4)), "home")
        self.assertIsNone(research.favorite_from_odds((3.4, 2.9, 3.6)))
        self.assertIsNone(research.favorite_from_odds((2.2, 3.3, 2.2)))

    def test_blend_endpoints_and_late_rows_dropped(self):
        jc = {"home": 0.2, "draw": 0.3, "away": 0.5}
        euro = {"home": 0.6, "draw": 0.2, "away": 0.2}
        self.assertEqual(research.blend(jc, euro, 0.0), euro)
        self.assertEqual(research.blend(jc, euro, 1.0), jc)
        rows = [
            _row(20, "a", "主胜", ("1.70", "3.60", "5.00"), ("1.80", "3.40", "4.50")),
            _row(20, "late", "客胜", ("1.70", "3.60", "5.00"), ("4.50", "3.60", "1.70"), predicted_hours=0),
        ]
        rows[1]["predicted_at"] = (
            datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc) - timedelta(seconds=30)
        ).isoformat()
        matches = research.prepare(rows)
        self.assertEqual([m["event_id"] for m in matches], ["t:a-20"])

    def test_walk_forward_ignores_same_day_and_prefers_smaller_weight_on_ties(self):
        tied = [_row(day, "a", "主胜", ("1.80", "3.40", "4.40"), ("1.80", "3.40", "4.40")) for day in range(1, 10)]
        prepared = research.prepare(tied)
        research.apply_walk_forward(prepared)
        self.assertIsNone(prepared[0]["wf_weight"])
        self.assertEqual(prepared[-1]["wf_weight"], 0.0)

        jc_better = []
        for day in range(1, 10):
            jc_better.append(_row(
                day, "b", "客胜",
                ("1.45", "4.40", "7.50"),
                ("4.80", "3.70", "1.62"),
            ))
        prepared = research.prepare(jc_better)
        research.apply_walk_forward(prepared)
        self.assertEqual(prepared[-1]["wf_weight"], 1.0)
        self.assertGreater(prepared[-1]["jc"]["away"], prepared[-1]["euro"]["away"])

    def test_hypothesis_and_report_shape(self):
        rows = []
        for day in range(1, 7):
            rows.append(_row(day, "home-short", "主胜", ("2.20", "3.30", "3.20"), ("1.55", "3.80", "5.40"), phase="早盘"))
        report = research.research(rows)
        self.assertIn("不是投注建议", report["disclaimer"])
        self.assertEqual(report["sample"]["eligible"], 6)
        self.assertEqual(report["sample"]["divergent_favorites"], 0)
        self.assertGreater(report["hypothesis"]["mean_jc_minus_euro_on_external_favorite"], 0)
        self.assertEqual(report["models"]["walk_forward_blend"]["n"], 0)
        self.assertEqual(report["walk_forward"]["held_out_before_min_prior"], 6)
        self.assertIn("早盘", report["by_phase"])
        text = research.render_markdown(report)
        self.assertIn("竞彩赛前模型研究", text)
        self.assertNotIn("event_id", text)

    def test_skill_is_negative_when_jingcai_is_the_worse_book(self):
        rows = [
            _row(day, "a", "主胜", ("1.40", "4.50", "8.00"), ("6.00", "4.20", "1.45"))
            for day in range(1, 12)
        ]
        report = research.research(rows)
        self.assertLess(report["models"]["jc_shin"]["brier_skill_vs_euro"], 0)
        self.assertEqual(report["models"]["walk_forward_blend"]["brier_skill_vs_euro"], 0.0)
        self.assertIn("基准", research.render_markdown(report))


if __name__ == "__main__":
    unittest.main(verbosity=2)
