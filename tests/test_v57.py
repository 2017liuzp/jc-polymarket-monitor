from datetime import datetime, timezone
import json
import unittest
from unittest.mock import Mock, patch
import requests
import ai_channels
import backup_odds as b
import jc_polymarket_monitor as m
from test_v55 import NOW, game, fixtures, response, book


def stamp(seconds):
    return datetime.fromtimestamp(seconds, timezone.utc).isoformat()


@patch.dict("os.environ", {"API_FOOTBALL_KEY":"mock","ODDS_BACKUP_CALLS":"2"},clear=True)
@patch("time.time", return_value=NOW)
class Prices(unittest.TestCase):
    @patch("requests.get")
    def test_consensus_only(self,get,clock):
        g=game(1,35000)
        row=dict(fixture=dict(id=1),update=stamp(NOW),bookmakers=[book(i) for i in (1,2,3,4)])
        get.side_effect=[response(fixtures([g])),response([row])]
        history={}
        for _ in range(2):
            b.supplement([g],lambda j:dict(euro_pin=[2,3,4]),lambda j:(j["home"],j["away"]),str.lower,history)
            self.assertEqual(g["backup_euro"],[2.2,3.2,4.2])
            self.assertNotIn("backup_pin",g)
        self.assertEqual(get.call_count,2)

    @patch("requests.get")
    def test_old_first(self,get,clock):
        games=[game(1,5100),game(2,6000)]
        get.side_effect=[response(fixtures(games)),response([])]
        history={f"{NOW+6000}|home2|away":dict(updated=stamp(NOW-5000),until=NOW-100)}
        b.supplement(games,lambda j:{},lambda j:(j["home"],j["away"]),str.lower,history)
        self.assertEqual(get.call_args.kwargs["params"]["fixture"],2)

    def test_age(self,clock):
        for seconds,label in [(30,"较新"),(1800,"留意"),(3600,"偏旧"),(10800,"过期"),(-5,"未知")]:
            self.assertIn(label,m.pin_freshness(dict(pin_updated=stamp(NOW-seconds))))
        self.assertIn("未知",m.pin_freshness({}))

    @patch.object(m,"ODDS_API_KEY","mock")
    @patch("requests.get")
    def test_late_refresh_and_expiry(self,get,clock):
        g=dict(league="美职足",kickoff_ts=NOW+4800)
        sk=m.LEAGUE_TO_ODDS_API[g["league"]]
        cache=dict(remaining="490",leagues={sk:dict(ts=NOW-1000,events=[
            dict(euro_pin=[2,3,4],pin_updated=stamp(NOW-11000))])})
        get.return_value=Mock(status_code=503,headers={})
        events,_,_=m.fetch_odds_api_smart([g],cache)
        self.assertTrue(get.called)
        self.assertIsNone(events[0]["euro_pin"])


@patch.object(m,"PROXY_500_URL","https://example.invalid")
@patch("time.time",return_value=NOW)
class Circuit(unittest.TestCase):
    def test_cooldown_and_probe(self,clock):
        session=Mock()
        session.get.side_effect=[requests.Timeout("sensitive"),requests.Timeout("sensitive"),
                                 Mock(status_code=200,text='<tr class="odds-table-heading"></tr>')]
        state=m.breaker_500({},NOW)
        for _ in range(2):
            m.fetch_500_betfair(session,"1",cb_state=state)
        self.assertNotIn("sensitive",str(state))
        self.assertTrue(state["tripped"])
        m.fetch_500_betfair(session,"1",cb_state=m.breaker_500(state,NOW+599))
        self.assertEqual(session.get.call_count,2)
        state=m.breaker_500(state,NOW+600)
        self.assertTrue(state["probe"])
        m.fetch_500_betfair(session,"1",cb_state=state)
        self.assertFalse(state["probe"] or state["tripped"])

    def test_challenge(self,clock):
        session=Mock()
        session.get.return_value=Mock(status_code=200,text="Security Verification")
        state={}
        m.fetch_500_betfair(session,"2",cb_state=state)
        self.assertEqual(state["until"],NOW+1800)
        self.assertIn("人机验证",state["reason"])


class Markets(unittest.TestCase):
    @patch.object(m,"search_pm_fallback",return_value=[])
    @patch.object(m,"get_orderbook_strength",return_value=dict(best_bid=None,best_ask=None,bid_usd=0,obi=None))
    @patch.object(m._PM_SESSION,"get")
    def test_parent(self,get,book_data,search):
        jc=dict(en_home="Alpha",en_away="Bravo",kickoff_ts=NOW)
        parent=dict(slug="abc-2026-12-18",title="Alpha vs Bravo",markets=[
            dict(sportsMarketType="moneyline",groupItemTitle=label,gameStartTime=stamp(NOW),
                 clobTokenIds=["1"],outcomePrices=[price]) for label,price in
            [("Alpha",.5),("Draw",.3),("Bravo",.2)]])
        child=dict(parent,slug=parent["slug"]+"-more-markets",markets=[])
        get.return_value=Mock(status_code=200,json=Mock(return_value=[parent]))
        result=m.match_all_pm_events(jc,[child])
        self.assertTrue(all(m.extract_pm_hda(jc,result)))
        self.assertFalse(m.pm_same_fixture(dict(jc,kickoff_ts=NOW+86400),parent))
        self.assertFalse(m.pm_same_fixture(jc,dict(parent,title="Alpha vs Bravo Women")))
        search.assert_not_called()

    def test_review_format(self):
        obj=dict(revised_verdicts=[],revised_strategies=[])
        expected=dict(revised_verdicts={},revised_strategies={})
        self.assertEqual(m._parse_review(json.dumps(dict(result=obj))),expected)
        self.assertEqual(m._parse_review(json.dumps(json.dumps(obj))),expected)
        self.assertIsNone(m._parse_review('{"a":NaN}'))
        self.assertIsNone(m._parse_review('{"a":1,"a":2}'))

    @patch.dict("os.environ",{"DASHSCOPE_API_KEY":"mock"},clear=True)
    def test_review_retry(self):
        client=ai_channels.Channels()
        def reply(raw):
            return dict(choices=[dict(message=dict(content=raw),finish_reason="stop")]),""
        ok='{"revised_verdicts":{},"revised_strategies":{}}'
        with patch.object(client,"post",side_effect=[reply("{"),reply(ok)]) as post:
            data,_,_=client.ask("review",["QWEN"],client.deadline,"check",m._parse_review)
        self.assertEqual(data,json.loads(ok))
        self.assertIn("单行JSON",post.call_args.args[2]["messages"][0]["content"])
        self.assertIn("后续复核成功",client.status())
