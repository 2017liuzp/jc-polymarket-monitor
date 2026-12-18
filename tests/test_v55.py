from datetime import datetime, timezone
import os
import unittest
from unittest.mock import patch, Mock
import backup_odds as b
import jc_polymarket_monitor as m


NOW = int(datetime(2026,12,18,8,1,tzinfo=timezone.utc).timestamp())


def response(rows,**headers):
    r=Mock(status_code=200,headers=headers)
    r.json.return_value={"response":rows}
    return r


def book(i):
    values=[dict(value=k,odd=p+i/10) for k,p in zip(["Home","Draw","Away"],[2,3,4])]
    return dict(id=i,name="Pinnacle" if i==4 else str(i),bets=[dict(id=1,name="Match Winner",values=values)])


def game(i,seconds):
    return dict(fid=str(i),home="Home"+str(i),away="Away",kickoff_ts=NOW+seconds)


def fixtures(games):
    return [dict(fixture=dict(id=int(g["fid"]),timestamp=g["kickoff_ts"],status=dict(short="NS")),
                 teams=dict(home=dict(name=g["home"]),away=dict(name=g["away"]))) for g in games]


@patch.dict(os.environ,{"API_FOOTBALL_KEY":"mock","ODDS_BACKUP_CALLS":"2"},clear=True)
@patch("time.time",return_value=NOW)
class Coverage(unittest.TestCase):
    def setUp(self):
        self.history={}

    def run_backup(self,games):
        return b.supplement(games,lambda j:{},lambda j:(j["home"],j["away"]),str.lower,self.history)

    @patch("requests.get")
    def test_same_response_and_cache(self,get,clock):
        g=game(1,5000)
        row=dict(fixture=dict(id=1),update=datetime.fromtimestamp(NOW,timezone.utc).isoformat(),
                 bookmakers=[book(i) for i in [1,2,3,4]])
        get.side_effect=[response(fixtures([g])),response([row])]
        for _ in range(2):
            j=g.copy()
            self.run_backup([j])
            self.assertEqual(j["backup_euro"],[2.2,3.2,4.2])
            self.assertEqual(j["backup_pin"],[2.4,3.4,4.4])
        self.assertEqual(get.call_count,2)

    @patch("requests.get")
    def test_urgent_then_rotate(self,get,clock):
        games=[game(1,15000),game(2,6500),game(3,3500)]
        get.side_effect=[response(fixtures(games)),response([])]*3
        for _ in games:
            self.run_backup(games)
        self.assertEqual([c.kwargs["params"]["fixture"] for c in get.call_args_list[1::2]],[3,2,1])

    @patch("requests.get")
    def test_server_limit(self,get,clock):
        g=game(1,4500)
        get.return_value=response(fixtures([g]),**{"x-ratelimit-requests-remaining":"0"})
        self.run_backup([g])
        self.assertIn("预算已用完",self.run_backup([g]))
        self.assertEqual(get.call_count,1)
        clock.return_value=NOW+86400
        self.run_backup([game(2,86400+4500)])
        self.assertEqual(get.call_count,2)

    @patch.object(m,"match_odds_api_event",return_value={"euro_pin":[2,3,4]})
    def test_500_priority_without_reordering(self,match,clock):
        games=[game(i,3000+i*100) for i in range(9,0,-1)]
        teams={j["fid"]:j for j in games}
        games[-1]["backup_euro"]=[2,3,4]
        self.assertEqual(m.extra_consensus_targets(games,[],teams),set("2345678"))
        self.assertEqual(games[0]["fid"],"9")

    def test_budget(self,clock):
        first=m.daily_odds_budget(NOW,498,{})
        self.assertEqual(first["cap"],36)
        first["used"]=11
        self.assertEqual(m.daily_odds_budget(NOW,487,first),first)
        self.assertEqual(m.daily_odds_budget(NOW+86400,487,first)["used"],0)

    @patch.object(m,"ODDS_API_KEY","demo")
    @patch("requests.get")
    def test_prioritize_and_cap(self,get,clock):
        games=[dict(league=k,kickoff_ts=NOW+t) for k,t in [("英超",8000),("美职足",4000)]]
        r=response([])
        r.json.return_value=[]
        get.return_value=r
        _,cache,_=m.fetch_odds_api_smart(games,{"remaining":"10"})
        self.assertIn("soccer_usa_mls",get.call_args.args[0])
        self.assertEqual(get.call_args.kwargs["params"]["markets"],"h2h")
        m.fetch_odds_api_smart(games,cache)
        self.assertEqual(get.call_count,1)

    @patch.object(m,"ODDS_API_KEY","demo")
    @patch("requests.get")
    def test_pin_alone_is_not_consensus(self,get,clock):
        g=dict(league="美职足",kickoff_ts=NOW+5000)
        outcomes=[dict(name=n,price=p) for n,p in zip(["A","Draw","B"],[2,3,4])]
        pin=dict(key="pinnacle",markets=[dict(key="h2h",outcomes=outcomes)])
        event=dict(home_team="A",away_team="B",bookmakers=[pin])
        r=response([])
        r.json.return_value=[event]
        get.return_value=r
        events,_,_=m.fetch_odds_api_smart([g],{"remaining":"498"})
        self.assertIsNone(events[0]["euro"])
        self.assertEqual(events[0]["euro_pin"],[2,3,4])

    @patch("requests.get")
    def test_reserve_for_late(self,get,clock):
        history={"day":"2026-12-18","left":10}
        self.history["_daily"]=history
        early=game(1,30000)
        self.run_backup([early])
        get.assert_not_called()
        g=game(2,5000)
        get.side_effect=[response(fixtures([g])),response([])]
        self.run_backup([early,g])
        self.assertEqual(get.call_count,2)
        self.assertEqual(history["left"],8)
