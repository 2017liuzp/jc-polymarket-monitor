import os
import unittest
from unittest.mock import patch

import backup_odds as b
import jc_polymarket_monitor as m
from test_v55 import NOW, game, response


class EmailLayoutTests(unittest.TestCase):
    def _sample_items(self):
        return [
            {
                "jc": {
                    "match_num": "周六005",
                    "euro_pin": [2.1, 3.3, 3.4],
                    "euro": [2.15, 3.25, 3.35],
                    "bf_big_trades": [{"amount": 5000}],
                },
                "pm": {
                    "by_side": {
                        "home": {"prob": 45, "vol": 3500},
                        "draw": {"prob": 28, "vol": 2500},
                        "away": {"prob": 27, "vol": 2100},
                    }
                },
            },
            {
                "jc": {
                    "match_num": "周六006",
                    "raw_consensus": [1.8, 3.6, 4.2],
                },
                "pm": None,
            },
        ]

    def test_compact_summary_with_alerts(self):
        items = self._sample_items()
        odds_note = (
            "更新1个联赛 · The Odds API 额度状态 429 · 今日已计32/36点 · "
            "API-Football补齐平博0场，综合补充0场（2次请求），补采异常（fixtures HTTP 200） · "
            "平博未达有效门槛1场（周六006）"
        )
        ai_mode = (
            "V6.7 DEEPSEEK/deepseek-v4-pro、QWEN/qwen4-max · QWEN + 红队风控复核通过"
            "（跨通道复核方向一致4/4场） · AI研判15/15场，其余按规则 · "
            "伤停引用缓存8场（未独立核实） · 本轮成功响应9次 · 已知92,054 Tokens · "
            "已知标价估算¥0.8067（未扣赠额及折扣，按高峰价）"
        )
        html = m.build_source_summary_html(
            items, odds_note, ai_mode, "BFindex导出 10 场", 2, 2, 2, 2, 1, 1, 1
        )
        self.assertIn("数据健康与引擎", html)
        self.assertIn("⚠ 异常提醒：", html)
        self.assertIn("Odds API 额度状态 429（32/36点）", html)
        self.assertIn("API-Football 补采受限", html)
        self.assertIn("竞彩 2/2（让球 2） · 捷报 2/2 · 必发 2/2（BFindex 1 · 大单 1） · PM 1/2（三项有效 1）", html)
        self.assertIn("复核一致 4/4场", html)
        self.assertIn("研判 15/15场", html)
        self.assertIn("92,054 Tokens（约 ¥0.81）", html)
        self.assertIn("附录 · 数据来源与引擎诊断", html)
        # Ensure verbose diagnostic text stays out of the compact header
        self.assertNotIn("未扣赠额及折扣", html)
        self.assertNotIn("伤停引用缓存8场", html)
        self.assertNotIn("平博未达有效门槛", html)

    def test_compact_summary_clean_without_alerts(self):
        items = self._sample_items()
        html = m.build_source_summary_html(
            items,
            "更新1个联赛 · 今日已计10/36点",
            "V6.7 DEEPSEEK/deepseek-v4-pro · 红队风控复核通过 · AI研判2/2场 · 已知5,000 Tokens · 已知标价估算¥0.0050",
            "BFindex导出 2 场",
            2, 2, 2, 2, 2, 1, 1,
        )
        self.assertNotIn("⚠ 异常提醒", html)
        self.assertIn("约 ¥0.0050", html)

    def test_compact_summary_empty_items(self):
        html = m.build_source_summary_html([], "", "", "", 0, 0, 0, 0, 0, 0, 0)
        self.assertIn("当前无未开赛场次", html)
        self.assertIn("未运行", html)

    def test_source_appendix_preserves_full_diagnostics(self):
        html = m.build_source_appendix_html(
            "ODDS_FULL", " · PIN_DETAIL", "NS_FULL", 14, "JC_FULL", 15, 15, 15,
            "BF_FULL", 13, 13, " · PM_DETAIL", "AI_FULL",
        )
        for token in (
            "附录 · 数据来源与引擎诊断",
            "欧亚状态：", "ODDS_FULL · PIN_DETAIL",
            "捷报：", "NS_FULL（命中 14 场）",
            "选号盈亏：", "JC_FULL（命中 15 场）",
            "必发：", "BF_FULL",
            "Polymarket：", "PM_DETAIL",
            "引擎：", "AI_FULL",
        ):
            self.assertIn(token, html)

    @patch.dict(os.environ, {"API_FOOTBALL_KEY": "fake", "BF45_TRIGGER": "workflow_dispatch"}, clear=True)
    @patch("time.time", return_value=NOW)
    @patch("requests.get")
    def test_backup_odds_dedupes_repeated_restriction_text(self, get, _clock):
        denied = response([])
        denied.json.return_value = {"errors": {"access": "account suspended"}}
        get.side_effect = [denied, denied]
        note = b.supplement([game(1, 8000)], lambda j: {}, lambda j: (j["home"], j["away"]), str.lower, {})
        self.assertEqual(note.count("服务端已限制访问，请在官方后台核对账户"), 1)
        self.assertEqual(get.call_count, 2)


if __name__ == "__main__":
    unittest.main()
