"""Unit tests for P0-P3 actuarial upgrades:
P0: Big-trade time-decay weighting + CLV & model calibration closed loop.
P1: ESPN player-level injuries & confirmed starting lineups -> dynamic goal multipliers + upset score.
P2: Sharp-vs-Soft bookmaker leader/follower divergence & AH water split.
P3: All-league ESPN match history -> time-decayed Dixon-Coles MLE (home/away split + SoS).
"""

from __future__ import annotations

import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from bfindex_csv_parser import _big_trade_time_weight, summarize_std_big_trades
from modeling.cache import ModelingCache
from modeling.data_fetchers.lineup_fatigue import (
    compute_dynamic_goal_multipliers,
    parse_espn_summary_injuries_and_lineups,
)
from modeling.data_fetchers.tactical_fetcher import parse_espn_scoreboard_history
from modeling.dixon_coles import predict_from_summary_stats
from modeling.evaluator import evaluate_settled_records
from modeling.microstructure_factors import calc_sharp_vs_soft_divergence, evaluate_microstructure_factors
from modeling.monitor_adapter import build_quant_fallback_strategies, build_quant_html, run_prematch_quant
from modeling.signal_engine import MatchInput, analyze_match, compute_upset_score


class TestActuarialUpgrades(unittest.TestCase):
    def test_p0_big_trade_time_decay_and_clv_evaluator(self) -> None:
        self.assertEqual(_big_trade_time_weight(1.5), 1.5)
        self.assertEqual(_big_trade_time_weight(6.0), 1.0)
        self.assertEqual(_big_trade_time_weight(18.0), 0.5)

        trades = [
            {"market": "标盘", "option": "主胜", "side": "卖", "amount": 20000, "pct": 12.0, "hours_before_kickoff": 1.2},
            {"market": "标盘", "option": "主胜", "side": "买", "amount": 20000, "pct": 11.0, "hours_before_kickoff": 20.0},
        ]
        s = summarize_std_big_trades(trades)
        # Raw sell == buy (20k vs 20k), but time-weighted sell is 30k vs 10k!
        self.assertEqual(s["home"]["weighted_sell"], 30000)
        self.assertEqual(s["home"]["weighted_buy"], 10000)
        self.assertEqual(s["home"]["late_sell"], 20000)

        ua = compute_upset_score(
            sharp_1x2={"home": 0.62, "draw": 0.22, "away": 0.16},
            fund_1x2=None,
            tactical={},
            dynamic={},
            weather={},
            bf_big_trade_std=s,
            tier=1,
        )
        self.assertTrue(any("距开赛3h内" in r for r in ua["reasons"]))

        # Verify evaluator computes both model calibration and CLV from new CSV schema
        rows = [
            {
                "status": "settled",
                "result": "主胜",
                "euro_h": "1.80",
                "euro_d": "3.60",
                "euro_a": "4.50",
                "model_h": "0.56",
                "model_d": "0.24",
                "model_a": "0.20",
                "signal_side": "主胜",
                "signal_entry_odds": "1.95",
                "entry_source": "Pinnacle", "close_source": "Pinnacle",
                "entry_at": "2025-01-01T08:00:00+00:00", "close_at": "2025-01-01T11:59:00+00:00",
                "kickoff_ts": 1735732800, "close_h": 1.80, "close_d": 3.60, "close_a": 4.50,
                "upset_score": "15",
                "upset_hit": "0",
            }
        ]
        ev = evaluate_settled_records(rows)
        self.assertEqual(ev["model_n"], 1)
        self.assertEqual(ev["clv_n"], 1)
        self.assertGreater(ev["avg_clv"], 0.0)

    def test_p1_espn_summary_injuries_and_lineups(self) -> None:
        payload = {
            "injuries": [
                {
                    "team": {"displayName": "Arsenal"},
                    "injuries": [
                        {"athlete": {"shortName": "B. Saka", "position": {"abbreviation": "FW"}}, "status": "Out"},
                        {"athlete": {"shortName": "D. Rice", "position": {"abbreviation": "MF"}}, "status": "Out"},
                        {"athlete": {"shortName": "D. Raya", "position": {"abbreviation": "GK"}}, "status": "Doubtful"},
                    ],
                },
                {
                    "team": {"displayName": "Chelsea"},
                    "injuries": [],
                },
            ],
            "rosters": [
                {
                    "homeAway": "home",
                    "team": {"displayName": "Arsenal"},
                    "formation": "4-3-3",
                    "roster": [{"starter": True} for _ in range(11)],
                },
                {
                    "homeAway": "away",
                    "team": {"displayName": "Chelsea"},
                    "formation": "4-2-3-1",
                    "roster": [{"starter": True} for _ in range(11)],
                },
            ],
        }
        parsed = parse_espn_summary_injuries_and_lineups(payload, "Arsenal", "Chelsea")
        self.assertTrue(parsed["available"])
        self.assertTrue(parsed["lineups_confirmed"])
        self.assertEqual(parsed["home_formation"], "4-3-3")
        self.assertAlmostEqual(parsed["home_missing_share"], 0.145, places=3)
        self.assertEqual(parsed["away_missing_share"], 0.0)
        self.assertIn("双方首发已公布(4-3-3 vs 4-2-3-1)", parsed["summary_note"])
        self.assertIn("主缺阵(3)", parsed["summary_note"])

        mults = compute_dynamic_goal_multipliers(
            home_missing_share=parsed["home_missing_share"],
            away_missing_share=parsed["away_missing_share"],
        )
        self.assertLess(mults["lam_h_mult"], 0.95)
        self.assertEqual(mults["lam_a_mult"], 1.0)

        # Upset score should flag strong favorite injury depletion
        ua = compute_upset_score(
            sharp_1x2={"home": 0.62, "draw": 0.22, "away": 0.16},
            fund_1x2=None,
            tactical={},
            dynamic={"lineup_injury": parsed},
            weather={},
        )
        self.assertTrue(any("强队伤停减员" in r for r in ua["reasons"]))

    def test_p2_sharp_vs_soft_bookmaker_divergence(self) -> None:
        # Soft books push home down to 1.75 (impl ~54%) while Pinnacle holds 2.00 (impl ~48%) -> soft_overheated
        div = calc_sharp_vs_soft_divergence(
            pin_odds=(2.00, 3.55, 3.80),
            soft_odds=(1.75, 3.60, 4.30),
            ah_water_split=+0.12,
        )
        self.assertIsNotNone(div)
        self.assertEqual(div["signal"], "soft_overheated")
        self.assertEqual(div["hot_side"], "home")
        self.assertIn("散户庄偏热", div["note"])
        self.assertIn("亚盘水差", div["note"])

        micro = evaluate_microstructure_factors(
            sharp_1x2={"home": 0.48, "draw": 0.27, "away": 0.25},
            euro_odds=(2.00, 3.55, 3.80),
            soft_odds=(1.75, 3.60, 4.30),
            ah_water_split=+0.12,
        )
        self.assertTrue(any("散户庄偏热" in h for h in micro["highlights"]))

    def test_p3_all_league_espn_history_dixon_coles_mle(self) -> None:
        # Build synthetic 30-match Eredivisie scoreboard payload from ESPN
        teams = ["PSV Eindhoven", "Feyenoord", "Ajax", "AZ Alkmaar", "FC Twente", "FC Utrecht"]
        events = []
        base_dt = datetime(2026, 9, 1, tzinfo=timezone.utc)
        eid = 1000
        for round_idx in range(2):
            for i in range(len(teams)):
                for j in range(i + 1, len(teams)):
                    h_t, a_t = (teams[i], teams[j]) if round_idx == 0 else (teams[j], teams[i])
                    hg = 2 if i < j else 1
                    ag = 1 if i < j else 2
                    events.append(
                        {
                            "id": str(eid),
                            "date": (base_dt + timedelta(days=eid - 1000)).strftime("%Y-%m-%dT18:00Z"),
                            "competitions": [
                                {
                                    "status": {"type": {"completed": True}},
                                    "competitors": [
                                        {"homeAway": "home", "score": str(hg), "team": {"displayName": h_t}},
                                        {"homeAway": "away", "score": str(ag), "team": {"displayName": a_t}},
                                    ],
                                }
                            ],
                        }
                    )
                    eid += 1

        rows = parse_espn_scoreboard_history({"events": events}, league_code="EREDIVISIE", season="2026")
        self.assertEqual(len(rows), 30)

        with tempfile.TemporaryDirectory() as tmp:
            cache = ModelingCache(Path(tmp) / "test.sqlite")
            cache.upsert_match_history(rows)
            res = analyze_match(
                MatchInput(
                    league="荷甲",
                    home="埃因霍温",
                    away="费耶诺德",
                    euro_odds=(1.75, 3.90, 4.40),
                    asian_str="平博：主(-0.75) 1.95 | 客 1.95",
                ),
                cache=cache,
                enable_network=False,
            )
            self.assertTrue(res["model_mode"].startswith("history_mle("))
            self.assertIsNotNone(res["probs"]["fundamental_1x2"])

            # Verify quant HTML safely renders lineup_injury when attached
            res["context"]["lineup_injury"] = {"summary_note": "双方首发已公布(4-3-3 vs 4-2-3-1)"}
            html = build_quant_html(res)
            self.assertIn("伤停/首发", html)

    def test_early_season_shrinkage_and_steady_pick_guard(self) -> None:
        # 2-game early-season extreme stats (like Adelaide GA=2.5 vs Brisbane GA=0.6) should be shrunk strongly
        pred_small = predict_from_summary_stats(
            {"goals_for": 1.0, "goals_against": 2.5, "matches_played": 2},
            {"goals_for": 1.2, "goals_against": 0.6, "matches_played": 2},
        )
        self.assertLess(pred_small["probs_1x2"]["away"], 0.45)

        # Fallback steady pick must NEVER put a 2.65 underdog into 稳胆
        item = {
            "jc": {
                "match_num": "周二001",
                "home": "阿德莱德",
                "away": "布里斯班",
                "had": [2.09, 3.52, 2.65],
                "hhad": [4.05, 4.05, 1.55],
            },
            "quant": {
                "probs": {"blended_1x2": {"home": 0.415, "draw": 0.253, "away": 0.332}},
                "upset_alert": {"score": 10},
            },
        }
        strat = build_quant_fallback_strategies([item])
        # Must never pick the 2.65 underdog "负" as 稳胆; if 稳胆 exists it can only be low-odds 让负(1.55)
        if "稳胆" in strat:
            self.assertNotEqual(strat["稳胆"]["legs"][0]["pick"], "负")
        # Without hhad, no steady favorite exists -> 稳胆 must stay empty
        item_no_hhad = dict(item, jc={k: v for k, v in item["jc"].items() if k != "hhad"})
        strat2 = build_quant_fallback_strategies([item_no_hhad])
        self.assertNotIn("稳胆", strat2)

    def test_three_way_kelly_dispersion_and_net_loss_ratio(self) -> None:
        import ai_cost
        from ai_channels import Channels
        from jc_polymarket_monitor import evaluate_signal_tags
        from modeling.microstructure_factors import evaluate_microstructure_factors
        from modeling.monitor_adapter import calc_bf_net_loss_ratio
        from modeling.signal_engine import compute_upset_score

        # 1. Away Kelly variance = 0.23 (std ~0.048) with low fav variance (0.04) must trigger [冷-凯利分歧]
        jc = {
            "had": [1.38, 4.35, 6.20],
            "euro": [1.45, 4.40, 6.50],
            "kelly_var": [0.04, 0.08, 0.23],
            "bf500": {
                "total_vol": 100000,
                "sides": [
                    {"key": "主", "vol": 80000, "pnl": "-28000", "hot_num": 32},
                    {"key": "平", "vol": 12000, "pnl": "35000", "hot_num": -10},
                    {"key": "客", "vol": 8000, "pnl": "40000", "hot_num": -15},
                ],
            },
        }
        nlr = calc_bf_net_loss_ratio(jc)
        self.assertAlmostEqual(nlr or 0.0, 0.28, places=3)

        micro = evaluate_microstructure_factors(
            sharp_1x2={"home": 0.68, "draw": 0.20, "away": 0.12},
            bf_net_loss_ratio=nlr,
        )
        self.assertAlmostEqual(micro.get("bf_net_loss_ratio") or 0.0, 0.28, places=3)

        upset = compute_upset_score(
            sharp_1x2={"home": 0.68, "draw": 0.20, "away": 0.12},
            fund_1x2=None,
            tactical={},
            dynamic={},
            weather={},
            microstructure=micro,
            kelly_var=(0.04, 0.08, 0.23),
            bf_net_loss_ratio=nlr,
        )
        self.assertTrue(any("三项凯利分歧" in r for r in upset["reasons"]))

        tags = evaluate_signal_tags(jc, {}, None, False, quant={"microstructure": micro})
        self.assertIn("[冷-凯利分歧]", tags)

        # 2. Offline / empty API key safety for web injury search fallback + bf_arb + quant HTML rendering
        with unittest.mock.patch.dict("os.environ", {}, clear=True):
            note, cached = ai_cost.injuries(Channels(), [{"key": "k1", "home": "A", "away": "B"}], {})
            self.assertIn("未联网", note)
            self.assertFalse(cached)
        arb_jc = {
            "bf_arb": {
                "total_vol": 10000,
                "sides": [
                    {"pct": 70.0, "vol": 7000, "odd": 1.80},
                    {"pct": 20.0, "vol": 2000, "odd": 3.50},
                    {"pct": 10.0, "vol": 1000, "odd": 5.00},
                ],
            }
        }
        self.assertAlmostEqual(calc_bf_net_loss_ratio(arb_jc) or 0.0, 0.26, places=3)
        bfi_jc = {
            "bfindex": {
                "total_vol": 28392,
                "sides": [
                    {"key": "主", "vol": 15990, "price": 2.24},
                    {"key": "平", "vol": 5052, "price": 3.60},
                    {"key": "客", "vol": 7350, "price": 3.20},
                ],
            }
        }
        self.assertAlmostEqual(calc_bf_net_loss_ratio(bfi_jc) or 0.0, 0.2615, places=3)
        from modeling.monitor_adapter import build_quant_html
        q_html = build_quant_html(
            {"probs": {"blended_1x2": {"home": 0.5, "draw": 0.25, "away": 0.25}}, "context": {}},
            web_injury_note="主队主力中卫停赛",
        )
        self.assertIn("联网伤停/大名单风险", q_html)
        self.assertIn("主队主力中卫停赛", q_html)

    def test_conditional_scoreline_recommendations(self) -> None:
        from modeling.signal_engine import derive_conditional_scorelines

        # 1. Clean favorite + Over 2.5 (>=60%) + BTTS
        rs_over = derive_conditional_scorelines(
            lambda_home=2.15,
            lambda_away=1.05,
            blended_1x2={"home": 0.62, "draw": 0.21, "away": 0.17},
            upset_score=10,
        )
        self.assertGreaterEqual(rs_over["over_25_prob"], 0.60)
        self.assertTrue(rs_over["is_clean_fav"])
        scores_over = [x["score"] for x in rs_over["picks"]]
        self.assertTrue(any(s in scores_over for s in ("2:1", "3:1", "3:2")))

        # 2. Under regime + Draw/Upset risk must include draw & underdog coverage
        rs_upset = derive_conditional_scorelines(
            lambda_home=1.10,
            lambda_away=0.95,
            blended_1x2={"home": 0.40, "draw": 0.31, "away": 0.29},
            upset_score=42,
        )
        self.assertFalse(rs_upset["is_clean_fav"])
        scores_upset = [x["score"] for x in rs_upset["picks"]]
        self.assertTrue(any(s in scores_upset for s in ("1:1", "0:0")))
        self.assertTrue(any(int(s.split(":")[1]) > int(s.split(":")[0]) for s in scores_upset))

    def test_lineup_only_still_triggers_web_injury_and_renders_both(self) -> None:
        from unittest.mock import MagicMock, patch

        import jc_polymarket_monitor as mon
        from modeling.monitor_adapter import build_quant_html

        # 1. ESPN has confirmed lineups (available=True) but empty injuries -> must still query Gemini Search
        item_lineup_only = {
            "jc": {"key": "k_machida", "league": "日职", "home": "町田泽维亚", "away": "神户胜利船", "phase": "临场"},
            "quant": {
                "probs": {"blended_1x2": {"home": 0.24, "draw": 0.25, "away": 0.51}},
                "context": {
                    "lineup_injury": {
                        "available": True,
                        "lineups_confirmed": True,
                        "home_injuries": [],
                        "away_injuries": [],
                        "summary_note": "双方首发已公布(4-2-3-1 vs 3-4-2-1)",
                    }
                },
            },
        }
        # ESPN already has injuries -> must be skipped
        item_with_espn_inj = {
            "jc": {"key": "k_arsenal", "league": "英超", "home": "阿森纳", "away": "切尔西", "phase": "临场"},
            "quant": {
                "context": {
                    "lineup_injury": {
                        "available": True,
                        "lineups_confirmed": True,
                        "home_injuries": ["Saka(F/缺)"],
                        "away_injuries": [],
                        "summary_note": "双方首发已公布(4-3-3 vs 4-2-3-1) | 主缺阵(1): Saka(F/缺)",
                    }
                }
            },
        }
        fake_resp = MagicMock(status_code=200)
        fake_resp.json.return_value = {
            "output": {
                "search_info": {"search_results": [{"index": 1, "url": "https://jleague.jp/news/1"}]},
                "choices": [{"finish_reason": "stop", "message": {"content": [{"text": "[1] 町田主力前锋伤缺[ref_1]"}]}}],
            }
        }
        draft_resp = MagicMock(status_code=200)
        draft_resp.json.return_value = {
            "choices": [{"finish_reason": "stop", "message": {"content": '{"k_machida":{"text":"【评级与倾向】客胜","primary_1x2":"AWAY"},"k_arsenal":{"text":"【评级与倾向】主胜","primary_1x2":"HOME"}}'}}]
        }
        with patch.dict("os.environ", {"DASHSCOPE_API_KEY": "test-key", "AI_ENABLE_MINIMAX": "false"}, clear=True), \
             patch("requests.post", side_effect=[fake_resp, draft_resp]) as mock_post, \
             patch.object(mon, "_build_match_brief", side_effect=lambda it: {"key": it["jc"]["key"]}):
            mon.fetch_batch_analysis([item_lineup_only, item_with_espn_inj])
        sent_search_prompt = mock_post.call_args_list[0].kwargs["json"]["input"]["messages"][0]["content"][0]["text"]
        self.assertIn("町田泽维亚", sent_search_prompt)
        self.assertNotIn("阿森纳", sent_search_prompt)
        self.assertIn("jleague.jp", item_lineup_only["jc"].get("web_injury_note", ""))
        self.assertEqual((item_lineup_only["jc"].get("web_injury_detail") or {}).get("text"), "町田主力前锋伤缺")

        # 2. Both ESPN lineup summary_note and web_injury_detail must render together
        html = build_quant_html(
            item_lineup_only["quant"],
            web_injury_note=item_lineup_only["jc"]["web_injury_note"],
            web_injury_detail=item_lineup_only["jc"].get("web_injury_detail"),
        )
        self.assertIn("双方首发已公布(4-2-3-1 vs 3-4-2-1)", html)
        self.assertIn("联网伤停检索", html)
        self.assertIn("町田主力前锋伤缺", html)


if __name__ == "__main__":
    unittest.main(verbosity=2)
