import unittest
from unittest.mock import patch
from datetime import datetime, timezone
import backup_odds as b
import jc_polymarket_monitor as m
from test_v55 import NOW, game, fixtures, response, book


class ReviewAndCoverage(unittest.TestCase):
    def test_review(self):
        text = '{"revised_verdicts":{"a":"第一行\n第二行"},"revised_strategies":{}}'
        self.assertIn("第二行", m._parse_review(text)["revised_verdicts"]["a"])
        self.assertIsNone(m._parse_review(text[:-1]))
        self.assertIsNone(m._parse_review('{"a":1,"a":2}'))

    def test_pm(self):
        item = dict(jc=dict(match_num="002"), pm=dict(by_side=dict(home=dict(prob=0),away=dict(prob=100))))
        self.assertEqual(m.pm_missing(item), ["平"])
        self.assertIn("002缺平", m.coverage_details([item])[1])

    def test_legacy_cap(self):
        state = dict(early_attempt=NOW, until=NOW+900,
                     updated=datetime.fromtimestamp(NOW-9000,timezone.utc).isoformat())
        self.assertEqual(b.pin_expiry(state, True), NOW+1800)
        self.assertEqual(b.pin_expiry(state, False), NOW+900)
        state["miss_at"] = NOW
        self.assertEqual(b.pin_expiry(state, True), NOW+900)

    @patch.dict("os.environ", {"API_FOOTBALL_KEY":"test","ODDS_BACKUP_CALLS":"2"}, clear=True)
    @patch("time.time",return_value=NOW)
    @patch("requests.get")
    def test_early_and_transition(self,get,clock):
        g=game(1,30000)
        hist={}
        def run():
            b.supplement([g], lambda j:{}, lambda j:(j["home"],j["away"]), str.lower,hist)
        row=dict(fixture=dict(id=1),update=datetime.fromtimestamp(NOW,timezone.utc).isoformat(),
                 bookmakers=[book(4)])
        get.side_effect=[response(fixtures([g])),response([row]),response(fixtures([g])),response([])]
        run()
        clock.return_value=NOW+2100
        run()
        self.assertEqual(get.call_count,2)
        self.assertEqual(g["pin_cache_minutes"],35)
        self.assertIn("报价12/18 16:01",m.coverage_details([dict(jc=g)])[0])
        clock.return_value=NOW+3000
        run()
        self.assertEqual(get.call_count,4)
        self.assertNotIn("backup_pin",g)
        run()
        self.assertEqual(g["pin_retry_minutes"],20)
