import math
import unittest

from bfindex_csv_parser import (
    analyze_ah_trajectory,
    analyze_ou_trajectory,
    build_bf_bookmakers_html,
    build_bf_top10_html,
    build_bfindex_ai_brief,
    build_bfindex_html,
    compute_bfindex_changes,
    extract_bfindex_snapshot,
    summarize_bf_bookmakers,
    summarize_match_top10,
    summarize_ou_big_trades,
)
from modeling.devig import (
    calc_kelly,
    calc_kelly_baker_mchale,
    devig_1x2,
    pm_liquidity_weight,
)
from modeling.dixon_coles import (
    build_score_matrix,
    compare_totals_markets,
    compute_goal_tempo_adjustments,
    derive_total_goals_distribution,
    devig_jqs_odds,
    fit_dixon_coles_from_history,
)
from modeling.evaluator import (
    brier_score_ou25,
    build_evaluation_html,
    compute_ece,
    evaluate_settled_records,
    log_loss_ou25,
)
from modeling.monitor_adapter import _extract_total_line_and_odds, build_quant_html
from modeling.signal_engine import MatchInput, analyze_match, format_brief_for_ai


class TotalsUpgradeTests(unittest.TestCase):
    def test_bivariate_poisson_increases_dispersion_and_tails(self):
        m0 = build_score_matrix(1.5, 1.2, rho=-0.05, max_goals=8, lam_shared=0.0)
        m1 = build_score_matrix(1.5, 1.2, rho=-0.05, max_goals=8, lam_shared=0.15)
        d0 = derive_total_goals_distribution(m0)
        d1 = derive_total_goals_distribution(m1)
        self.assertAlmostEqual(sum(d1["buckets"].values()), 1.0, places=5)
        # Bivariate Poisson shared tempo increases total-goals dispersion (Var / Mean)
        self.assertGreater(d1["dispersion"], d0["dispersion"])
        # Tail mass at 4+ goals is higher under positive shared tempo
        tail0 = sum(d0["buckets"][k] for k in ("4球", "5球", "6球", "7+球"))
        tail1 = sum(d1["buckets"][k] for k in ("4球", "5球", "6球", "7+球"))
        self.assertGreater(tail1, tail0)
        self.assertIn("2.25", d1["ou_curve"])
        self.assertIn("2.75", d1["ou_curve"])

    def test_tempo_and_regression_adjustments(self):
        high_press = {
            "available": True,
            "home": {"ppda": 8.5, "field_tilt": 0.54, "finishing_luck": 0.45, "gk_luck": 0.0},
            "away": {"ppda": 9.8, "field_tilt": 0.46, "finishing_luck": -0.40, "gk_luck": 0.35},
        }
        adj = compute_goal_tempo_adjustments(high_press)
        self.assertGreaterEqual(adj["lam_shared"], 0.12)
        self.assertGreater(adj["tempo_mult"], 1.0)
        self.assertLess(adj["reg_h_mult"], 1.0)  # positive finishing_luck shrinks downward
        self.assertGreater(adj["reg_a_mult"], 1.0)  # negative finishing_luck rebounds upward
        self.assertTrue(adj["notes"])

        siege_vs_bus = {
            "available": True,
            "home": {"ppda": 9.0, "field_tilt": 0.66},
            "away": {"ppda": 15.2, "field_tilt": 0.34},
        }
        adj2 = compute_goal_tempo_adjustments(siege_vs_bus)
        self.assertLessEqual(adj2["lam_shared"], 0.03)
        self.assertLess(adj2["tempo_mult"], 1.0)

    def test_power_devig_jqs_and_market_comparison(self):
        jqs = {
            "0球": 11.0, "1球": 4.8, "2球": 3.4, "3球": 3.6,
            "4球": 5.2, "5球": 9.5, "6球": 18.0, "7+球": 28.0,
        }
        jm = devig_jqs_odds(jqs)
        self.assertIsNotNone(jm)
        self.assertAlmostEqual(sum(jm["probs"].values()), 1.0, places=5)
        # Power devig removes favorite-longshot bias: 7+ tail must be smaller than multiplicative
        mult_7p = (1.0 / 28.0) / sum(1.0 / o for o in jqs.values())
        self.assertLess(jm["probs"]["7+球"], mult_7p)
        self.assertGreater(jm["implied_mean"], 2.0)
        self.assertLess(jm["implied_mean"], 3.5)

        mat = build_score_matrix(1.8, 1.3, rho=-0.05, lam_shared=0.10)
        dist = derive_total_goals_distribution(mat)
        cmp = compare_totals_markets(
            dist,
            jqs_odds=jqs,
            pm_totals={"2.5球": {"over_prob": 52.0, "vol": 8500}, "3.5球": {"over_prob": 30.0, "vol": 3200}},
        )
        self.assertIsNotNone(cmp)
        self.assertEqual(len(cmp["pm_totals_curve"]), 2)
        self.assertEqual(len(cmp["jqs_ev_all"]), 8)

    def test_bfindex_ou_big_trades_and_trajectory(self):
        trades = [
            {"market": "标盘", "option": "主胜", "side": "买", "amount": 50000, "pct": 20.0, "hours_before_kickoff": 2.0},
            {"market": "大小", "option": "大", "side": "买", "amount": 16000, "pct": 12.0, "hours_before_kickoff": 2.0},
            {"market": "大小", "option": "小", "side": "卖", "amount": 8000, "pct": 25.0, "hours_before_kickoff": 4.0},
        ]
        ou_sum = summarize_ou_big_trades(trades)
        self.assertIsNotNone(ou_sum)
        self.assertEqual(ou_sum["over"]["buy"], 16000)
        self.assertEqual(ou_sum["over"]["late_buy"], 16000)
        self.assertEqual(ou_sum["under"]["sell"], 8000)
        self.assertIn("限量样本", ou_sum["summary_text"])

        init_ou = {"line": "2.5球", "over": {"price": 1.92}, "under": {"price": 1.96}, "total_vol": 20000}
        cur_ou = {"line": "2.75球", "over": {"price": 2.05}, "under": {"price": 1.84}, "total_vol": 45000}
        traj = analyze_ou_trajectory(cur_ou, init_ou)
        self.assertIsNotNone(traj)
        self.assertEqual(traj["line_delta"], 0.25)
        self.assertIn("升盘高水", traj["signal"])

    def test_analyze_match_totals_brief_and_html(self):
        jqs = {
            "0球": 11.0, "1球": 4.8, "2球": 3.4, "3球": 3.6,
            "4球": 5.2, "5球": 9.5, "6球": 18.0, "7+球": 28.0,
        }
        ou_traj = analyze_ou_trajectory(
            {"line": "2.5球", "over": {"price": 1.82}, "under": {"price": 2.06}},
            {"line": "2.5球", "over": {"price": 1.92}, "under": {"price": 1.95}},
        )
        ou_flow = summarize_ou_big_trades(
            [{"market": "大小", "option": "大", "side": "买", "amount": 12000, "pct": 14.0, "hours_before_kickoff": 1.5}]
        )
        inp = MatchInput(
            league="英超",
            home="阿森纳",
            away="切尔西",
            euro_odds=(1.85, 3.60, 4.20),
            jc_odds=(1.70, 3.45, 3.90),
            asian_str="平博：主(-0.5) 1.88 | 客 2.02",
            total_line=2.5,
            total_odds=(1.82, 2.06),
            jqs_odds=jqs,
            pm_totals={"2.5球": {"over_prob": 56.0, "vol": 12000}},
            bf_big_trade_ou=ou_flow,
            ou_lean=ou_traj,
            anchor_source="Pinnacle",
        )
        res = analyze_match(inp, enable_network=False)
        ta = (res.get("goals") or {}).get("totals_analysis")
        self.assertIsNotNone(ta)
        self.assertIsNotNone(ta.get("jqs_market"))
        brief = format_brief_for_ai(res)
        self.assertIn("总进球/大小球模型", brief)
        self.assertIn("PM=", brief)
        self.assertIn("平盘大球降水", brief)
        self.assertIn("BF大小大单", brief)
        # Retail Jingcai JQS must not fire divergence warnings
        self.assertFalse(any("竞彩" in w for w in (ta.get("warnings") or [])))

        html = build_quant_html(res)
        self.assertIn("大小球与总进球", html)
        self.assertNotIn("白话解读与建议方向", html)

    def test_evaluator_ou25_and_total_goals_metrics(self):
        self.assertAlmostEqual(brier_score_ou25(0.6, 3), 0.16, places=6)
        self.assertAlmostEqual(log_loss_ou25(0.6, 3), -math.log(0.6), places=5)
        rows = [
            {
                "status": "settled", "result": "主胜", "score": "2:1",
                "euro_h": "1.9", "euro_d": "3.5", "euro_a": "4.0",
                "model_h": "0.52", "model_d": "0.26", "model_a": "0.22",
                "model_over_25": "0.60", "model_exp_total": "2.80",
            },
            {
                "status": "settled", "result": "平局", "score": "1:0",
                "euro_h": "2.2", "euro_d": "3.2", "euro_a": "3.4",
                "model_h": "0.42", "model_d": "0.29", "model_a": "0.29",
                "model_over_25": "0.40", "model_exp_total": "2.20",
            },
        ]
        ev = evaluate_settled_records(rows)
        te = ev["totals_eval"]
        self.assertEqual(te["ou25_n"], 2)
        self.assertAlmostEqual(te["ou25_brier"], 0.16, places=4)
        self.assertAlmostEqual(te["ou25_hit_rate"], 1.0, places=4)
        self.assertEqual(te["exp_total_n"], 2)
        self.assertAlmostEqual(te["exp_total_mae"], 0.7, places=4)
        self.assertAlmostEqual(te["exp_total_bias"], 0.5, places=4)
        html = build_evaluation_html(ev)
        self.assertIn("大小球/总进球回测校准", html)

    def test_bfindex_cross_round_index_changes_html_and_brief(self):
        base_bfi = {
            "total_vol": 50000,
            "ah_ratio": "4.0%",
            "sides": [
                {"key": "主", "name": "主队", "vol": 30000, "pct": 60.0, "prop": "60%", "price": 1.92, "index": 42, "pnl": -12.0, "kelly": 0.08, "bid_vol": 2000, "bid_price": 1.93, "ask_vol": 1500, "ask_price": 1.91},
                {"key": "平", "name": "平局", "vol": 10000, "pct": 20.0, "prop": "20%", "price": 3.80, "index": 30, "pnl": 8.0, "kelly": 0.10, "bid_vol": 1000, "bid_price": 3.85, "ask_vol": 1000, "ask_price": 3.75},
                {"key": "客", "name": "客队", "vol": 10000, "pct": 20.0, "prop": "20%", "price": 4.20, "index": 28, "pnl": 10.0, "kelly": 0.12, "bid_vol": 500, "bid_price": 4.30, "ask_vol": 600, "ask_price": 4.10},
            ],
            "ou": {
                "line": "2.5球",
                "total_vol": 10000,
                "over": {"key": "大", "name": "大2.5", "vol": 5500, "pct": 55.0, "prop": "55%", "price": 1.85, "index": 50, "pnl": -5.0, "bid_vol": 500, "ask_vol": 500},
                "under": {"key": "小", "name": "小2.5", "vol": 4500, "pct": 45.0, "prop": "45%", "price": 2.05, "index": 50, "pnl": 5.0, "bid_vol": 400, "ask_vol": 400},
            },
            "ah_top": [
                {
                    "line": "-0.5",
                    "total_vol": 20000,
                    "home": {"name": "Home -0.5", "vol": 12000, "pct": 60.0, "prop": "60%", "price": 1.90, "bid_vol": 1000, "ask_vol": 1000},
                    "away": {"name": "Away +0.5", "vol": 8000, "pct": 40.0, "prop": "40%", "price": 2.02, "bid_vol": 800, "ask_vol": 800},
                }
            ],
        }
        cur_bfi = {
            "total_vol": 68000,
            "ah_ratio": "5.2%",
            "sides": [
                {"key": "主", "name": "主队", "vol": 46000, "pct": 67.6, "prop": "68%", "price": 1.82, "index": 54, "pnl": -32.0, "kelly": 0.06, "bid_vol": 9500, "bid_price": 1.83, "ask_vol": 1500, "ask_price": 1.81},
                {"key": "平", "name": "平局", "vol": 12000, "pct": 17.6, "prop": "18%", "price": 3.85, "index": 26, "pnl": 12.0, "kelly": 0.11, "bid_vol": 1000, "bid_price": 3.90, "ask_vol": 1000, "ask_price": 3.80},
                {"key": "客", "name": "客队", "vol": 10000, "pct": 14.7, "prop": "15%", "price": 4.40, "index": 20, "pnl": 18.0, "kelly": 0.15, "bid_vol": 500, "bid_price": 4.50, "ask_vol": 600, "ask_price": 4.30},
            ],
            "ou": {
                "line": "2.5球",
                "total_vol": 15000,
                "over": {"key": "大", "name": "大2.5", "vol": 10500, "pct": 70.0, "prop": "70%", "price": 1.72, "index": 62, "pnl": -22.0, "bid_vol": 900, "ask_vol": 600},
                "under": {"key": "小", "name": "小2.5", "vol": 4500, "pct": 30.0, "prop": "30%", "price": 2.24, "index": 38, "pnl": 14.0, "bid_vol": 400, "ask_vol": 400},
            },
            "ah_top": [
                {
                    "line": "-0.5",
                    "total_vol": 32000,
                    "home": {"name": "Home -0.5", "vol": 24000, "pct": 75.0, "prop": "75%", "price": 1.80, "bid_vol": 2500, "ask_vol": 1200},
                    "away": {"name": "Away +0.5", "vol": 8000, "pct": 25.0, "prop": "25%", "price": 2.14, "bid_vol": 800, "ask_vol": 800},
                }
            ],
        }
        prev_snap = extract_bfindex_snapshot(base_bfi)
        ch = compute_bfindex_changes(cur_bfi, prev_snap, prev_snap)
        self.assertIsNotNone(ch)
        self.assertTrue(ch["has_changes"])
        self.assertIn("主胜指数42→54(+12)", ch["prev_summary"])
        self.assertIn("主胜价位1.92→1.82(-0.10)", ch["prev_summary"])
        self.assertIn("大2.5球指数50→62(+12)", ch["prev_summary"])
        self.assertIn("亚盘(-0.5)主占比60%→75%(+15%)", ch["prev_summary"])
        self.assertEqual(ch["init_summary"], "")  # deduplicated when init == prev

        cur_with_ch = dict(cur_bfi, changes=ch)
        html = build_bfindex_html(cur_with_ch)
        self.assertIn("必发指数跨轮变化", html)
        self.assertIn("↑12", html)
        self.assertIn("+$16.0k", html)

        brief = build_bfindex_ai_brief(cur_with_ch)
        self.assertIn("必发指数较上轮变化", brief)
        self.assertIn("主胜指数42→54(+12)", brief["必发指数较上轮变化"])

    def test_bf_bookmakers_consensus_real_ou_line_and_trajectory(self):
        # Exact rows captured from BFindex #/bookmaker/425280 (Rio Ave vs Benfica)
        entry = {
            "match_num": "周一002",
            "bf_id": "425280",
            "home": "里奥阿维",
            "away": "本菲卡",
            "companies": [
                {"name": "馬*", "ah": {"home_water": 0.86, "line": 2.75, "away_water": 0.92}, "euro": [21.0, 9.0, 1.05], "ou": {"over_water": 0.71, "line": 3.75, "under_water": 1.01}},
                {"name": "澳*", "ah": {"home_water": 0.83, "line": 2.75, "away_water": 0.95}, "euro": [18.0, 9.4, 1.04], "ou": {"over_water": 0.90, "line": 4.0, "under_water": 0.82}},
                {"name": "皇*", "ah": {"home_water": 0.90, "line": 2.75, "away_water": 0.99}, "euro": [18.0, 9.9, 1.08], "ou": {"over_water": 0.98, "line": 4.0, "under_water": 0.88}},
                {"name": "36*", "ah": {"home_water": 0.90, "line": 2.75, "away_water": 0.95}, "euro": [23.0, 10.0, 1.09], "ou": {"over_water": 0.98, "line": 4.0, "under_water": 0.88}},
                {"name": "韋*", "ah": {"home_water": 0.86, "line": 2.75, "away_water": 0.95}, "euro": [20.0, 9.5, 1.06], "ou": {"over_water": 0.96, "line": 4.0, "under_water": 0.91}},
            ],
        }
        init_snap = {"ou_line": 3.75, "ou_over_odds": 1.88, "ou_under_odds": 1.98}
        bm = summarize_bf_bookmakers(entry, init_snap=init_snap)
        self.assertIsNotNone(bm)
        # Mainstream consensus O/U line should be 4.0 (4 of 5 books) with HK water converted to decimal
        self.assertEqual(bm["ou"]["line"], 4.0)
        self.assertAlmostEqual(bm["ou"]["over_odds"], 1.97, places=2)
        self.assertAlmostEqual(bm["ou"]["under_odds"], 1.88, places=2)
        # Away favorite (1.08 < 18.0) -> home is receiving +2.75
        self.assertEqual(bm["ah"]["home_line"], 2.75)
        self.assertIn("升盘", bm["ou_trajectory"]["signal"])

        # _extract_total_line_and_odds should prioritize real bookmaker O/U 4.0 over BFindex fixed 2.5
        jc = {
            "bf_bookmakers": bm,
            "bfindex": {"ou": {"line": "2.5球", "over": {"price": 1.31}, "under": {"price": 4.10}}},
        }
        line, odds = _extract_total_line_and_odds(jc)
        self.assertEqual(line, 4.0)
        self.assertAlmostEqual(odds[0], 1.97, places=2)

        html = build_bf_bookmakers_html(bm)
        self.assertIn("BF机构指数共识", html)
        self.assertIn("4球", html)
        self.assertIn("大小变盘", html)

        # Test + popover true-opening anchor_history (3-day opening odds -> live)
        entry_with_hist = dict(
            entry,
            anchor_history={
                "company": "皇*",
                "ah": {
                    "init": {"time": "2026-12-18 19:32", "v1": 0.75, "line": 2.75, "v3": 1.03},
                    "live": {"time": "2026-12-21 19:05", "v1": 0.88, "line": 2.75, "v3": 1.01},
                    "changes": 5,
                },
                "ou": {
                    "init": {"time": "2026-12-18 19:32", "v1": 0.86, "line": 3.75, "v3": 0.98},
                    "live": {"time": "2026-12-21 19:05", "v1": 0.98, "line": 4.0, "v3": 0.88},
                    "changes": 6,
                },
            },
        )
        bm2 = summarize_bf_bookmakers(entry_with_hist)
        self.assertIn("皇*真初(12-18 19:32", bm2["ou_trajectory"]["text"])
        self.assertIn("皇*亚盘真初(12-18 19:32", bm2["ah_trajectory_text"])
        html2 = build_bf_bookmakers_html(bm2)
        self.assertIn("皇*亚盘真初", html2)
        self.assertIn("6次变动", html2)

    def test_per_match_top10_summary_html_and_ai_brief(self):
        # Sample captured from BFindex #/standard-odds-grid/425190/cmp/top10 & over-under-grid/425190/cmp/top10
        entry = {
            "match_num": "周一003",
            "bf_id": "425190",
            "home": "切尔西",
            "away": "阿斯顿维拉",
            "companies": [
                {"name": "皇*", "ah": {"home_water": 0.90, "line": -0.5, "away_water": 0.96}, "euro": [2.05, 3.60, 3.40], "ou": {"over_water": 0.88, "line": 3.0, "under_water": 0.98}},
            ],
            "top10_std": {
                "home": [
                    {"amount": 452139, "price": 2.08, "side": "买", "time": "2026/12/21 16:18"},
                    {"amount": 139761, "price": 2.14, "side": "卖", "time": "2026/12/21 18:50"},
                    {"amount": 37063, "price": 2.16, "side": "中", "time": "2026/12/21 09:43"},
                ],
                "away": [
                    {"amount": 82000, "price": 3.55, "side": "卖", "time": "2026/12/21 19:10"},
                ],
            },
            "top10_ou": {
                "over": [
                    {"amount": 27405, "price": 1.56, "side": "买", "time": "2026/12/21 01:17"},
                    {"amount": 17588, "price": 1.61, "side": "卖", "time": "2026/12/21 20:49"},
                ],
            },
        }
        top10 = summarize_match_top10(entry, bf_total_vol=2000000, ou_total_vol=150000)
        self.assertIsNotNone(top10)
        self.assertEqual(top10["std_count"], 4)
        self.assertEqual(top10["ou_count"], 2)
        self.assertEqual(top10["std"]["home"]["buy"], 452139)
        self.assertEqual(top10["std"]["home"]["sell"], 139761)
        self.assertEqual(top10["std"]["home"]["turnover"], 37063)
        self.assertAlmostEqual(top10["std"]["home"]["max_pct"], 22.6, places=1)
        self.assertAlmostEqual(top10["ou"]["over"]["max_pct"], 18.3, places=1)
        self.assertIn("单场独立十大成交", top10["ou_fallback"]["summary_text"])

        bm = summarize_bf_bookmakers(entry, bf_total_vol=2000000, ou_total_vol=150000)
        self.assertIsNotNone(bm["top10"])
        html = build_bf_top10_html(bm["top10"])
        self.assertIn("单场赛前十大成交", html)
        self.assertIn("$452,139", html)
        self.assertIn("$27,405", html)
        self.assertIn("占23%", html)

        bfi = {
            "total_vol": 2000000,
            "sides": [
                {"key": "主", "name": "切尔西", "vol": 1200000, "pct": 60.0, "prop": "60%", "price": 2.08, "index": 55, "pnl": -15.0, "kelly": 0.08, "bid_vol": 5000, "bid_price": 2.10, "ask_vol": 4000, "ask_price": 2.08},
                {"key": "平", "name": "平局", "vol": 400000, "pct": 20.0, "prop": "20%", "price": 3.60, "index": 22, "pnl": 10.0, "kelly": 0.12, "bid_vol": 1000, "bid_price": 3.65, "ask_vol": 1000, "ask_price": 3.55},
                {"key": "客", "name": "阿斯顿维拉", "vol": 400000, "pct": 20.0, "prop": "20%", "price": 3.55, "index": 23, "pnl": 12.0, "kelly": 0.14, "bid_vol": 1000, "bid_price": 3.60, "ask_vol": 1000, "ask_price": 3.50},
            ],
            "bookmakers_summary": bm,
        }
        full_html = build_bfindex_html(bfi)
        self.assertIn("单场赛前十大成交", full_html)
        brief = build_bfindex_ai_brief(bfi)
        self.assertIn("必发单场十大成交(完整无截断)", brief)
        self.assertIn("标盘十大(4笔)", brief["必发单场十大成交(完整无截断)"])
        self.assertIn("大小十大(2笔)", brief["必发单场十大成交(完整无截断)"])

    def test_p0_shin_z_and_baker_mchale_kelly_shrinkage(self):
        dv = devig_1x2(1.85, 3.60, 4.10, method="shin")
        self.assertIn("shin_z", dv)
        self.assertGreater(dv["shin_z"], 0.0)
        self.assertAlmostEqual(dv["home"] + dv["draw"] + dv["away"], 1.0, places=4)

        # Baker-McHale Kelly matches base calc_kelly when prob_std == 0, shrinks strictly as prob_std rises
        base_k = calc_kelly(0.58, 2.00)
        k0, sh0 = calc_kelly_baker_mchale(0.58, 2.00, prob_std=0.0)
        k_low, sh_low = calc_kelly_baker_mchale(0.58, 2.00, prob_std=0.02)
        k_hi, sh_hi = calc_kelly_baker_mchale(0.58, 2.00, prob_std=0.08)
        self.assertAlmostEqual(k0, base_k, places=6)
        self.assertEqual(sh0, 1.0)
        self.assertGreater(k0, k_low)
        self.assertGreater(k_low, k_hi)
        self.assertGreater(sh_low, sh_hi)

    def test_p1_ah_trajectory_and_walsh_joshi_ece_calibration(self):
        # Home favorite deepens from -0.5 -> -0.75 into high water (1.04) => 升盘高水 + quarter-ball
        tr_trap = analyze_ah_trajectory(
            {"time": "2026-12-20 10:00", "v1": 0.90, "line": -0.5, "v3": 0.96},
            {"time": "2026-12-22 10:00", "v1": 1.04, "line": -0.75, "v3": 0.84},
            euro_cons=[1.75, 3.60, 4.50],
            changes=7,
            company="皇*",
        )
        self.assertIsNotNone(tr_trap)
        self.assertEqual(tr_trap["fav_side"], "home")
        self.assertEqual(tr_trap["fav_depth_delta"], 0.25)
        self.assertIn("升盘高水", tr_trap["signal"])
        self.assertTrue(tr_trap["is_quarter_ball"])
        self.assertIn("1/4球", tr_trap["text"])

        # Home favorite backs off from -1.0 -> -0.75 with low away water (0.86) => 退盘低水
        tr_drop = analyze_ah_trajectory(
            {"time": "2026-12-20 10:00", "v1": 0.95, "line": -1.0, "v3": 0.91},
            {"time": "2026-12-22 10:00", "v1": 1.00, "line": -0.75, "v3": 0.86},
            euro_cons=[1.62, 3.80, 4.90],
            changes=5,
            company="皇*",
        )
        self.assertEqual(tr_drop["fav_depth_delta"], -0.25)
        self.assertIn("退盘低水", tr_drop["signal"])

        # Away favorite deepens from +2.5 -> +2.75 => 升盘稳水
        tr_away_up = analyze_ah_trajectory(
            {"time": "2026-12-20 10:00", "v1": 0.90, "line": 2.5, "v3": 0.98},
            {"time": "2026-12-22 10:00", "v1": 0.97, "line": 2.75, "v3": 0.92},
            euro_cons=[18.0, 9.0, 1.08],
            changes=4,
            company="皇*",
        )
        self.assertEqual(tr_away_up["fav_side"], "away")
        self.assertEqual(tr_away_up["fav_depth_delta"], 0.25)
        self.assertIn("升盘稳水", tr_away_up["signal"])

        # Walsh & Joshi (2024) ECE overconfidence detection & HTML pill
        overconf_pairs = [(0.75, 1)] * 8 + [(0.75, 0)] * 12  # predicts 75%, realizes 40%
        ece_over = compute_ece(overconf_pairs)
        self.assertEqual(ece_over["status"], "overconfident")
        self.assertAlmostEqual(ece_over["ece"], 0.35, places=3)

        records = [
            {
                "status": "settled", "result": "主胜" if i < 6 else "客胜",
                "euro_h": 1.60, "euro_d": 3.80, "euro_a": 5.50,
                "model_h": 0.75, "model_d": 0.15, "model_a": 0.10,
            }
            for i in range(15)
        ]
        ev = evaluate_settled_records(records)
        self.assertIsNotNone(ev["ece_1x2"]["ece"])
        html = build_evaluation_html(ev)
        self.assertIn("校准ECE", html)

    def test_p2_dynamic_form_decay_and_pm_liquidity_weight(self):
        from datetime import datetime
        # Build synthetic 24-match history where team_a surges in the most recent 20 days
        matches = []
        for idx in range(18):
            matches.append({"home_key": "team_a", "away_key": "team_b", "home_goals": 1, "away_goals": 1, "match_date": f"2026-09-{(idx%20)+1:02d}"})
            matches.append({"home_key": "team_c", "away_key": "team_d", "home_goals": 1, "away_goals": 1, "match_date": f"2026-09-{(idx%20)+1:02d}"})
        for idx in range(6):
            matches.append({"home_key": "team_a", "away_key": "team_c", "home_goals": 4, "away_goals": 0, "match_date": f"2026-12-{10+idx:02d}"})
            matches.append({"home_key": "team_b", "away_key": "team_d", "home_goals": 1, "away_goals": 1, "match_date": f"2026-12-{10+idx:02d}"})
        ref = datetime(2026, 12, 22)
        m_static = fit_dixon_coles_from_history(matches, ref_date=ref, dynamic_form_xi=0.0)
        m_dyn = fit_dixon_coles_from_history(matches, ref_date=ref, dynamic_form_xi=0.028)
        self.assertGreater(m_dyn.attack["team_a"], m_static.attack["team_a"])

        # Polymarket continuous log-liquidity weight
        self.assertEqual(pm_liquidity_weight(500.0, min_vol=2000.0), 0.0)
        w_mid = pm_liquidity_weight(5000.0, min_vol=2000.0, full_vol=50000.0)
        w_full = pm_liquidity_weight(60000.0, min_vol=2000.0, full_vol=50000.0)
        self.assertTrue(0.0 < w_mid < 1.0)
        self.assertEqual(w_full, 1.0)

        # End-to-end analyze_match wires Shin z, AH lean, Baker-McHale shrinkage and PM liq weight
        res = analyze_match(
            MatchInput(
                league="英超", home="阿森纳", away="伯恩茅斯",
                euro_odds=(1.65, 3.90, 5.20),
                jc_odds=(1.75, 3.60, 4.30),
                pm_probs={"home": 0.50, "draw": 0.24, "away": 0.26},
                pm_asks={"home": 0.51, "draw": 0.25, "away": 0.27},
                pm_vol=3000.0,
                bookmaker_prob_std={"home": 0.03, "draw": 0.015, "away": 0.02},
                bookmaker_shin_z=0.045,
                ah_lean={"fav_side": "home", "signal": "升盘高水(防诱上/分歧)", "text": "皇*亚盘真初(0.5 -> 0.75)"},
            ),
            enable_network=False,
        )
        self.assertAlmostEqual(res["context"]["shin_z"], 0.045, places=4)
        self.assertIsNotNone(res["context"]["pm_liq_weight"])
        self.assertTrue(any("Shin防内幕" in r for r in res["upset_alert"]["reasons"]))
        self.assertTrue(any("亚盘真初警示" in r for r in res["upset_alert"]["reasons"]))
        brief = format_brief_for_ai(res)
        self.assertIn("Shin防内幕z=0.045", brief)
        q_html = build_quant_html(res)
        self.assertIn("机构Shin防内幕z=0.045", q_html)

    def test_extreme_longshot_tail_noise_filtered_from_value_bet(self):
        # Rio Ave vs Benfica case: 4.6% home prob vs 3.4% PM ask (~29.4x odds) inflated +36% bogus EV
        res = analyze_match(
            MatchInput(
                league="葡超", home="里奥阿维", away="本菲卡",
                euro_odds=(21.0, 10.0, 1.09),
                pm_probs={"home": 0.034, "draw": 0.08, "away": 0.886},
                pm_asks={"home": 0.034, "draw": 0.085, "away": 0.895},
                pm_vol=15000.0,
            ),
            enable_network=False,
        )
        self.assertIsNone(res["best_value_bet"])


if __name__ == "__main__":
    unittest.main()
