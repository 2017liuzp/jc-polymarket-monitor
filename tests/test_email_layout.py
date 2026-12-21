from datetime import datetime, timezone
import os
import time
import unittest
from unittest.mock import patch

import anchor_tracks as at
import backup_odds as b
import jc_polymarket_monitor as m
from test_v55 import NOW, game, response


class EmailLayoutTests(unittest.TestCase):
    def _sample_items(self):
        fresh_ts = datetime.fromtimestamp(time.time() - 360, timezone.utc).isoformat()
        return [
            {
                "jc": {
                    "match_num": "周六006",
                    "euro_pin": [2.1, 3.3, 3.4],
                    "euro": [2.15, 3.25, 3.35],
                    "pin_updated": fresh_ts,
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
                    "match_num": "周六007",
                    "euro_pin": [1.9, 3.4, 3.9],
                    "euro": [1.95, 3.35, 3.85],
                    "pin_updated": fresh_ts,
                },
                "pm": {
                    "by_side": {
                        "home": {"prob": 50, "vol": 3000},
                        "draw": {"prob": 25, "vol": 500},
                        "away": {"prob": 25, "vol": 400},
                    }
                },
            },
            {
                "jc": {
                    "match_num": "周六008",
                    "raw_consensus": [1.8, 3.6, 4.2],
                    "euro_feed": "500网欧赔参考",
                },
                "pm": None,
            },
        ]

    def test_unified_top_panel_structure_and_grouping(self):
        items = self._sample_items()
        odds_note = (
            "使用缓存 · The Odds API 额度状态 415 · 今日已计44/60点 · "
            "API-Football补采上限为0 · iSports未配置，综合欧赔备用源不可用"
        )
        bf_status = (
            "BFindex导出 10 场(足球_竞彩赛事_latest.csv) + BF大单限量样本"
            "（标盘本轮10笔·本轮最新距今8分·近1小时去重15笔·样本未变·含往批5笔/"
            "大小本轮10笔·本轮最新距今8分·近1小时去重23笔·样本未变·含往批13笔/"
            "亚盘本轮10笔·本轮最新距今8分·近1小时去重5笔·样本未变） · "
            "本次重新采集 12-19 16:10（北京时间） · 近1小时大单匹配10场（赛事表命中 9 场） / "
            "Arbworld已拉取 40 场（命中 1 场） / 500命中 5 场"
        )
        ai_mode = (
            "V6.7 DEEPSEEK/deepseek-v4-pro · 复核失败，保留初判 · AI研判14/14场，其余按规则 · "
            "千问Flash 伤停联网有引用2/4场，引用内容未独立核实 · 伤停引用缓存10场（未独立核实） · "
            "qwen4-max 复核 QWEN HTTP 403、deepseek-v4-pro 复核 字段或比赛标识不合格 · "
            "本轮成功响应7次 · 已知75,824 Tokens · 已知标价估算¥0.6501（未扣赠额及折扣，按高峰价） · 不含搜索工具费"
        )
        html = m.build_source_panel_html(
            items, odds_note, "捷报已拉取 702 场 · 周六010无匹配对阵", 2,
            "竞彩官方已拉取 35 场(含让球)", 3, 3, 3,
            bf_status, 3, 2, 1, 1, 2, 2, ai_mode,
        )
        for token in (
            "数据来源与引擎",
            "欧亚指数", "竞彩/捷报", "必发资金", "PM 市场", "AI 引擎",
            "The Odds API 余 415 点（今日 44/60点）",
            "双有效", "2/3 场",
            "500网参考 1 场 · API-Football 已停用 · iSports 未配置",
            "周六006、007",
            "缺平博(1)：", "周六008",
            "周六010无匹配对阵",
            "BFindex 命中", "2/10 场", "16:10",
            "标盘 10笔(8m前 · 1h去重15) ｜ 大小 10笔(8m前 · 1h去重23) ｜ 亚盘 10笔(8m前 · 1h去重5)",
            "成交不足(1场)：周六007(平/客)",
            "未匹配(1)：",
            "复核失败（保留初判）",
            "伤停联网 2/4场 / 缓存 10场",
            "75,824 Tokens · 估算 ¥0.65（不含搜索费）",
            "通道备注：qwen4-max 复核 QWEN HTTP 403",
            "红队复核未通过（保留初判）",
        ):
            self.assertIn(token, html)
        self.assertNotIn("API-Football 补采受限", html)
        self.assertNotIn("415（", html)

    def test_odds_api_real_problem_and_budget_cap_alerts(self):
        items = self._sample_items()
        def render(odds_note):
            return m.build_source_panel_html(
                items, odds_note, "", 0, "", 0, 0, 0, "", 0, 0, 0, 0, 0, 0,
                "V6.7 DEEPSEEK/deepseek-v4-pro · 红队风控复核通过 · AI研判3/3场 · 已知5,000 Tokens · 已知标价估算¥0.0050",
            )
        self.assertNotIn("⚠ 异常提醒", render("更新1个联赛 · The Odds API 额度状态 415 · 今日已计10/60点"))
        self.assertIn("Odds API 额度用尽", render("使用缓存 · The Odds API 额度状态 0（额度已用尽）"))
        self.assertIn("Odds API 请求受限（34/60点）", render("使用缓存 · The Odds API 额度状态 未知（请求受限） · 今日已计34/60点"))
        self.assertIn("Odds API 今日预算已满（60/60点）", render("使用缓存 · The Odds API 额度状态 415 · 今日已计60/60点"))

    def test_empty_items_safe(self):
        html = m.build_source_panel_html([], "", "", 0, "", 0, 0, 0, "", 0, 0, 0, 0, 0, 0, "")
        self.assertIn("数据来源与引擎", html)
        self.assertIn("未运行", html)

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
        fri = m.daily_odds_budget(NOW, 423, {"day": "2026-12-18", "used": 36})
        sat = m.daily_odds_budget(NOW + 86400, 423, {"day": "2026-12-19", "used": 36})
        sun = m.daily_odds_budget(NOW + 172800, 423, {"day": "2026-12-20", "used": 10})
        sat_low = m.daily_odds_budget(NOW + 86400, 20, {"day": "2026-12-19", "used": 10})
        self.assertEqual(fri["cap"], 33)
        self.assertEqual(sat["cap"], 80)
        self.assertEqual(sun["cap"], 80)
        self.assertEqual(sat_low["cap"], 30)


    def test_daily_frozen_cards_lifecycle_and_zero_network(self):
        t0 = 1800000000
        it1 = {"jc": {"key": "k1", "match_num": "周六001", "kickoff_ts": t0, "kickoff_str": "12-19 14:00", "home": "A", "away": "B", "league": "澳超"}}
        it2 = {"jc": {"key": "k2", "match_num": "周六002", "kickoff_ts": t0 + 7200, "kickoff_str": "12-19 16:00", "home": "C", "away": "D", "league": "英超"}}
        card1 = "<div style=\"margin:0 0 24px;\"><img src='https://a.espncdn.com/i/teamlogos/soccer/500/1.png'/>CARD_1</div>"
        card2 = "<div style=\"margin:0 0 24px;\">CARD_2</div>"

        # Round 1: both matches open -> cached, zero frozen
        dc = m._update_daily_cards(None, "2026-12-19", [it1, it2], [card1, card2], "2026-12-19 13:50")
        self.assertNotIn("espncdn.com", dc["cards"]["k1"]["card_html"])
        sec0, cnt0 = m.build_frozen_cards_section(dc, {"k1", "k2"}, "2026-12-19", t0 - 600)
        self.assertEqual((sec0, cnt0), ("", 0))

        # Round 2: k1 started/finished, only k2 open -> k1 shown in frozen archive without updating k1
        dc2 = m._update_daily_cards(dc, "2026-12-19", [it2], ["<div>CARD_2_NEW</div>"], "2026-12-19 15:50")
        self.assertEqual(dc2["cards"]["k1"]["frozen_at"], "2026-12-19 13:50")
        self.assertEqual(dc2["cards"]["k2"]["frozen_at"], "2026-12-19 15:50")
        sec1, cnt1 = m.build_frozen_cards_section(dc2, {"k2"}, "2026-12-19", t0 + 1800)
        self.assertEqual(cnt1, 1)
        self.assertIn("已开赛归档", sec1)
        self.assertIn("CARD_1", sec1)
        self.assertNotIn("CARD_2_NEW", sec1)

        # After 2+ hours past k1 kickoff -> marked 已完赛归档
        sec2, cnt2 = m.build_frozen_cards_section(dc2, {"k2"}, "2026-12-19", t0 + 7500)
        self.assertEqual(cnt2, 1)
        self.assertIn("已完赛归档", sec2)

        # Next day (new biz_date) -> automatically clears previous day's cards
        dc_next = m._update_daily_cards(dc2, "2026-12-20", [], [], "2026-12-20 11:00")
        self.assertEqual(dc_next["cards"], {})
        self.assertEqual(m.build_frozen_cards_section(dc2, set(), "2026-12-20", t0 + 90000), ("", 0))


    def test_team_aliases_fix_santander_excelsior_elversberg(self):
        # 周六008: Racing Santander full name in Odds API & PM
        self.assertTrue(m._en_team_match("racing santander", "Real Racing Club de Santander"))
        self.assertTrue(m._en_team_match("racing santander", "Sevilla vs Racing de Santander"))
        # 周六014: SBV精英 -> excelsior
        self.assertEqual(m._get_en_pair({"home": "SBV精英", "away": "阿尔克马"}), ("excelsior", "az alkmaar"))
        self.assertTrue(m._en_team_match("excelsior", "Excelsior vs AZ Alkmaar"))
        # 周六010: 埃沃斯堡 Nowscore Chinese aliases
        for alt in ("艾禾斯堡", "埃尔弗斯贝格", "艾尔弗斯贝格"):
            res = m.match_nowscore_odds("埃沃斯堡", "汉堡", [{"home": alt, "away": "汉堡", "euro_text": "2.1 3.4 3.2", "asian_text": "平手"}])
            self.assertEqual(res["euro_text"], "2.1 3.4 3.2")

    @patch.dict(os.environ, {"DEEPSEEK_API_KEY": "d", "DASHSCOPE_API_KEY": "q", "QWEN_REVIEW_MODEL": "qwen3.8-max", "AI_ENABLE_MINIMAX": "false"}, clear=True)
    @patch("requests.post")
    def test_qwen_review_model_override_and_tolerant_review_check(self, post):
        import json
        from test_v42 import reply
        draft = {"a": {"text": "【评级与倾向】主胜", "primary_1x2": "HOME"}}
        review_resp = {
            "revised_verdicts": {},
            "revised_strategies": None,
            "confirmed_directions": {"a": "HOME"},
            "summary": "无需改判",
        }
        post.side_effect = [reply(json.dumps(draft)), reply(json.dumps(review_resp))]
        game_item = {"jc": {"key": "a", "match_num": "001", "web_injury_status": "known"}}
        with patch.object(m, "_build_match_brief", return_value={"key": "a", "signal_tags": ["x"]}):
            data, status = m.fetch_batch_analysis([game_item])
        self.assertIn("红队风控复核通过", status)
        self.assertEqual([c.kwargs["json"]["model"] for c in post.call_args_list], ["deepseek-v4-pro", "qwen3.8-max"])

    @patch.dict(os.environ, {"DEEPSEEK_API_KEY": "d", "DASHSCOPE_API_KEY": "q", "QWEN_MODEL": "qwen3.8-max", "QWEN_REVIEW_MODEL": "qwen3.8-max", "AI_ENABLE_MINIMAX": "false"}, clear=True)
    @patch("requests.post")
    def test_qwen_review_model_never_falls_back_to_qwen4_max(self, post):
        import json
        from test_v42 import reply
        draft = {"a": {"text": "【评级与倾向】主胜", "primary_1x2": "HOME"}}
        # qwen3.8-max returns invalid JSON -> must fall back directly to deepseek-v4-pro, NOT qwen4-max
        post.side_effect = [reply(json.dumps(draft)), reply("{"), reply('{"revised_verdicts":{},"revised_strategies":{}}')]
        game_item = {"jc": {"key": "a", "match_num": "001", "web_injury_status": "known"}}
        with patch.object(m, "_build_match_brief", return_value={"key": "a", "signal_tags": ["x"]}):
            _, status = m.fetch_batch_analysis([game_item])
        self.assertIn("红队风控复核通过", status)
        models_called = [c.kwargs["json"]["model"] for c in post.call_args_list]
        self.assertNotIn("qwen4-max", models_called)
        self.assertEqual(models_called, ["deepseek-v4-pro", "qwen3.8-max", "deepseek-v4-pro"])

    @patch.dict(os.environ, {"DEEPSEEK_API_KEY": "d", "DASHSCOPE_API_KEY": "q", "QWEN_REVIEW_MODEL": "qwen3.8-max"}, clear=True)
    @patch("requests.post")
    def test_review_auto_prepends_missing_header(self, post):
        import json
        from test_v42 import reply
        draft = {"a": {"text": "【评级与倾向】主胜", "primary_1x2": "HOME"}}
        review_resp = {
            "revised_verdicts": {"a": {"text": "★★防冷；主不败", "primary_1x2": "HOME_DRAW"}},
            "revised_strategies": {},
        }
        post.side_effect = [reply(json.dumps(draft)), reply(json.dumps(review_resp))]
        game_item = {"jc": {"key": "a", "match_num": "001", "web_injury_status": "known"}}
        with patch.object(m, "_build_match_brief", return_value={"key": "a", "signal_tags": ["x"]}):
            data, status = m.fetch_batch_analysis([game_item])
        self.assertIn("红队风控复核通过", status)
        self.assertTrue(data["a"]["text"].startswith("【评级与倾向】"))
        self.assertIn("★★防冷；主不败", data["a"]["text"])

    def test_clickable_animated_banner_block_and_cid(self):
        with patch.dict(os.environ, {"DASHBOARD_URL": "https://example.com/live"}, clear=False):
            html, cid_item = m._build_email_banner_block()
        self.assertIn("href='https://example.com/live'", html)
        self.assertIn("src='cid:banner_hero@jcmon'", html)
        self.assertIsNotNone(cid_item)
        cid, payload, subtype = cid_item
        self.assertEqual(cid, "banner_hero@jcmon")
        self.assertEqual(subtype, "gif")
        self.assertTrue(payload.startswith(b"GIF89a"))
        self.assertIn(b"NETSCAPE2.0", payload)


if __name__ == "__main__":
    unittest.main()
