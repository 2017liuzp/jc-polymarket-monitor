import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import Mock, patch

import anchor_tracks
import bfindex_csv_parser as bfp
import daily_review as dr
import jc_polymarket_monitor as m
import market_v4 as market
from modeling.cache import ModelingCache
from modeling.data_fetchers.lineup_fatigue import parse_espn_summary_injuries_and_lineups
from modeling.data_fetchers.tactical_fetcher import (
    _extract_understat_json,
    fetch_espn_league_match_history,
    fetch_understat_league,
)
from modeling.dixon_coles import predict_from_summary_stats
from modeling.entity_mapper import cn_to_en_key, resolve_league
from modeling.evaluator import evaluate_settled_records
from modeling.monitor_adapter import _extract_total_line_and_odds, run_prematch_quant
from modeling.signal_engine import MatchInput, analyze_match


class AuditP0P2FixesTests(unittest.TestCase):
    def test_p0_1_espn_url_chunking_and_understat_xhr_utf8(self):
        # 1. Understat inline UTF-8 escape decoding (Atlético)
        html = r"var teamsData = JSON.parse('{\"1\":{\"title\":\"Atl\xc3\xa9tico Madrid\"}}');"
        parsed = _extract_understat_json(html, "teamsData")
        self.assertEqual(parsed["1"]["title"], "Atlético Madrid")

        # 2. Understat XHR /getLeagueData/{slug}/{season} endpoint
        info_epl = resolve_league("英超")
        xhr_resp = Mock(status_code=200)
        xhr_resp.json.return_value = {
            "teams": {
                "1": {
                    "title": "Arsenal",
                    "history": [
                        {"npxG": 1.8, "npxGA": 0.9, "xG": 2.0, "xGA": 1.0, "scored": 2, "missed": 1,
                         "ppda": {"att": 180, "def": 20}, "ppda_allowed": {"att": 260, "def": 20},
                         "deep": 10, "deep_allowed": 4}
                    ],
                }
            },
            "dates": [
                {"id": "10", "isResult": True, "datetime": "2026-10-01 18:00:00",
                 "h": {"title": "Arsenal"}, "a": {"title": "Chelsea"},
                 "goals": {"h": 2, "a": 1}, "xG": {"h": 2.0, "a": 1.0}}
            ],
        }
        with tempfile.TemporaryDirectory() as tmp:
            cache = ModelingCache(Path(tmp) / "c.sqlite")
            with patch("modeling.data_fetchers.tactical_fetcher.requests.get", return_value=xhr_resp) as g:
                teams, matches = fetch_understat_league(info_epl, season=2026, cache=cache)
                self.assertIn("/getLeagueData/EPL/2026", g.call_args_list[0].args[0])
                self.assertEqual(len(teams), 1)
                self.assertEqual(len(matches), 1)

        # 3. ESPN scoreboard URL uses /apis/site/v2/ and chunks <= 30 days with deduplication
        info_nl = resolve_league("荷甲")
        calls = []

        def fake_get(url, params=None, headers=None, timeout=15):
            calls.append((url, params["dates"]))
            r = Mock(status_code=200)
            r.json.return_value = {
                "events": [
                    {
                        "id": "dup_1",
                        "date": "2026-10-15T18:00Z",
                        "competitions": [{
                            "status": {"type": {"completed": True}},
                            "competitors": [
                                {"homeAway": "home", "score": "2", "team": {"displayName": "PSV"}},
                                {"homeAway": "away", "score": "1", "team": {"displayName": "Ajax"}},
                            ],
                        }],
                    }
                ]
            }
            return r

        with tempfile.TemporaryDirectory() as tmp:
            cache = ModelingCache(Path(tmp) / "e.sqlite")
            with patch("modeling.data_fetchers.tactical_fetcher.requests.get", side_effect=fake_get):
                rows = fetch_espn_league_match_history(info_nl, cache=cache, lookback_days=95)
            self.assertGreaterEqual(len(calls), 3)
            self.assertTrue(all("/apis/site/v2/sports/soccer/" in u for u, _ in calls))
            self.assertEqual(len(rows), 1)  # deduplicated

    def test_p0_1_cold_cache_history_loads_before_rest_days(self):
        ko = datetime(2026, 11, 10, 19, 0, tzinfo=timezone.utc)
        recent_dt = (ko - timedelta(days=2, hours=12)).strftime("%Y-%m-%d")
        fake_hist = [
            {
                "source": "espn", "league_code": "EREDIVISIE", "season": "2026",
                "match_id": f"m{i}", "match_date": recent_dt if i == 0 else (ko - timedelta(days=10 + i)).strftime("%Y-%m-%d"),
                "home_team": "PSV" if i == 0 else ("Feyenoord" if i % 2 == 0 else "Ajax"),
                "away_team": "Feyenoord" if i == 0 else ("PSV" if i % 2 == 0 else "Feyenoord"),
                "home_key": "psv" if i == 0 else ("feyenoord" if i % 2 == 0 else "ajax"),
                "away_key": "feyenoord" if i == 0 else ("psv" if i % 2 == 0 else "feyenoord"),
                "home_goals": 2, "away_goals": 1,
                "home_xg": None, "away_xg": None, "home_npxg": None, "away_npxg": None,
                "home_ppda": None, "away_ppda": None,
            }
            for i in range(24)
        ]

        with tempfile.TemporaryDirectory() as tmp:
            cache = ModelingCache(Path(tmp) / "cold.sqlite")

            def fake_fetch(info, cache=None, **kw):
                cache.upsert_match_history(fake_hist)
                return fake_hist

            with patch("modeling.signal_engine.fetch_espn_league_match_history", side_effect=fake_fetch) as mf, \
                 patch("modeling.signal_engine.get_match_tactical_profile", return_value={"available": False}), \
                 patch("modeling.signal_engine.fetch_kickoff_weather", return_value={"available": False, "weather_goal_mult": 1.0, "weather_flags": [], "adverse_weather": False}), \
                 patch("modeling.data_fetchers.lineup_fatigue.fetch_espn_standings", return_value=[]), \
                 patch("modeling.data_fetchers.lineup_fatigue.fetch_espn_match_injuries_and_lineups", return_value={"available": False}):
                res = analyze_match(
                    MatchInput(league="荷甲", home="埃因霍温", away="阿贾克斯", kickoff_utc=ko, euro_odds=(1.9, 3.6, 3.9)),
                    cache=cache,
                    enable_network=True,
                )
            mf.assert_called_once()
            self.assertTrue(res["model_mode"].startswith("history_mle("))
            self.assertLess(res["context"]["lam_h_mult"], 1.0)  # short_rest fatigue applied on cold cache

    def test_p0_2_summary_stats_league_avg_zero_safe_and_lambda_blending(self):
        # Average team in a 1.60 goals/match league should predict ~1.60 home-adv-adjusted goals, NOT 1.60^2 / 1.32
        avg_team = {"npxg_for": 1.50, "npxg_against": 1.50, "matches_played": 20}
        pred = predict_from_summary_stats(avg_team, avg_team, league_avg_goals=1.60, league_avg_metric=1.50, home_adv=1.0)
        self.assertAlmostEqual(pred["lambda_home"], 1.60, places=3)
        self.assertAlmostEqual(pred["lambda_away"], 1.60, places=3)

        # Explicit 0.0 must NOT be replaced by league average
        zero_att = {"npxg_for": 0.0, "npxg_against": 1.32, "matches_played": 20}
        pred_z = predict_from_summary_stats(zero_att, avg_team, league_avg_goals=1.32, league_avg_metric=1.32, home_adv=1.0)
        self.assertLess(pred_z["lambda_home"], 0.60)

        # Circular-import safety: entity_mapper still resolves CN->EN teams from jc_polymarket_monitor after import
        self.assertEqual(cn_to_en_key("埃因霍温"), "psv")
        self.assertEqual(cn_to_en_key("费耶诺德"), "feyenoord")

        # analyze_match blends dc_pred and market_implied lambdas for goals while keeping fundamental_1x2 pure
        with tempfile.TemporaryDirectory() as tmp:
            cache = ModelingCache(Path(tmp) / "blend.sqlite")
            cache.upsert_team_stats([
                {"source": "understat", "league_code": "EPL", "season": "2026", "team_key": "arsenal",
                 "team_name": "Arsenal", "matches_played": 20, "npxg_for": 2.4, "npxg_against": 0.7,
                 "xg_for": 2.5, "xg_against": 0.8, "goals_for": 2.4, "goals_against": 0.8,
                 "psxg_against": None, "ppda": None, "ppda_allowed": None, "field_tilt": None,
                 "finishing_luck": 0.0, "gk_luck": 0.0, "raw": {}},
                {"source": "understat", "league_code": "EPL", "season": "2026", "team_key": "chelsea",
                 "team_name": "Chelsea", "matches_played": 20, "npxg_for": 1.0, "npxg_against": 1.8,
                 "xg_for": 1.1, "xg_against": 1.8, "goals_for": 1.0, "goals_against": 1.8,
                 "psxg_against": None, "ppda": None, "ppda_allowed": None, "field_tilt": None,
                 "finishing_luck": 0.0, "gk_luck": 0.0, "raw": {}},
            ])
            res = analyze_match(
                MatchInput(
                    league="英超", home="阿森纳", away="切尔西",
                    euro_odds=(2.50, 3.30, 2.80),
                    asian_str="平博：主(0) 1.85 | 客 2.05",
                    total_line=2.5, total_odds=(1.95, 1.95),
                ),
                cache=cache,
                enable_network=False,
            )
            self.assertGreater(res["probs"]["fundamental_1x2"]["home"], 0.65)
            # Blended expected goals should sit strictly between strong-home dc_pred and balanced market_implied
            self.assertLess(res["goals"]["lambda_home"], 2.30)
            self.assertGreater(res["goals"]["lambda_home"], res["market_implied"]["lambda_home"])

    def test_p0_3_bfindex_back_lay_mapping(self):
        side = {"key": "主", "bid_price": 1.48, "ask_price": 1.47, "bid_vol": 1000, "ask_vol": 900}
        back, lay = market.bf_quote_pair(side)
        self.assertEqual((back, lay), (1.47, 1.48))

        jc = {
            "event_id": "1",
            "kickoff_ts": 1800005000,
            "bfindex": {"sides": [
                {"key": "主", "bid_price": 1.48, "ask_price": 1.47},
                {"key": "平", "bid_price": 4.60, "ask_price": 4.40},
                {"key": "客", "bid_price": 7.80, "ask_price": 7.40},
            ]},
        }
        src, prices = market.benchmark(jc)
        self.assertEqual(src, "Betfair")
        self.assertEqual(prices, (1.47, 4.40, 7.40))
        _, msg = anchor_tracks.track(jc, None, None, 1800000000)
        self.assertIn("BFindex买价", msg)

    def test_p1_kelly_variance_shin_z_pm_obi_and_ou_volume_guard(self):
        # 1. Payout-rate normalized Kelly variance == 0 when true probs are identical across 91%-98% payout books
        h = [1.96, 1.90, 1.82]
        d = [3.528, 3.42, 3.276]
        a = [4.312, 4.18, 4.004]
        self.assertEqual(m.calc_kelly_variance(h, d, a), [0.0, 0.0, 0.0])

        # Normal 7.5~8.5 longshot odds spread should stay damped (< 0.10)
        kv_long = m.calc_kelly_variance([1.35, 1.36, 1.34], [4.90, 4.80, 5.00], [7.50, 8.20, 8.50])
        self.assertLess(kv_long[2], 0.10)

        # 2. Retail 8%-11% margins must not trigger shin_z_alert >= 0.035; pin_euro & std_fallback exposed
        entry = {
            "match_num": "周二001", "bf_id": "99", "home": "主队", "away": "客队",
            "companies": [
                {"name": "澳*", "euro": [1.35, 4.40, 6.80], "ah": {"home_water": 0.90, "line": -1.25, "away_water": 0.95}},
                {"name": "36*", "euro": [1.38, 4.50, 7.00]},
                {"name": "威*", "euro": [1.36, 4.30, 6.90]},
                {"name": "平*", "euro": [1.41, 4.75, 7.90]},
            ],
            "top10_std": {"home": [{"amount": 100000, "price": 1.41, "side": "买", "time": "2026/12/22 18:00"}]},
        }
        bm = bfp.summarize_bf_bookmakers(entry, bf_total_vol=500000, kickoff_ts=1797940800)
        self.assertFalse(bm["shin_z_alert"])
        self.assertEqual(bm["pin_euro"], [1.41, 4.75, 7.90])
        self.assertEqual(bm["top10"]["std_fallback"]["home"]["buy"], 100000)

        # 3. Demeaned PM 3-way negRisk OBI
        negrisk = [
            {"prob": 50.0, "vol": 5000, "obi": -0.32},
            {"prob": 25.0, "vol": 5000, "obi": -0.30},
            {"prob": 25.0, "vol": 5000, "obi": -0.34},
        ]
        self.assertAlmostEqual(market.pm_adjusted_obi(negrisk[0], negrisk), 0.0, places=4)
        dump = [
            {"prob": 50.0, "vol": 5000, "obi": -0.68},
            {"prob": 25.0, "vol": 5000, "obi": -0.18},
            {"prob": 25.0, "vol": 5000, "obi": -0.16},
        ]
        self.assertLess(market.pm_adjusted_obi(dump[0], dump), -0.30)

        # 4. _extract_total_line_and_odds ignores $0 / < $2000 PM totals
        pm_illiquid = {"totals": {"2.5球": {"over_prob": 55.0, "under_prob": 45.0, "vol": 50.0}}}
        self.assertEqual(_extract_total_line_and_odds({}, pm_illiquid), (2.5, None))
        pm_liquid = {"totals": {"3.0球": {"over_prob": 55.0, "under_prob": 45.0, "vol": 5000.0}}}
        line, odds = _extract_total_line_and_odds({}, pm_liquid)
        self.assertEqual(line, 3.0)
        self.assertIsNotNone(odds)

    def test_p2_asian_lean_ou25_bias_neutral_lineup_and_cn_score_disambiguation(self):
        # Cross-zero handicap flip & level-ball retreat
        flip = m.analyze_asian_lean("初(平/半 | 0.95/0.90) -> 即(受平/半 | 0.92/0.94)", "")
        self.assertEqual(flip["side"], "away")
        self.assertIn("转盘", flip["label"])
        retreat = m.analyze_asian_lean("初(半球 | 0.90/0.95) -> 即(平手 | 0.92/0.92)", "")
        self.assertEqual(retreat["side"], "away")
        self.assertIn("平手", retreat["label"])

        # Binary O/U 2.5 Top-1 bias for confident accurate Under predictions (p_over=0.25, actual=0 -> 15/15 hit)
        rows = [
            {"status": "settled", "result": "主胜", "score": "1:0", "model_over_25": "0.25"}
            for _ in range(15)
        ]
        ev = evaluate_settled_records(rows)
        self.assertLess(ev["totals_eval"]["ou25_ece"]["bias"], 0.0)
        self.assertEqual(ev["totals_eval"]["ou25_ece"]["status"], "underconfident")

        # Neutral-venue reversed homeAway lineup matching
        summary = {
            "rosters": [
                {"team": {"displayName": "Chelsea"}, "homeAway": "home", "formation": "4-2-3-1",
                 "roster": [{"starter": True} for _ in range(11)]},
                {"team": {"displayName": "Arsenal"}, "homeAway": "away", "formation": "4-3-3",
                 "roster": [{"starter": True} for _ in range(11)]},
            ]
        }
        lu = parse_espn_summary_injuries_and_lineups(summary, "Arsenal", "Chelsea")
        self.assertTrue(lu["lineups_confirmed"])
        self.assertEqual(lu["home_formation"], "4-3-3")
        self.assertEqual(lu["away_formation"], "4-2-3-1")

        # 500.com Chinese club disambiguation
        cn_matches = [
            {"biz_date": "2026-12-20", "home": "巴黎fc", "away": "里昂", "score": "0:2"},
            {"biz_date": "2026-12-20", "home": "国际米兰", "away": "拉齐奥", "score": "3:0"},
        ]
        self.assertEqual(dr.lookup_cn_score({"biz_date": "2026-12-20", "home": "巴黎", "away": "里昂"}, cn_matches), "")
        self.assertEqual(dr.lookup_cn_score({"biz_date": "2026-12-20", "home": "米兰", "away": "拉齐奥"}, cn_matches), "")
        self.assertEqual(dr.lookup_cn_score({"biz_date": "2026-12-20", "home": "国际米兰", "away": "拉齐奥"}, cn_matches), "3:0")
