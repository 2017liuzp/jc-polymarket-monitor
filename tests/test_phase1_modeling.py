"""Phase 1 unit and integration tests for modeling package."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from modeling.cache import ModelingCache
from modeling.data_fetchers.tactical_fetcher import (
    _aggregate_understat_team_history,
    _extract_understat_json,
    get_match_tactical_profile,
)
from modeling.devig import (
    calc_clv,
    calc_ev,
    calc_kelly,
    compare_cross_market_1x2,
    devig_1x2,
    devig_multiplicative,
    devig_power,
    devig_shin,
    parse_asian_line_str,
)
from modeling.entity_mapper import (
    cn_to_en_key,
    match_team_in_candidates,
    normalize_en_key,
    resolve_league,
)


class TestPhase1Modeling(unittest.TestCase):
    def test_entity_mapper(self) -> None:
        self.assertEqual(resolve_league("英超").understat_slug, "EPL")
        self.assertEqual(resolve_league("意甲").understat_slug, "Serie_A")
        self.assertEqual(resolve_league("日职").fotmob_id, 223)

        self.assertEqual(cn_to_en_key("巴黎圣曼"), "paris saint germain")
        self.assertEqual(cn_to_en_key("莱红牛"), "rasenballsport leipzig")
        self.assertEqual(cn_to_en_key("曼城"), "manchester city")

        candidates = ["Arsenal", "Manchester City", "Wolverhampton Wanderers", "AS Roma", "Bologna"]
        self.assertEqual(match_team_in_candidates("狼队", candidates), "Wolverhampton Wanderers")
        self.assertEqual(match_team_in_candidates("博洛尼亚", candidates), "Bologna")
        self.assertEqual(match_team_in_candidates("罗马", candidates), "AS Roma")
        self.assertEqual(normalize_en_key("FC Bayern München"), "bayern munich")

    def test_devig_and_ev(self) -> None:
        # Real odds from records.csv: Bologna vs Roma (4.75, 3.76, 1.73)
        odds = (4.75, 3.76, 1.73)
        m = devig_multiplicative(odds)
        p = devig_power(odds)
        s = devig_shin(odds)

        self.assertAlmostEqual(sum(m.probs), 1.0, places=6)
        self.assertAlmostEqual(sum(p.probs), 1.0, places=6)
        self.assertAlmostEqual(sum(s.probs), 1.0, places=6)
        # Favorite-longshot correction: Power & Shin give higher prob to favorite (index 2) than multiplicative
        self.assertGreater(p.probs[2], m.probs[2])
        self.assertGreater(s.probs[2], m.probs[2])
        self.assertLess(p.probs[0], m.probs[0])

        d1x2 = devig_1x2(4.75, 3.76, 1.73, method="shin")
        self.assertAlmostEqual(d1x2["home"] + d1x2["draw"] + d1x2["away"], 1.0, places=5)

        ah = parse_asian_line_str("平博：主(+0.75) 1.93 | 客 2.00")
        self.assertIsNotNone(ah)
        self.assertEqual(ah["company"], "平博")
        self.assertEqual(ah["home_handicap"], 0.75)
        self.assertAlmostEqual(ah["home_fair_prob"] + ah["away_fair_prob"], 1.0, places=5)

        self.assertAlmostEqual(calc_ev(0.55, 2.0), 0.10, places=6)
        self.assertGreater(calc_kelly(0.55, 2.0, fraction=0.25, max_stake=0.03), 0.0)
        self.assertEqual(calc_kelly(0.45, 2.0), 0.0)
        self.assertAlmostEqual(calc_clv(2.10, 0.50), 0.05, places=6)

        cross = compare_cross_market_1x2(
            reference_probs=d1x2,
            jc_odds=(5.0, 4.0, 1.45),
            pm_probs={"away": 0.555},
        )
        self.assertIn("jc", cross)
        self.assertIn("polymarket", cross)
        self.assertGreater(cross["polymarket"]["away_prob_gap"], 0.0)

    def test_understat_parser_and_sqlite_cache(self) -> None:
        sample = {"1": {"title": "Arsenal", "history": []}}
        encoded = json.dumps(sample).encode("unicode_escape").decode("ascii")
        fake_html = f"<script>var teamsData = JSON.parse('{encoded}');</script>"
        parsed = _extract_understat_json(fake_html, "teamsData")
        self.assertEqual(parsed["1"]["title"], "Arsenal")

        h_hist = [
            {"npxG": 2.1, "npxGA": 0.6, "xG": 2.1, "xGA": 0.6, "scored": 3, "missed": 0, "ppda": {"att": 160, "def": 20}, "ppda_allowed": {"att": 240, "def": 15}, "deep": 12, "deep_allowed": 3},
            {"npxG": 1.7, "npxGA": 0.8, "xG": 1.7, "xGA": 0.8, "scored": 2, "missed": 1, "ppda": {"att": 180, "def": 20}, "ppda_allowed": {"att": 210, "def": 15}, "deep": 10, "deep_allowed": 4},
        ]
        a_hist = [
            {"npxG": 0.9, "npxGA": 1.6, "xG": 0.9, "xGA": 1.6, "scored": 1, "missed": 1, "ppda": {"att": 240, "def": 16}, "ppda_allowed": {"att": 180, "def": 18}, "deep": 4, "deep_allowed": 9},
            {"npxG": 1.1, "npxGA": 1.4, "xG": 1.1, "xGA": 1.4, "scored": 1, "missed": 2, "ppda": {"att": 220, "def": 16}, "ppda_allowed": {"att": 170, "def": 18}, "deep": 5, "deep_allowed": 10},
        ]

        row_h = _aggregate_understat_team_history("Arsenal", h_hist, "EPL", 2025)
        row_a = _aggregate_understat_team_history("Wolverhampton Wanderers", a_hist, "EPL", 2025)

        with tempfile.TemporaryDirectory() as tmpdir:
            cache = ModelingCache(Path(tmpdir) / "test.sqlite")
            cache.upsert_team_stats([row_h, row_a])
            profile = get_match_tactical_profile("英超", "阿森纳", "狼队", cache=cache)
            self.assertTrue(profile["available"])
            self.assertEqual(profile["home"]["matched_name"], "Arsenal")
            self.assertEqual(profile["away"]["matched_name"], "Wolverhampton Wanderers")
            self.assertGreater(profile["matchup"]["npxg_net_diff"], 1.0)
            self.assertGreater(profile["home"]["finishing_luck"], 0.0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
