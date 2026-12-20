"""Offline regression cases for the December audit. No real outbound requests."""
import json
import tempfile
import time
import unittest
from contextlib import ExitStack
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

import audit_records as ledger
import daily_review as review
import gsheets_manager as sheets
import jc_polymarket_monitor as monitor
import web_dashboard
from modeling.devig import compare_cross_market_1x2, parse_asian_line_str
from modeling.evaluator import evaluate_settled_records
from modeling.monitor_adapter import run_prematch_quant, _extract_total_line_and_odds


class TestAudit(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name)
        self.csv = self.path / "records.csv"
        self.jc = dict(key="500:77", fid="77", match_num="周一002", home="尤文图斯", away="蒙扎",
                       league="意甲", kickoff_ts=time.time()+7200, kickoff_str="12-15 03:45",
                       had=[1.23, 4.9, 8.2], hhad=[2, 3, 4], asian="", jqs={}, bf={}, bf500=None,
                       goal_line="-1", en_home="Juventus", en_away="Monza")
        self.item = dict(jc=self.jc, pm=None, decision={"primary_1x2": "HOME"}, signal_tags=[])

    def test_legacy_and_structured(self):
        r = dict(ai_verdict="竞彩胜平负首选主胜", result="客胜")
        self.assertEqual(monitor._extract_verdict_meta(r["ai_verdict"])[1], "主胜")
        self.assertIn("未中", review.extract_pred_and_eval(r)["hit_1x2_html"])
        self.assertEqual(review.extract_pred_and_eval(dict(r, model_version="v3"))["pred_1x2"], "-")
        self.assertEqual(review.extract_pred_and_eval(dict(r, primary_1x2="AWAY"))["pred_1x2"], "客胜")
        self.assertEqual(review.extract_pred_and_eval(self.jc)["pred_1x2"], "-")
        self.assertEqual(ledger.legacy_pick("竞彩客胜/平"), "客不败")

    def test_invalid_output(self):
        self.assertEqual(ledger.unpack({"text": "分析", "primary_1x2": "bad", "confidence": 9}), ("分析", {}))

    def test_id_and_log(self):
        with patch.object(monitor, "RECORDS_FILE", self.csv):
            monitor.upsert_records_csv([self.item], "2026-12-14")
            self.item["decision"]["primary_1x2"] = "AWAY"
            monitor.upsert_records_csv([self.item], "2026-12-15")
            rows = ledger.read_rows(self.csv)
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["biz_date"], "2026-12-14")
            self.assertEqual(rows[0]["primary_1x2"], "AWAY")
            log = (self.path / "predictions/2026-12-14.jsonl").read_text().splitlines()
            self.assertEqual([json.loads(x)["prediction"]["primary_1x2"] for x in log], ["HOME", "AWAY"])
            self.jc["kickoff_ts"] = time.time() + 500
            monitor.upsert_records_csv([self.item], "2026-12-15")
            self.assertEqual(rows, ledger.read_rows(self.csv))

    def test_cutoff(self):
        self.assertFalse(ledger.open_for_prediction({}, 100))
        self.assertFalse(ledger.open_for_prediction({"kickoff_ts":700}, 100))
        self.assertTrue(ledger.open_for_prediction({"kickoff_ts":701}, 100))

    def test_invalid_csv(self):
        self.csv.write_text("broken")
        with patch.object(monitor, "RECORDS_FILE", self.csv), self.assertRaises(ValueError):
            monitor.upsert_records_csv([self.item], "2026-12-15")
        self.assertEqual(self.csv.read_text(), "broken")

    def test_asian(self):
        for raw, expected in [("0/0.5", -0.25), ("-0/0.5", 0.25), ("1.5", -1.5)]:
            parsed = parse_asian_line_str(f"初(0.5 | 1/1) -> 即({raw} | 0.90/1.01)")
            self.assertEqual(parsed["home_handicap"], expected)
            self.assertAlmostEqual(parsed["away_odds"], 2.01)

    def test_pair_and_clv(self):
        both = dict(status="settled", result="主胜", euro_h=2, euro_d=3, euro_a=4,
                    model_h=.5, model_d=.25, model_a=.25, signal_side="主胜", signal_entry_odds=2)
        score = evaluate_settled_records([both, dict(both, model_h=""), dict(both, euro_h="")])
        self.assertEqual(score["paired"]["euro"]["n"], 1)
        self.assertEqual(score["clv_n"], 0)

    def test_historical_identity(self):
        r = dict(home="A", away="B", kickoff="12-17 03:30", status="settled", biz_date="2026-12-15")
        latest = dict(r, biz_date="2026-12-16")
        self.assertEqual(ledger.unique_rows([latest, r]), [latest])

    def test_strategy_guard(self):
        leg = {"match_num": "周一002", "pick": "胜"}
        raw = {"二串≥2.0": {"legs": [leg, dict(leg, pick="负")]},
               "稳胆": {"legs": [dict(leg, pick="让胜")]}}
        self.jc["goal_line"] = ""
        self.assertFalse(sheets.validate_and_build_strategies([self.item], raw)[0])
        self.assertIsNone(sheets._eval_leg(dict(leg, pool="hhad", pick="让胜"), "1:0"))

    def test_ask(self):
        args = dict(reference_probs={"home": .6}, pm_probs={"home": .55})
        self.assertNotIn("home_ev", compare_cross_market_1x2(**args)["polymarket"])
        edge = compare_cross_market_1x2(**args, pm_asks={"home": .61})["polymarket"]
        self.assertLess(edge["home_ev"], 0)
        self.assertGreater(edge["home_theoretical_ev"], 0)

    def test_time_and_direction(self):
        pm = {"by_side": {"home": {"prob": 30, "obi": .1, "vol": 2900},
                          "away": {"prob": 55, "obi": -.7, "vol": 9000}}}
        self.jc["euro_pin"] = [1.7, 4, 6]
        with patch("modeling.monitor_adapter.analyze_match", side_effect=lambda inp, **kw: inp):
            inp = run_prematch_quant(self.jc, pm, enable_network=False)
        self.assertEqual(inp.kickoff_utc, datetime.fromtimestamp(self.jc["kickoff_ts"], timezone.utc))
        self.assertEqual(inp.pm_fav_obi, .1)

    def test_low_volume(self):
        self.jc["euro_pin"] = [1.4, 5, 9]
        pm = {"total_vol": 30000, "1x2": {"Home": {"prob": 54, "vol": 300, "obi": -.7}}}
        self.assertNotIn("[冷-PM卖压]", monitor.evaluate_signal_tags(self.jc, {}, pm, False))
        pm["1x2"]["Home"]["vol"] = 3000
        self.assertIn("[冷-PM卖压]", monitor.evaluate_signal_tags(self.jc, {}, pm, False))

    def test_team_total(self):
        pm = {"totals": {"A队 1.5球": {"vol":900, "over_prob":55}, "2.5球":{"vol":100, "over_prob":50}}}
        self.assertEqual(_extract_total_line_and_odds({}, pm)[0], 2.5)

    @patch.dict("os.environ", {"MONITOR_MODE": "采集并发送邮件"})
    def test_pipeline(self):
        self._pipeline(True)

    @patch.dict("os.environ", {"MONITOR_MODE": "仅采集"})
    def test_collect_only(self):
        self._pipeline(False)

    def test_unconfirmed_dispatch(self):
        with patch.dict("os.environ", {"GITHUB_EVENT_NAME": "workflow_dispatch"}, clear=True), patch.object(monitor, "fetch_jc_today") as fetch:
            monitor.main()
            for mode in ("", "请选择操作（不执行）", "unknown"):
                with patch.dict("os.environ", {"MONITOR_MODE": mode}):
                    monitor.main()
            fetch.assert_not_called()

    def test_blocked_pipeline(self):
        with patch.dict("os.environ", {"MONITOR_MODE":"采集并发送邮件"}):
            self._pipeline(True, positive=False)

    def _pipeline(self, send, positive=True):
        pm = {"total_vol": 3000, "1x2": {"Juventus": dict(prob=60, vol=3000, bid=0, obi=None)},
              "scores": {}, "totals": {}, "spreads": {}}
        answer = {"500:77": {"text":"【评级与倾向】主胜", "primary_1x2":"HOME"}}
        answer["_strategies"] = {"稳胆": {"legs": [{"match_num": "周一002", "pick": "胜"}]}}
        with ExitStack() as stack:
            obj = lambda module, field, value: stack.enter_context(patch.object(module, field, value))
            obj(monitor, "RECORDS_FILE", self.csv)
            obj(review, "RECORDS_FILE", self.csv)
            obj(monitor, "SNAPSHOT_FILE", self.path / "snap.json")
            obj(web_dashboard, "DEFAULT_OUT_PATH", self.path / "index.html")
            obj(web_dashboard, "PROJECT_DIR", self.path)
            obj(monitor, "PROXY_500_URL", "")
            from ai_channels import Channels
            stack.enter_context(patch.dict("os.environ", {"DEEPSEEK_API_KEY":"fake","DEEPSEEK_USE_RELAY":"false","V2_START_DATE":"2026-12-14"}))
            stack.enter_context(patch.object(Channels, "injuries", return_value="未联网"))
            stack.enter_context(patch.object(Channels, "ask", return_value=(answer,"fake","")))
            stack.enter_context(patch.object(review, "Channels", return_value=type("Empty", (), {"order": [], "status":lambda self:""})()))
            obj(monitor, "_embed_email_logos_as_cid", lambda html: (html, []))
            def controlled_model(jc,pm):
                q = run_prematch_quant(jc,pm,enable_network=False)
                q["probs"]["blended_1x2"] = (dict(home=.85,draw=.1,away=.05) if positive
                                               else dict(home=.75,draw=.15,away=.10))
                q["evidence"] = dict(grade="B",label="测试",score=5,missing=[])
                return q
            obj(monitor, "run_prematch_quant", controlled_model)
            stack.enter_context(patch("requests.sessions.Session.request", side_effect=AssertionError("network")))
            mail = stack.enter_context(patch("smtplib.SMTP_SSL"))
            for name, value in {
                "fetch_jc_today": ([self.jc], "周一", "2026-12-14", None, None),
                "fetch_odds_api_smart": ([], {}, ""), "fetch_polymarket_all_events": [],
                "fetch_arbworld_moneyway": ([], ""), "load_latest_bfindex_data": ({}, ""),
                "load_latest_bfindex_big_trades": ([], ""), "fetch_sporttery_support_rates": ({}, ""),
                "fetch_500_jqs": {}, "fetch_500_bf": {}, "fetch_nowscore_odds_summary": [],
                "fetch_espn_scoreboard_events": [], "match_all_pm_events": pm, "upsert_strategies_to_sheet": None,
            }.items():
                stack.enter_context(patch.object(monitor, name, return_value=value))
            monitor.main()
            self.assertEqual(mail.called, send)
            self.assertEqual(mail.return_value.__enter__.return_value.sendmail.called, send)
            self.assertEqual(monitor.upsert_strategies_to_sheet.called, send and positive)
            if not positive:
                log = next((self.path/"predictions").glob("*.jsonl"))
                entry = json.loads(log.read_text().splitlines()[-1])
                self.assertLess(entry["strategy_blocks"][0]["ev"],0)
                self.assertIn("空仓", (self.path/"index.html").read_text())
            self.assertTrue((self.path/"index.html").exists())
            self.assertEqual(ledger.read_rows(self.csv)[0]["primary_1x2"], "HOME")
            for name, val in (("is_past_finish_window", True), ("fetch_scores_espn", []),
                              ("fetch_scores_500_wanchang", []), ("lookup_cn_score", "1:2")):
                stack.enter_context(patch.object(review, name, return_value=val))
            new, all_rows = review.settle_records()
            self.assertEqual(len(new), 1)
            self.assertIn("未中", review.build_email_html(new, all_rows))
            self.assertEqual(web_dashboard._load_settled_records()[0]["result"], "客胜")
            self.assertEqual(review.settle_records()[0], [])

    def test_rollup(self):
        from replay_predictions import replay
        self.jc["phase"] = "临场"
        with patch.object(monitor, "RECORDS_FILE", self.csv):
            monitor.upsert_records_csv([self.item], "2026-12-14")
            self.item["decision"]["primary_1x2"] = "AWAY"
            monitor.upsert_records_csv([self.item], "2026-12-14")
        rows = ledger.read_rows(self.csv)
        rows[0].update(status="settled", result="客胜", score="1:2")
        ledger.write_rows(self.csv, rows, monitor.CSV_FIELDS)
        db = self.path / "data.sqlite"
        with patch.dict("os.environ", V2_START_DATE="2026-12-14"):
            report = replay(self.path, db)
            self.assertEqual(report, replay(self.path, db))
        self.assertEqual(report["临场"]["n"], 1)
        self.assertIn("1/1", report["临场"]["simulated"]["AI"])

    def test_risk_categories(self):
        r = dict(risk_favorite="HOME", risk_line=-1.25, score="2:1")
        self.assertTrue(ledger.outcome_check(dict(r, risk_class="B")))
        self.assertFalse(ledger.outcome_check(dict(r, risk_class="A")))
        self.assertFalse(ledger.outcome_check(dict(r, risk_class="C")))
        self.assertTrue(ledger.outcome_check(dict(r, risk_class="D")))
        self.assertIsNone(ledger.outcome_check(dict(r, risk_class="B", risk_line="")))
