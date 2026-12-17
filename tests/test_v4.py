import json
import tempfile
import unittest
from datetime import date, datetime, timezone
from pathlib import Path
from unittest.mock import patch

import audit_records
import jc_polymarket_monitor as monitor
import market_v4 as v4
import v4_report
import v4_sampler
from modeling.monitor_adapter import _extract_bf_hot_index, run_prematch_quant
from modeling.signal_engine import compute_upset_score


def risk(**kwargs):
    return compute_upset_score(dict(home=.61, draw=.24, away=.15), None, {}, {}, {}, **kwargs)


def book():
    return {"total_vol": 10000, "sides": [
        dict(key="客", vol=1500, price=6, hot=20),
        dict(key="平", vol=4000, price=4, hot=80),
        dict(key="主", vol=4500, price=1.6, hot=10)]}


def record():
    return dict(league="X", home="A", away="B", event_id="500:1", biz_date="2026-12-17",
                match_num="周四001", kickoff="12-17 19:00", kickoff_ts=10000,
                model_version="v4", status="pending", entry_source="JC",
                entry_at=datetime.fromtimestamp(1000, timezone.utc).isoformat(),
                predicted_at=datetime.fromtimestamp(1000, timezone.utc).isoformat(),
                signal_side="主胜", signal_entry_odds=1.6, primary_1x2="HOME_DRAW",
                score_top3="0:0|2:1|1:1", risk_class="A", risk_favorite="HOME",
                favorite_prob=.61, upset_score=31, risk_components='{"exchange":10,"fundamental":21}')


class V4(unittest.TestCase):
    def test_separate_handicap(self):
        import daily_review as review
        _, pick = audit_records.unpack(dict(text="让平", hhad_pick="DRAW"))
        row = dict(record(), **pick, goal_line="-1", hhad_h=3, hhad_d=4, hhad_a=2, score="2:1", result="主胜")
        self.assertEqual(v4_report.summarize([row])["accuracy"]["hhad"]["hits"], 1)
        row.pop("goal_line")
        self.assertEqual(v4_report.summarize([row])["accuracy"]["hhad"]["n"], 0)
        row.update(model_version="v4", risk_favorite="AWAY")
        self.assertEqual(review._favorite_index(row, [2,3,4]), 2)
        row.update(model_version="v3")
        self.assertEqual(review._favorite_index(row, [2,3,4]), 0)

    def test_wrong_side_hot(self):
        jc = dict(bf500=book(), euro=[1.6, 4, 6])
        hot = _extract_bf_hot_index(jc)
        self.assertEqual(hot, 10)
        self.assertEqual(risk(bf_fav_hot_index=hot)["score"], 0)
        jc["euro_pin"] = [5, 4, 1.7]
        self.assertEqual(_extract_bf_hot_index(jc), 20)

    def test_no_fake_favorite(self):
        for prices in ([2.5, 3, 2.5], [3, 2, 4], [0, 2, 4], [1.5, 4, "nan"]):
            self.assertIsNone(v4.favorite(dict(euro=prices, had=[1.2, 5, 8])))

    def test_loss_is_observation(self):
        obs = v4.exposure(dict(bfindex=book()))
        self.assertEqual(obs["loss_sides"], ["draw"])
        self.assertEqual(obs["ratios"], dict(home=.28, draw=-.6, away=.1))
        self.assertEqual(risk(bf_net_loss_ratio=.6), risk())
        jc = dict(bfindex=book(), had=[1.5, 4, 7])
        self.assertEqual(monitor.evaluate_signal_tags(jc, {}, None, False,
                         {"microstructure": {"bf_net_loss_ratio": .6}}), [])

    def test_duplicate_and_missing(self):
        data = book()
        data["sides"][0]["key"] = "主"
        self.assertFalse(v4.exposure(dict(bfindex=data)))
        self.assertIsNone(_extract_bf_hot_index(dict(euro=[2, 3, 4], bf500=data)))

    def test_cap_and_thin(self):
        micro = {"betfair_lob": {"composite": {"home": -.7}}, "franck_spread": {"fade_side":"home","fade_diff":-.05}}
        self.assertEqual(risk(bf_fav_hot_index=88, microstructure=micro)["score"], 10)
        micro["liquidity_guard"] = {"is_thin_market":True}
        self.assertEqual(risk(bf_fav_hot_index=88, microstructure=micro)["score"], 5)

    def test_fallback_not_independent(self):
        result = run_prematch_quant(dict(bfindex=book(), home="A",away="B"), enable_network=False)
        self.assertEqual(result["anchor_source"], "Betfair")
        self.assertFalse(result["microstructure"]["commission_parity"])
        self.assertFalse(result["microstructure"]["franck_spread"])

    def test_windows(self):
        jc = dict(bfindex=book(), kickoff_ts=10000, had=[1.6, 4, 6])
        points, _ = v4.observe(jc, [], 1000)
        jc["bfindex"]["sides"][0]["vol"] += 120
        _, value = v4.observe(jc, points, 1600)
        self.assertEqual(value["windows"]["10"]["exchange"]["away"]["vol"],120)
        self.assertNotIn("15",value["windows"])
        jc["bfindex"]["sides"][0]["vol"] = 1
        self.assertTrue(v4.observe(jc, points,1900)[1]["windows"]["15"]["volume_reset_or_missing"])
        jc["kickoff_ts"] += 1
        self.assertFalse(v4.observe(jc, points,4600)[1]["windows"])

    def test_close_only(self):
        r = record()
        m = dict(r,had=[1.4,4,7])
        locked = dict(r)
        for t in (9600,10000,10001):
            self.assertFalse(v4.capture_close([r],[m],"",t))
        self.assertFalse(v4.capture_close([r],[dict(m,away="C")],"",9800))
        self.assertTrue(v4.capture_close([r],[m],"",9800))
        self.assertEqual({k:r[k] for k in locked},locked)
        self.assertFalse(v4.capture_close([r],[m],"",9750))
        r.update(status="settled",score="1:1",result="平局")
        self.assertEqual(v4_report.summarize([r])["probability"]["clv_n"],1)

    def test_weekly(self):
        r = dict(record(),status="settled",score="1:1",result="平局")
        report = v4_report.report([r,r,dict(r,event_id="other",model_version="v3"),
            dict(r,event_id="late",kickoff_ts=2800)],date(2026,12,18))["cumulative"]
        self.assertEqual(report["settled"],1)
        for key in ["double","A","score_top3"]:
            self.assertEqual(report["accuracy"][key]["hits"],1)
        self.assertEqual(report["risk_bands"]["30-39"]["hits"],1)
        self.assertEqual(report["risk_without_group"]["exchange"]["20-29"]["hits"],1)

    def test_cadence(self):
        self.assertEqual([v4.interval(x) for x in (1800,1801,3601,10801,21601,86401)],[None,10,15,30,60,180])

    def test_sampler_no_send_or_predict(self):
        m = dict(record(),had=[1.5,4,6])
        with tempfile.TemporaryDirectory() as tmp, patch.object(monitor,"fetch_jc_today",
             return_value=([m],"周四","2026-12-17",None,None)), patch.object(monitor,"load_latest_bfindex_data",
             return_value=({},"")), patch.object(monitor,"fetch_nowscore_odds_summary",return_value=[]), \
             patch("time.time",return_value=7900), patch("smtplib.SMTP_SSL") as smtp, \
             patch.object(monitor,"fetch_gemini_batch_analysis") as ai:
            root = Path(tmp)
            v4_sampler.collect(root)
            v4_sampler.collect(root)
            self.assertEqual(len(next((root/"observations").glob("*.jsonl")).read_text().splitlines()),1)
            self.assertFalse((root/"records.csv").exists())
            ai.assert_not_called()
            smtp.assert_not_called()
