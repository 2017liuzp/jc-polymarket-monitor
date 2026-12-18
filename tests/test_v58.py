from datetime import datetime, timezone
import time
import unittest
from unittest.mock import Mock, patch
import backup_odds as backup
import gsheets_manager as sheets
import jc_polymarket_monitor as monitor
import market_v4 as market
from modeling.monitor_adapter import _extract_pm_signals, run_prematch_quant
from test_v55 import NOW, book


def stamp(age):
    return datetime.fromtimestamp(NOW-age, timezone.utc).isoformat()


def sample(n, probability=.55, grade="B"):
    jc=dict(match_num=str(n),fid=n,home="Alpha",away="Bravo",had=[2,3,4],
            hhad=[2,3,4],goal_line="-1",kickoff_ts=time.time()+5000)
    return dict(jc=jc,quant=dict(evidence=dict(grade=grade),probs=dict(
        blended_1x2=dict(home=probability,draw=.2,away=.8-probability))))


def validate(items, pick="胜"):
    name="稳胆" if len(items)==1 else "二串≥2.0"
    raw={name:dict(reason="伪造EV+90%",legs=[dict(match_num=g["jc"]["match_num"],pick=pick) for g in items])}
    return sheets.validate_and_build_strategies(items,raw)


class Strategy(unittest.TestCase):
    def test_combo(self):
        rows=[sample(1,.6),sample(2,.4)]
        accepted,html=validate(rows)
        self.assertFalse(accepted)
        self.assertIn("空仓",html)
        self.assertNotIn("伪造",html)
        block=rows[0]["strategy_blocks"][0]
        self.assertAlmostEqual(block["ev"],-.04)
        self.assertEqual(len(block["legs"]),2)

    def test_positive(self):
        accepted,html=validate([sample(1),sample(2)])
        self.assertAlmostEqual(accepted[0]["ev"],.21)
        self.assertNotIn("伪造",html)

    def test_no_edge_or_bad_input(self):
        for row in (sample(1,.5),sample(1,.55,"C"),sample(1,float("nan")),sample(1,1.02)):
            self.assertFalse(validate([row])[0])
        self.assertFalse(validate([sample(1)],"让胜")[0])
        row=sample(1)
        row["quant"]={}
        self.assertFalse(validate([row])[0])

    @patch.object(sheets,"_get_sheet")
    def test_sheet_guard(self,get):
        sheets.upsert_strategies_to_sheet("2026-12-18",[{},dict(ev=-.1),dict(ev=float("nan"))])
        get.assert_not_called()


class Prices(unittest.TestCase):
    def test_sync(self):
        jc=dict(euro_pin=[2,3,4],euro=[2.2,3,4],pin_updated=stamp(2000),euro_updated=stamp(10))
        monitor.apply_price_quality(jc,NOW)
        self.assertIn("两源相差",jc["price_quality"]["warning"])
        self.assertEqual(market.benchmark(jc)[0],"consensus")
        self.assertTrue(jc["raw_pin"])

    def test_stale_unknown(self):
        for when in (None,stamp(3600),stamp(-1)):
            jc=dict(euro_pin=[2,3,4],pin_updated=when)
            monitor.apply_price_quality(jc,NOW)
            self.assertEqual(market.benchmark(jc)[0],"missing")
            self.assertIsNone(jc["euro_pin"])

    @patch("modeling.monitor_adapter.analyze_match")
    def test_grade(self,analyze):
        jc=sample(1)["jc"]
        jc.update(euro_pin=[2,3,4],league="test",key="a")
        monitor.apply_price_quality(jc,NOW)
        analyze.return_value=dict(evidence=dict(grade="A",score=7,missing=[]))
        result=run_prematch_quant(jc,None,enable_network=False)
        self.assertEqual(result["evidence"]["grade"],"C")

    def test_only_contributors(self):
        rows=[dict(fixture=dict(id=1),update=stamp(600),bookmakers=[book(4)]),
              dict(fixture=dict(id=1),update=stamp(20),bookmakers=[book(i) for i in (1,2,3)])]
        self.assertEqual(backup._quotes_with_time(rows,1,NOW)[2],NOW-20)

    def test_pm(self):
        jc=sample(1)["jc"]
        quote=dict(prob=45,vol=1999,obi=.8)
        pm={"by_side":{"home":quote},"1x2":{"home":quote}}
        html,summary=monitor.build_cross_validation(jc,pm)
        self.assertIn("45.0%",html)
        self.assertIn("仅观察",html)
        self.assertEqual(_extract_pm_signals(pm),(None,{},0))
        self.assertTrue(market.pm_effective(dict(quote,vol=2000)))
        self.assertFalse(market.pm_effective(dict(quote,vol=2000,prob=100)))

    @patch.object(monitor,"PROXY_500_URL","https://example.invalid")
    def test_recovery(self):
        session=Mock()
        state=monitor.breaker_500(dict(until=NOW-1),NOW)
        rows="<tr>"+"".join("<td>2</td>" for _ in range(10))+"</tr>"
        session.get.return_value=Mock(status_code=200,text='<tr class="odds-table-heading"></tr>'+rows*3)
        self.assertTrue(monitor.fetch_500_betfair(session,"1",cb_state=state))
        self.assertTrue(state["recovered"])
