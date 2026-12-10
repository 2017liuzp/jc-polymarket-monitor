"""Phase 2 unit and end-to-end tests for Dixon-Coles, dynamic context, and signal engine."""

from __future__ import annotations

import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from modeling.cache import ModelingCache
from modeling.data_fetchers.context_fetcher import compute_weather_goal_multiplier
from modeling.data_fetchers.lineup_fatigue import (
    compute_dynamic_goal_multipliers,
    estimate_motivation,
)
from modeling.dixon_coles import (
    build_score_matrix,
    derive_1x2_from_matrix,
    derive_asian_handicap_from_matrix,
    derive_over_under_from_matrix,
    fit_dixon_coles_from_history,
)
from modeling.signal_engine import MatchInput, analyze_match, format_brief_for_ai


class TestPhase2Modeling(unittest.TestCase):
    def test_dixon_coles_matrix_and_markets(self) -> None:
        mat = build_score_matrix(1.65, 1.10, rho=-0.06)
        tot = sum(sum(r) for r in mat)
        self.assertAlmostEqual(tot, 1.0, places=6)

        p1x2 = derive_1x2_from_matrix(mat)
        self.assertAlmostEqual(p1x2["home"] + p1x2["draw"] + p1x2["away"], 1.0, places=5)
        self.assertGreater(p1x2["home"], p1x2["away"])

        ah = derive_asian_handicap_from_matrix(mat, home_handicap=-0.75, home_odds=2.05, away_odds=1.85)
        self.assertAlmostEqual(ah["home_win_prob"] + ah["push_prob"] + ah["away_win_prob"], 1.0, places=5)
        self.assertIn("home_ev", ah)

        ou = derive_over_under_from_matrix(mat, total_line=2.5, over_odds=1.95, under_odds=1.95)
        self.assertAlmostEqual(ou["over_prob"] + ou["push_prob"] + ou["under_prob"], 1.0, places=5)
        self.assertEqual(ou["push_prob"], 0.0)

    def test_dixon_coles_fit_from_history(self) -> None:
        base_dt = datetime(2026, 11, 1)
        teams = ["arsenal", "liverpool", "chelsea", "wolves", "southampton"]
        strength = {"arsenal": 2.1, "liverpool": 2.0, "chelsea": 1.5, "wolves": 0.9, "southampton": 0.7}
        matches = []
        mid = 1
        for r in range(2):
            for h in teams:
                for a in teams:
                    if h == a:
                        continue
                    dt = base_dt + timedelta(days=mid)
                    hxg = strength[h] * 1.1
                    axg = strength[a] * 0.9
                    matches.append(
                        {
                            "match_id": str(mid),
                            "match_date": dt.strftime("%Y-%m-%d"),
                            "home_key": h,
                            "away_key": a,
                            "home_goals": int(round(hxg)),
                            "away_goals": int(round(axg)),
                            "home_xg": hxg,
                            "away_xg": axg,
                        }
                    )
                    mid += 1

        model = fit_dixon_coles_from_history(matches, ref_date=datetime(2026, 12, 10))
        self.assertGreater(model.attack["arsenal"], model.attack["southampton"])
        pred = model.predict("arsenal", "southampton", handicap_line=-1.25)
        self.assertGreater(pred["probs_1x2"]["home"], 0.60)
        self.assertIn("asian_handicap", pred)

    def test_dynamic_and_weather_adjustments(self) -> None:
        mults = compute_dynamic_goal_multipliers(
            home_fatigue={"short_rest": True, "congested": True},
            away_fatigue={"short_rest": False, "congested": False},
            home_missing_share=0.20,
            away_missing_share=0.0,
        )
        self.assertLess(mults["lam_h_mult"], 0.90)
        self.assertGreaterEqual(mults["lam_a_mult"], 1.0)

        w = compute_weather_goal_multiplier(rain_mm=4.5, wind_kmh=38.0, temp_c=8.0)
        self.assertTrue(w["adverse_weather"])
        self.assertLess(w["weather_goal_mult"], 0.92)

        standings = [
            {"team_name": f"Team{i}", "team_key": f"team{i}", "rank": i, "played": 34, "points": 80 - i * 3}
            for i in range(1, 21)
        ]
        mot_rel = estimate_motivation(standings, "Team18")
        mot_mid = estimate_motivation(standings, "Team11")
        self.assertGreater(mot_rel["motivation"], mot_mid["motivation"])

    def test_signal_engine_end_to_end_upset_case(self) -> None:
        # Simulate Bologna vs Roma from records.csv (actual result: 1-0 upset!)
        with tempfile.TemporaryDirectory() as tmpdir:
            cache = ModelingCache(Path(tmpdir) / "phase2.sqlite")
            cache.upsert_team_stats(
                [
                    {
                        "source": "understat",
                        "league_code": "SERIE_A",
                        "season": "2026",
                        "team_key": "bologna",
                        "team_name": "Bologna",
                        "matches_played": 14,
                        "npxg_for": 1.48,
                        "npxg_against": 1.05,
                        "xg_for": 1.52,
                        "xg_against": 1.10,
                        "goals_for": 1.35,
                        "goals_against": 1.15,
                        "finishing_luck": -0.13,
                        "gk_luck": -0.05,
                    },
                    {
                        "source": "understat",
                        "league_code": "SERIE_A",
                        "season": "2026",
                        "team_key": "roma",
                        "team_name": "Roma",
                        "matches_played": 14,
                        "npxg_for": 1.25,
                        "npxg_against": 1.20,
                        "xg_for": 1.35,
                        "xg_against": 1.22,
                        "goals_for": 1.55,
                        "goals_against": 0.95,
                        "finishing_luck": 0.30,
                        "gk_luck": 0.25,
                    },
                ]
            )

            inp = MatchInput(
                league="意甲",
                home="博洛尼亚",
                away="罗马",
                euro_odds=(4.75, 3.76, 1.73),
                jc_odds=(5.00, 4.00, 1.45),
                asian_str="平博：主(+0.75) 1.93 | 客 2.00",
                pm_probs={"away": 0.555},
                pm_fav_obi=-0.38,
                pm_vol=339614.0,
                bf_fav_hot_index=74.0,
            )
            res = analyze_match(inp, cache=cache, enable_network=False)
            self.assertIsNotNone(res["probs"]["blended_1x2"])
            self.assertIsNotNone(res["goals"]["asian_handicap"])
            self.assertIn(res["upset_alert"]["level"], ("MEDIUM", "HIGH"))
            self.assertGreaterEqual(res["upset_alert"]["score"], 55)
            self.assertIsNotNone(res["best_value_bet"])

            brief = format_brief_for_ai(res)
            self.assertIn("冷门预警", brief)
            self.assertIn("博洛尼亚", brief)


if __name__ == "__main__":
    unittest.main(verbosity=2)
