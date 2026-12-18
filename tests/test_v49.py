from datetime import datetime, timezone
import os
import unittest
from unittest.mock import patch, Mock
import backup_odds as odds
import bfindex_csv_parser as bf
import jc_polymarket_monitor as m
from collector import run


class Coverage(unittest.TestCase):
    def test_mls(self):
        game = dict(league="美职足",home="温哥华",away="新英格兰",kickoff_ts=10000)
        event = dict(home="Vancouver Whitecaps FC",away="New England Revolution",
                     sport_key="soccer_usa_mls",commence_ts=10000)
        self.assertEqual(m.LEAGUE_TO_ODDS_API[game["league"]],event["sport_key"])
        self.assertEqual(m.match_odds_api_event(game,[event]),event)
        self.assertFalse(m.match_odds_api_event(game,[dict(event,commence_ts=11000)]))
        self.assertFalse(m.match_odds_api_event(game,[event,event]))

    @patch.dict(os.environ,dict(API_FOOTBALL_KEY="dummy",ODDS_BACKUP_CALLS="2"),clear=True)
    @patch("requests.get")
    @patch("backup_odds.time.time",return_value=1797554474)
    def test_early_median_cache(self,clock,get):
        game=dict(home="西布罗姆",away="谢菲联",kickoff_ts=1797624000)
        fixture=dict(fixture=dict(id=123,status=dict(short="NS"),timestamp=game["kickoff_ts"]),
                     teams=dict(home=dict(name="West Brom"),away=dict(name="Sheffield Utd")))
        def book(i):
            vals=[dict(value=name,odd=p+i/10) for name,p in zip(["Home","Draw","Away"],[2,3,4])]
            return dict(id=i,name=str(i),bets=[dict(id=1,name="Match Winner",values=vals)])
        row=dict(fixture=dict(id=123),update=datetime.fromtimestamp(clock(),timezone.utc).isoformat(),
                 bookmakers=[book(i) for i in [1,2,3]])
        get.return_value.status_code=200
        get.return_value.json.side_effect=[dict(response=[fixture]),dict(response=[row])]
        history={}
        for _ in range(2):
            match=game.copy()
            odds.supplement([match],lambda j:{},m._get_en_pair,m._norm_en_text,history)
            self.assertEqual(match["backup_euro"],[2.2,3.2,4.2])
            self.assertNotIn("backup_pin",match)
        self.assertEqual(get.call_count,2)

    def test_extra_feed(self):
        game=dict(bfindex={"home":"A"})
        m.apply_500_euro(game,dict(euro_500=[2,3,4]))
        self.assertIn("500",game["euro_feed"])
        self.assertNotIn("euro_pin",game)
        m.apply_500_euro(game,dict(euro_500=[3,4,5]))
        self.assertEqual(game["euro"],[2,3,4])
        self.assertIn("平博",m.calc_jc_euro_html(None,None,[2,3,4],None,None)[0])

    def test_window(self):
        a = dict(record_ts=9000,kickoff_ts=20000,market="标盘",amount=100)
        b = dict(a,record_ts=6400,amount=200)
        old = dict(a,record_ts=6399,market="大小")
        rows=[old,b,a,a,dict(a,record_ts=10001),dict(a,kickoff_ts=9900)]
        live,state,note=bf.recent_trade_window(rows,{},10000)
        self.assertEqual(live,[a,b])
        self.assertIn("仅历史",note)
        self.assertIn("样本未变",bf.recent_trade_window(rows[::-1],state,10000)[2])
        self.assertEqual(bf.recent_trade_window(rows[:3],state,14000)[0],[])

    @patch("collector.run.step")
    def test_sort(self,step):
        page=Mock(url="https://www.tycpzs.com/")
        header=page.locator.return_value.filter.return_value
        header.count.return_value=2
        self.assertFalse(run.newest_first(page))
        step.assert_not_called()
        header.count.return_value=1
        header.get_attribute.side_effect=["none","ascending","ascending","descending","descending"]
        self.assertTrue(run.newest_first(page))
        self.assertEqual(step.call_count,2)
