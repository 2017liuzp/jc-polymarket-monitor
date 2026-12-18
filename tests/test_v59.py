import unittest
from unittest.mock import patch
from datetime import datetime, timezone
import jc_polymarket_monitor as m
import gsheets_manager as sheets
from modeling.monitor_adapter import limit_price_evidence

NOW = 1797592800
ODDS = [2,3,4]


def stamp(age):
    return datetime.fromtimestamp(NOW-age, timezone.utc).isoformat()


class Evidence(unittest.TestCase):
    def test_ceiling(self):
        for fields, expected in (({}, "C"), (dict(euro=ODDS),"B"), (dict(euro_pin=ODDS),"B"),
                                 (dict(euro_pin=ODDS,euro=ODDS),"A")):
            for grade in "ABC":
                result = dict(grade=grade,score=8)
                limit_price_evidence(fields,result)
                self.assertEqual(result["grade"],max(expected,grade))

    def test_stale_replaced(self):
        event = dict(euro=ODDS, euro_pin=ODDS, pin_updated=stamp(3600), kelly_var=1)
        jc = dict(backup_euro=[3,4,5],backup_euro_updated=stamp(60),
                  backup_pin=[2,4,5],pin_updated=stamp(120))
        m.select_quotes(jc,event,NOW)
        m.apply_price_quality(jc,NOW)
        self.assertEqual(jc["price_quality"]["valid_count"],2)
        self.assertIsNone(jc["kelly_var"])
        self.assertEqual(jc["euro_pin"],[2,4,5])
        self.assertIn("PM有效 0/3",m.quality_line(dict(jc=jc)))

    def test_primary_kept(self):
        event = dict(euro=ODDS, euro_updated=stamp(5))
        jc = dict(backup_euro=[3,4,5],backup_euro_updated=stamp(50))
        m.select_quotes(jc,event,NOW)
        self.assertNotIn("backup_euro",jc)
        self.assertEqual(jc["euro_updated"],stamp(5))

    def test_migration_retry(self):
        league,key = next(iter(m.LEAGUE_TO_ODDS_API.items()))
        matches = [dict(league=league,kickoff_ts=NOW+5000)]
        old = dict(ts=NOW-5,events=[dict(euro=ODDS)],separate_books=True)
        cache = dict(leagues={key:old},remaining="495")
        with patch.object(m,"ODDS_API_KEY","fake"), patch.object(m.time,"time",return_value=NOW), patch.object(m.requests,"get",side_effect=TimeoutError) as get:
            _,cache,_ = m.fetch_odds_api_smart(matches,cache)
            m.fetch_odds_api_smart(matches,cache)
            get.assert_called_once()
        self.assertFalse(m.legacy_prices(dict(events=[dict(euro=ODDS,euro_updated=None)])))

    def test_history(self):
        last = dict(anchor_source="Betfair",anchor_feed="BFindex",pin_probs=[40,30,30])
        for fields in ({},dict(anchor_source="Pinnacle",anchor_feed="BFindex"),
                       dict(anchor_source="Betfair",anchor_feed="The Odds API")):
            html = m._build_ai_evolution_html([dict(fields,pin_probs=[50,30,20]),last],{},None)
            self.assertIn("不可比",html)
            self.assertNotIn("百分点",html)
        html = m._build_ai_evolution_html([dict(last,pin_probs=[50,30,20]),last],{},None)
        self.assertIn("必发（BFindex）",html)
        self.assertIn("-10.0个百分点",html)

    def test_review(self):
        self.assertEqual(m._parse_review(chr(65279)+'[{"revised_verdicts":[]}]'),dict(revised_verdicts={}))
        for raw in ('[{},{}]', '[{"a":1,"a":2}]','[{"a":NaN}]','[{}'):
            self.assertIsNone(m._parse_review(raw))

    def test_empty(self):
        owner = dict(jc=dict(match_num="002"))
        sheets.validate_and_build_strategies([owner],{"稳胆":{}})
        self.assertEqual({e["category"] for e in owner["strategy_blocks"]},{"主动空仓","无候选"})
