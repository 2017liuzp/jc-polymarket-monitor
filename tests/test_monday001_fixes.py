import json
import unittest
from unittest.mock import patch
from test_review_backup import reply
from ai_channels import Channels
import bfindex_csv_parser as bfp
import daily_review as dr
import jc_polymarket_monitor as m


class Monday001FixesTests(unittest.TestCase):
    def test_settlement_espn_and_500_fc_variants(self):
        espn_finished = [
            {
                "event_id": "401892113",
                "date": "2026-12-28T08:00Z",
                "home": "Sydney FC",
                "home_short": "Sydney FC",
                "away": "Macarthur FC",
                "away_short": "Macarthur",
                "score": "1:1",
            }
        ]
        row_001 = {
            "biz_date": "2026-12-28",
            "home": "悉尼FC",
            "away": "麦克阿瑟FC",
            "espn_event_id": "401892113",
        }
        self.assertEqual(dr.lookup_espn_score(row_001, espn_finished), "1:1")

        # Single-known-side fallback when espn_event_id uniquely binds the match
        row_unmapped_opp = {
            "biz_date": "2026-12-28",
            "home": "未知杯赛新军",
            "away": "悉尼FC",
            "espn_event_id": "401892113",
        }
        espn_cup = [{**espn_finished[0], "score": "2:0"}]
        self.assertEqual(dr.lookup_espn_score(row_unmapped_opp, espn_cup), "0:2")

        # 500.com raw FC preservation & disambiguation
        html_500 = (
            '<tr gy="澳超,悉尼FC,麦克阿瑟"><td>澳超</td><td>12-28 16:00</td><td>完</td>'
            '<td class="clt1">1</td><td>-</td><td class="clt3">1</td></tr>'
            '<tr gy="法甲,巴黎FC,里昂"><td>法甲</td><td>12-28 22:00</td><td>完</td>'
            '<td class="clt1">0</td><td>-</td><td class="clt3">2</td></tr>'
            '<tr gy="日职,横滨FC,鹿岛鹿角"><td>日职</td><td>12-28 18:00</td><td>完</td>'
            '<td class="clt1">1</td><td>-</td><td class="clt3">0</td></tr>'
        )
        with patch("daily_review.requests.get") as mock_get:
            mock_get.return_value.status_code = 200
            mock_get.return_value.text = html_500
            cn_matches = dr.fetch_scores_500_wanchang([{"biz_date": "2026-12-28"}])

        self.assertEqual(
            dr.lookup_cn_score({"biz_date": "2026-12-28", "home": "悉尼FC", "away": "麦克阿瑟FC"}, cn_matches),
            "1:1",
        )
        self.assertEqual(
            dr.lookup_cn_score({"biz_date": "2026-12-28", "home": "西悉尼", "away": "麦克阿瑟FC"}, cn_matches),
            "",
        )
        self.assertEqual(
            dr.lookup_cn_score({"biz_date": "2026-12-28", "home": "巴黎", "away": "里昂"}, cn_matches),
            "",
        )
        self.assertEqual(
            dr.lookup_cn_score({"biz_date": "2026-12-28", "home": "横滨水手", "away": "鹿岛鹿角"}, cn_matches),
            "",
        )

    @patch("requests.post")
    def test_gemini_pro_truncation_retries_in_place_before_flash(self, post):
        post.side_effect = [
            reply('{"a":{"text":"截断半截', "length"),
            reply('{"a":{"text":"【评级与倾向】★★防冷"}}', "stop"),
        ]
        with patch.dict("os.environ", {"GEMINI_API_KEY": "g", "AI_MAX_OUTPUT_TOKENS": "4000"}, clear=True):
            c = Channels()
            val, label, err = c.ask("analyze", ["GEMINI"], c.deadline, parser=json.loads)
        self.assertEqual(err, "")
        self.assertEqual(label, "GEMINI/gemini-3.1-pro-preview")
        self.assertEqual(val, {"a": {"text": "【评级与倾向】★★防冷"}})
        self.assertEqual([call.kwargs["json"]["model"] for call in post.call_args_list],
                         ["gemini-3.1-pro-preview", "gemini-3.1-pro-preview"])
        self.assertEqual(post.call_args_list[0].kwargs["json"]["max_completion_tokens"], 12000)
        self.assertEqual(post.call_args_list[0].kwargs["json"]["reasoning_effort"], "medium")
        self.assertEqual(post.call_args_list[1].kwargs["json"]["reasoning_effort"], "low")
        self.assertIn("降思维重试恢复", c.status())

    @patch("requests.post")
    def test_gemini_pro_double_truncation_falls_back_to_flash(self, post):
        post.side_effect = [
            reply('{"a":', "length"),
            reply('{"a":', "length"),
            reply('{"a":{"text":"flash兜底"}}', "stop"),
        ]
        with patch.dict("os.environ", {"GEMINI_API_KEY": "g"}, clear=True):
            c = Channels()
            val, label, err = c.ask("analyze", ["GEMINI"], c.deadline, parser=json.loads)
        self.assertEqual(err, "")
        self.assertEqual(label, "GEMINI/gemini-3-flash-preview")
        self.assertEqual([call.kwargs["json"]["model"] for call in post.call_args_list],
                         ["gemini-3.1-pro-preview", "gemini-3.1-pro-preview", "gemini-3-flash-preview"])

    def test_ah_big_trades_not_crowded_out_by_small_noise_trades(self):
        trades = [
            {"market": "标盘", "option": "主胜", "side": "平", "amount": 15278, "price": 1.92, "pct": 5.6, "pct_str": "6%", "record_ts": 1798443840, "hours_before_kickoff": 0.27},
            {"market": "亚盘", "option": "Sydney FC 0", "side": "平", "amount": 6825, "price": 1.44, "pct": 4.4, "pct_str": "4%", "record_ts": 1798443840, "hours_before_kickoff": 0.27},
            {"market": "亚盘", "option": "Macarthur FC -0.25", "side": "平", "amount": 200, "price": 3.82, "pct": 16.5, "pct_str": "16%", "record_ts": 1798443840, "hours_before_kickoff": 0.27},
            {"market": "大小", "option": "大", "side": "卖", "amount": 291, "price": 1.72, "pct": 1.0, "pct_str": "1%", "record_ts": 1798443840, "hours_before_kickoff": 0.27},
            {"market": "标盘", "option": "主胜", "side": "买", "amount": 8351, "price": 1.92, "pct": 3.1, "pct_str": "3%", "record_ts": 1798443780, "hours_before_kickoff": 0.28},
            {"market": "标盘", "option": "主胜", "side": "卖", "amount": 2603, "price": 1.93, "pct": 1.0, "pct_str": "1%", "record_ts": 1798443720, "hours_before_kickoff": 0.30},
            {"market": "亚盘", "option": "Sydney FC 0", "side": "平", "amount": 218, "price": 1.44, "pct": 0.2, "pct_str": "0%", "record_ts": 1798443660, "hours_before_kickoff": 0.32},
            {"market": "大小", "option": "小", "side": "卖", "amount": 147, "price": 2.44, "pct": 2.1, "pct_str": "2%", "record_ts": 1798443660, "hours_before_kickoff": 0.32},
            {"market": "亚盘", "option": "Sydney FC -0.5", "side": "卖", "amount": 11175, "price": 1.92, "pct": 22.8, "pct_str": "23%", "record_ts": 1798443600, "hours_before_kickoff": 0.33},
            {"market": "亚盘", "option": "Macarthur FC 0.25", "side": "买", "amount": 6363, "price": 2.47, "pct": 93.2, "pct_str": "93%", "record_ts": 1798443600, "hours_before_kickoff": 0.33},
            {"market": "亚盘", "option": "Sydney FC -0.5", "side": "买", "amount": 630, "price": 1.91, "pct": 1.7, "pct_str": "2%", "record_ts": 1798443540, "hours_before_kickoff": 0.35},
        ]
        bfi = {
            "total_vol": 376979,
            "sides": [
                {"key": "主", "prop": "72%", "vol": 271793, "price": 1.92, "bid_vol": 1822, "ask_vol": 53},
                {"key": "平", "prop": "9%", "vol": 35674, "price": 3.95, "bid_vol": 1040, "ask_vol": 1464},
                {"key": "客", "prop": "18%", "vol": 69512, "price": 4.40, "bid_vol": 1025, "ask_vol": 4660},
            ],
            "big_trades": trades,
        }
        brief = bfp.build_bfindex_ai_brief(bfi)
        joined = "\n".join(brief["必发大额交易"])
        self.assertIn("Sydney FC -0.5 卖 $11,175", joined)
        self.assertIn("Macarthur FC 0.25 买 $6,363", joined)

        ah_sum = bfp.summarize_ah_big_trades(trades, "sydney fc", "macarthur")
        self.assertIsNotNone(ah_sum)
        self.assertEqual(ah_sum["away_support"], 11175 + 6363)
        self.assertEqual(ah_sum["home_support"], 630)
        self.assertIn("客向支持(客买+主卖)$17,538", ah_sum["summary_text"])
        self.assertIn("Sydney FC -0.5 卖 $11,175", ah_sum["summary_text"])
        self.assertIn("Macarthur FC 0.25 买 $6,363", ah_sum["summary_text"])

    def test_late_single_round_jc_reversal_detected_and_exposed(self):
        jc = {
            "key": "周一001",
            "match_num": "周一001",
            "league": "澳超",
            "home": "悉尼FC",
            "away": "麦克阿瑟FC",
            "had": [1.71, 3.40, 3.85],
            "hhad": [3.13, 3.65, 1.83],
            "goal_line": "-1",
            "euro": [1.82, 3.70, 3.80],
            "euro_pin": [1.89, 3.83, 4.13],
            "kelly_var": [0.05, 0.04, 0.05],
            "bf_back": [1.91, 3.95, 4.40],
            "bf_lay": [1.92, 4.00, 4.50],
            "asian": "初(0.5 | 0.90/0.90) -> 即(0.5 | 0.80/1.00)",
            "bf_big_trades_ah": {"summary_text": "客向支持(客买+主卖)$17,538 vs 主向支持(主买+客卖)$630（限量样本）"},
        }
        init_d = {"had": [1.70, 3.52, 3.75], "hhad": [3.15, 3.45, 1.88], "goal_line": "-1"}
        prev_d = {"had": [1.59, 3.72, 4.15], "hhad": [2.94, 3.40, 1.98], "goal_line": "-1"}
        reasons = m.detect_anomalies(jc, init_d, prev_d, None, False)
        self.assertIn("竞彩主胜较上轮急升+0.12", reasons)
        self.assertIn("竞彩平局较上轮急降0.32", reasons)
        self.assertIn("竞彩让负较上轮急降0.15", reasons)
        self.assertEqual(m.alert_level(jc, init_d, prev_d, reasons), "值得关注")

        item = {
            "jc": jc,
            "pm": None,
            "init": init_d,
            "prev": prev_d,
            "cross_data": {},
            "signal_tags": [],
            "anomalies": reasons,
            "bf_top": [],
            "quant": None,
        }
        brief = m._build_match_brief(item)
        self.assertEqual(brief["prev_had"], [1.59, 3.72, 4.15])
        self.assertEqual(brief["prev_hhad"], "(-1)[2.94, 3.4, 1.98]")
        self.assertIn("客向支持(客买+主卖)$17,538", brief["bf_big_trades_ah"])
        self.assertIn("竞彩主胜较上轮急升+0.12", brief["anomalies"])


if __name__ == "__main__":
    unittest.main()
