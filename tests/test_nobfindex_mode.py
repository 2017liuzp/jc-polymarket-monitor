import os
import unittest
from unittest.mock import Mock, patch

import jc_polymarket_monitor as m
from modeling.monitor_adapter import _extract_total_line_and_odds
from test_v55 import NOW


def item(jc):
    return {
        "jc": jc, "pm": None, "init": {}, "prev": {},
        "cross_data": {}, "signal_tags": [], "anomalies": [], "bf_top": [], "quant": None,
    }


def base_jc():
    return {
        "key": "k1", "match_num": "周一001", "league": "澳超", "home": "甲", "away": "乙",
        "phase": "临场", "hours_left": 2, "had": [1.8, 3.4, 4.2], "hhad": [3.2, 3.4, 1.9],
        "goal_line": "-1", "euro": [1.9, 3.5, 4.0], "euro_pin": [1.91, 3.55, 4.1],
        "kelly_var": [0.04, 0.04, 0.05], "bf_back": None, "bf_lay": None, "asian": "",
        "bf500": {
            "total_vol": 80000,
            "sides": [
                {"key": "主", "prop": "60%", "vol": 48000, "pnl": -100, "hot": 72},
                {"key": "平", "prop": "20%", "vol": 16000, "pnl": 20, "hot": 40},
                {"key": "客", "prop": "20%", "vol": 16000, "pnl": 80, "hot": 30},
            ],
            "big_trades": [{"side": "主", "amount": 9000}],
            "big_summary": "主买",
        },
        "bf_arb": {
            "total_vol": 12000,
            "sides": [
                {"pct": 55.0, "vol": 6600, "odd": 1.9},
                {"pct": 25.0, "vol": 3000, "odd": 3.4},
                {"pct": 20.0, "vol": 2400, "odd": 4.1},
            ],
        },
        "pin_ou": {"line": 2.5, "over": 1.88, "under": 1.98},
    }


class DualBetfair(unittest.TestCase):
    def test_both_sources_without_bfindex(self):
        brief = m._build_match_brief(item(base_jc()))
        self.assertIsNone(brief["bfindex_vip"])
        self.assertEqual(brief["betfair_500_volume"]["总成交港币"], 80000)
        self.assertEqual(brief["betfair_moneyway"]["总成交英镑"], 12000)
        self.assertEqual(brief["pinnacle_totals"]["line"], 2.5)

    def test_bfindex_still_suppresses_fallbacks(self):
        with patch.object(m, "build_bfindex_ai_brief", return_value={"vip": 1}):
            brief = m._build_match_brief(item(dict(base_jc(), bfindex={"sides": []})))
        self.assertEqual(brief["bfindex_vip"], {"vip": 1})
        self.assertIsNone(brief["betfair_moneyway"])
        self.assertIsNone(brief["betfair_500_volume"])


class PinnacleLines(unittest.TestCase):
    def test_model_uses_pinnacle_total_before_polymarket(self):
        line, odds = _extract_total_line_and_odds(
            {"pin_ou": {"line": 2.5, "over": 1.9, "under": 1.96}},
            {"totals": {"2.5球": {"over_prob": 52, "under_prob": 48, "vol": 9000}}},
        )
        self.assertEqual(line, 2.5)
        self.assertEqual(odds, (1.9, 1.96))

    @patch.dict(os.environ, {}, clear=True)
    @patch.object(m, "ODDS_API_KEY", "demo")
    @patch("time.time", return_value=NOW)
    @patch("requests.get")
    def test_near_kickoff_pulls_spreads_and_totals(self, get, clock):
        home, away = "Home FC", "Away FC"
        def price(name, value, point=None):
            row = {"name": name, "price": value}
            if point is not None:
                row["point"] = point
            return row
        pin = {"key": "pinnacle", "title": "Pinnacle", "markets": [
            {"key": "h2h", "outcomes": [price(home, 2.1), price("Draw", 3.3), price(away, 3.5)]},
            {"key": "spreads", "outcomes": [price(home, 1.95, -0.5), price(away, 1.91, 0.5)]},
            {"key": "totals", "outcomes": [price("Over", 1.88, 2.5), price("Under", 1.98, 2.5)]},
        ]}
        event = {"home_team": home, "away_team": away, "bookmakers": [pin]}
        resp = Mock(status_code=200, headers={})
        resp.json.return_value = [event]
        get.return_value = resp
        game = {"league": "美职足", "kickoff_ts": NOW + 4000, "home": "主队", "away": "客队"}
        events, cache, note = m.fetch_odds_api_smart([game], {"remaining": "498"}, line_markets=True)
        self.assertEqual(get.call_args.kwargs["params"]["markets"], "h2h,spreads,totals")
        self.assertEqual(events[0]["pin_ou"], {"line": 2.5, "over": 1.88, "under": 1.98})
        self.assertIn("平博", events[0]["asian"])
        self.assertIn("临场补拉亚盘与大小球1个联赛", note)
        self.assertTrue(cache["leagues"][m.LEAGUE_TO_ODDS_API["美职足"]]["line_markets"])
        self.assertEqual(cache["daily"]["used"], 3)
        m.fetch_odds_api_smart([game], cache, line_markets=True)
        self.assertEqual(get.call_count, 1)

    @patch.dict(os.environ, {}, clear=True)
    @patch.object(m, "ODDS_API_KEY", "demo")
    @patch("time.time", return_value=NOW)
    @patch("requests.get")
    def test_day_slate_pulls_every_stale_league(self, get, clock):
        get.return_value = Mock(status_code=200, headers={}, json=lambda: [])
        games = [
            {"league": "澳超", "kickoff_ts": NOW + 5 * 3600},
            {"league": "英超", "kickoff_ts": NOW + 10 * 3600},
            {"league": "西甲", "kickoff_ts": NOW + 12 * 3600},
            {"league": "意甲", "kickoff_ts": NOW + 14 * 3600},
        ]
        fresh = {"ts": NOW - 600, "events": [{"euro": [2, 3, 4], "euro_updated": "t", "euro_pin": [2, 3, 4], "pin_updated": "t"}], "separate_books": True}
        cache = {"remaining": "251", "leagues": {m.LEAGUE_TO_ODDS_API["西甲"]: fresh}}
        _, _, note = m.fetch_odds_api_smart(games, cache)
        pulled = [c.args[0].split("/")[-2] for c in get.call_args_list]
        self.assertEqual(pulled, [
            m.LEAGUE_TO_ODDS_API["澳超"],
            m.LEAGUE_TO_ODDS_API["英超"],
            m.LEAGUE_TO_ODDS_API["意甲"],
        ])
        self.assertTrue(all(c.kwargs["params"]["markets"] == "h2h" for c in get.call_args_list))
        self.assertIn("24小时内早盘平博2个联赛", note)

    @patch.dict(os.environ, {}, clear=True)
    @patch.object(m, "ODDS_API_KEY", "demo")
    @patch("time.time", return_value=NOW)
    @patch("requests.get")
    def test_low_balance_does_not_prefetch_the_slate(self, get, clock):
        get.return_value = Mock(status_code=200, headers={}, json=lambda: [])
        games = [
            {"league": "澳超", "kickoff_ts": NOW + 5 * 3600},
            {"league": "英超", "kickoff_ts": NOW + 10 * 3600},
        ]
        m.fetch_odds_api_smart(games, {"remaining": "10"})
        self.assertEqual(get.call_count, 1)
        self.assertIn("soccer_australia_aleague", get.call_args.args[0])


if __name__ == "__main__":
    unittest.main()
