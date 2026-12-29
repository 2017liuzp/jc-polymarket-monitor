import unittest
from unittest.mock import patch

import kalshi_client as kc


class TestKalshiClient(unittest.TestCase):
    def test_summarize_trades_denoising(self):
        now_ts = 1767000000.0
        trades = [
            # Inside 30m window: +100 yes @ 0.40 ($40), +20 yes @ 0.40 ($8), -50 no @ 0.60 ($30)
            {
                "created_time": "2025-12-29T09:15:00Z",
                "count_fp": "100.00",
                "yes_price_dollars": "0.4000",
                "no_price_dollars": "0.6000",
                "taker_side": "yes",
                "is_block_trade": False,
            },
            {
                "created_time": "2025-12-29T09:16:00Z",
                "count_fp": "20.00",
                "yes_price_dollars": "0.4000",
                "no_price_dollars": "0.6000",
                "taker_side": "yes",
                "is_block_trade": False,
            },
            {
                "created_time": "2025-12-29T09:18:00Z",
                "count_fp": "50.00",
                "yes_price_dollars": "0.4000",
                "no_price_dollars": "0.6000",
                "taker_side": "no",
                "is_block_trade": True,
            },
            # Outside 30m window
            {
                "created_time": "2025-12-29T08:00:00Z",
                "count_fp": "500.00",
                "yes_price_dollars": "0.3500",
                "taker_side": "yes",
            },
        ]
        # Use exact timestamp matching 2025-12-29T09:20:00Z
        ref = kc._parse_iso_ts("2025-12-29T09:20:00Z")
        summary = kc.summarize_kalshi_trades(trades, window_minutes=30, now_ts=ref)
        self.assertEqual(summary["trade_count"], 3)
        self.assertEqual(summary["total_contracts"], 170.0)
        self.assertEqual(summary["net_active_contracts"], 70.0)
        # Largest USD trade is +100 @ 0.40 ($40); removing it flips net to 20 - 50 = -30
        self.assertEqual(summary["max_trade_usd"], 40.0)
        self.assertEqual(summary["net_active_ex_max"], -30.0)
        self.assertFalse(summary["direction_preserved"])
        self.assertEqual(summary["block_trades"], 1)
        self.assertAlmostEqual(summary["vwap_yes"], 0.4, places=4)

    def test_fetch_match_kalshi_data_mocked(self):
        fake_game_events = [
            {
                "event_ticker": "KXEFLCHAMPIONSHIPGAME-26DEC29BCCAR",
                "title": "Birmingham vs Cardiff",
                "sub_title": "BC vs CAR (Dec 29)",
                "markets": [
                    {
                        "ticker": "KXEFLCHAMPIONSHIPGAME-26DEC29BCCAR-BC",
                        "yes_sub_title": "Birmingham",
                        "yes_bid_dollars": "0.5100",
                        "yes_ask_dollars": "0.5200",
                        "last_price_dollars": "0.5100",
                        "volume_fp": "604.28",
                        "open_interest_fp": "604.28",
                    },
                    {
                        "ticker": "KXEFLCHAMPIONSHIPGAME-26DEC29BCCAR-TIE",
                        "yes_sub_title": "Tie",
                        "yes_bid_dollars": "0.2200",
                        "yes_ask_dollars": "0.2300",
                        "last_price_dollars": "0.2200",
                        "volume_fp": "41.87",
                        "open_interest_fp": "41.87",
                    },
                    {
                        "ticker": "KXEFLCHAMPIONSHIPGAME-26DEC29BCCAR-CAR",
                        "yes_sub_title": "Cardiff",
                        "yes_bid_dollars": "0.2600",
                        "yes_ask_dollars": "0.2700",
                        "last_price_dollars": "0.2600",
                        "volume_fp": "6.52",
                        "open_interest_fp": "6.52",
                    },
                ],
            }
        ]
        fake_total_events = [
            {
                "event_ticker": "KXEFLCHAMPIONSHIPTOTAL-26DEC29BCCAR",
                "title": "Birmingham vs Cardiff Total",
                "markets": [
                    {
                        "ticker": "KXEFLCHAMPIONSHIPTOTAL-26DEC29BCCAR-25",
                        "yes_sub_title": "Over 2.5 goals",
                        "yes_bid_dollars": "0.5400",
                        "yes_ask_dollars": "0.5600",
                        "volume_fp": "120.00",
                        "open_interest_fp": "100.00",
                    }
                ],
            }
        ]

        def fake_fetch(series_ticker, status="open", limit=100):
            if series_ticker == "KXEFLCHAMPIONSHIPGAME":
                return fake_game_events
            if series_ticker == "KXEFLCHAMPIONSHIPTOTAL":
                return fake_total_events
            return []

        with patch.object(kc, "fetch_series_events", side_effect=fake_fetch):
            res = kc.fetch_match_kalshi_data("英冠", "Birmingham", "Cardiff", include_trades=False)

        self.assertIsNotNone(res)
        self.assertEqual(res["event_ticker"], "KXEFLCHAMPIONSHIPGAME-26DEC29BCCAR")
        self.assertAlmostEqual(res["by_side"]["home"]["prob"], 51.5)
        self.assertAlmostEqual(res["by_side"]["draw"]["prob"], 22.5)
        self.assertAlmostEqual(res["by_side"]["away"]["prob"], 26.5)
        self.assertAlmostEqual(res["totals"]["2.5"]["prob"], 55.0)


if __name__ == "__main__":
    unittest.main()
