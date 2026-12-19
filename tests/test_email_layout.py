import os
import unittest
from unittest.mock import patch

import anchor_tracks as at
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
            "更新1个联赛 · The Odds API 额度状态 427 · 今日已计34/36点 · "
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
        # Healthy remaining credits (427) must NOT trigger an alert
        self.assertNotIn("427", html)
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

    def test_odds_api_real_problem_alerts(self):
        items = self._sample_items()
        html_exhausted = m.build_source_summary_html(
            items, "使用缓存 · The Odds API 额度状态 0（额度已用尽）", "V6.7", "", 2, 2, 2, 2, 0, 1, 1
        )
        self.assertIn("Odds API 额度用尽", html_exhausted)
        html_err = m.build_source_summary_html(
            items, "使用缓存 · The Odds API 额度状态 未知（请求受限） · 今日已计34/36点", "V6.7", "", 2, 2, 2, 2, 0, 1, 1
        )
        self.assertIn("Odds API 请求受限（34/36点）", html_err)
        html_cap = m.build_source_summary_html(
            items, "使用缓存 · The Odds API 额度状态 423 · 今日已计36/36点", "V6.7", "", 2, 2, 2, 2, 0, 1, 1
        )
        self.assertIn("Odds API 今日预算已满（36/36点）", html_cap)

    def test_anchor_stance_consensus_divergence_and_styling(self):
        s1 = at._stance(
            {"平博": [45.0, 28.0, 27.0], "综合欧赔": [44.0, 28.5, 27.5], "必发": [46.0, 27.5, 26.5]},
            {15: {}, 30: {}, 60: {}},
            {"平博": [0.0, 0.0, 0.0], "必发": [0.1, -0.1, 0.0]},
        )
        self.assertIn("价格锚观点倾向：一致偏主胜（3/3路", s1)
        self.assertIn("短线持平", s1)

        s2 = at._stance(
            {"平博": [46.0, 27.0, 27.0], "必发": [47.0, 26.5, 26.5]},
            {15: {"平博（A）": [1.2, -0.6, -0.6], "必发（BFindex）": [1.5, -0.8, -0.7]}, 30: {}, 60: {}},
            {},
        )
        self.assertIn("15分钟主胜同向走强，与倾向共振", s2)

        s3 = at._stance(
            {"平博": [42.0, 28.0, 30.0], "PM支持率": [32.0, 28.0, 40.0]},
            {15: {"平博（A）": [1.0, -0.5, -0.5], "PM支持率": [-1.2, 0.2, 1.0]}, 30: {}, 60: {}},
            {},
        )
        self.assertIn("多锚静态分歧", s3)
        self.assertIn("锚差10.0pt", s3)
        self.assertIn("多锚分歧，宜观望", s3)

        evo = m._build_ai_evolution_html([], {}, None, s1 + "\n普通行")
        self.assertIn("<strong style='color:#0369a1;'>价格锚观点倾向：", evo)
        self.assertIn("<br/>普通行", evo)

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
        self.assertEqual(note.count("服务端已限制访问（账号被暂停 suspended），请在官方后台核对账户"), 1)
        self.assertEqual(get.call_count, 2)


    def test_weekend_odds_daily_cap(self):
        # NOW is Friday 2026-12-18 (BJ); +86400 is Saturday, +172800 is Sunday.
        fri = m.daily_odds_budget(NOW, 423, {"day": "2026-12-18", "used": 36})
        sat = m.daily_odds_budget(NOW + 86400, 423, {"day": "2026-12-19", "used": 36})
        sun = m.daily_odds_budget(NOW + 172800, 423, {"day": "2026-12-20", "used": 10})
        sat_low = m.daily_odds_budget(NOW + 86400, 20, {"day": "2026-12-19", "used": 10})
        self.assertEqual(fri["cap"], 33)
        self.assertEqual(sat["cap"], 60)
        self.assertEqual(sun["cap"], 60)
        self.assertEqual(sat_low["cap"], 30)


if __name__ == "__main__":
    unittest.main()
