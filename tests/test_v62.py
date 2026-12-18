import unittest
from unittest.mock import Mock,patch
import market_audit_v62 as a
import backup_odds as b
import jc_polymarket_monitor as m
from modeling.data_fetchers import tactical_fetcher as t
from test_v55 import NOW,game,response,fixtures
from test_v57 import stamp
from test_v58 import sample


class Audit(unittest.TestCase):
    def setUp(self):
        self.it=sample(1)
        self.it["jc"]["phase"]="临场"
        self.it["quant"].update(model_mode="summary_stats(espn)",goals=dict(lambda_home=1.6,lambda_away=2.35,rho=-.06))

    def test_options(self):
        rec=a.audit_item(self.it,{})
        self.assertEqual(rec["markets"]["had"]["options"][0]["status"],"未提名")
        self.assertAlmostEqual(sum(rec["markets"]["hhad"]["probs"]),1,places=3)
        self.assertIn("6/6",a.summary([dict(self.it,market_audit=rec)]))
        self.assertIn("EV未达正值",a.market_html(rec))

    def test_no_synthetic(self):
        self.it["quant"]["model_mode"]="market_implied"
        self.it["jc"]["phase"]="早盘"
        rec=a.audit_item(self.it,{})
        self.assertIsNone(rec["markets"]["hhad"]["probs"])
        self.assertIn("早盘观察",a.market_html(rec))

    def test_rejected(self):
        n=a.nomination_map({"稳胆":dict(legs=[dict(match_num="1",pick="胜")])},[],[dict(strategy="稳胆",reason="不合格")])
        self.assertIn("组合未通过",a.market_html(a.audit_item(self.it,n)))
        self.it["direction_blocked"]=True
        self.assertIn("方向待核",a.market_html(a.audit_item(self.it,n)))

    def test_settlement(self):
        rec=dict(line="+1",model="history_mle(x)",markets=dict(hhad=dict(probs=[0,1,0])))
        rows=[dict(score=s,_market_audit=rec) for s in ("1:2","未赛")]
        report=a.calibration(rows)["hhad@history_mle"]
        self.assertEqual((report["n"],report["brier"]),(1,0))

    def test_cup(self):
        rows=[dict(team_name=n,league_code="LIGUE_1",source="espn",season=t.infer_european_season(),
                   matches_played=9,npxg_for=1,npxg_against=1) for n in ("Nice","Toulouse")]
        self.assertEqual(len(t.cup_reference("尼斯","图卢兹",rows)),2)
        self.assertFalse(t.cup_reference("尼斯青年队","图卢兹",rows))
        self.assertFalse(t.cup_reference("尼斯","图卢兹",rows+rows))
        rows[0]["updated_at"]=1
        self.assertFalse(t.cup_reference("尼斯","图卢兹",rows))

    def test_refresh(self):
        self.assertEqual([b.refresh_due(stamp(NOW-i),NOW) for i in (2699,2700,3599,3600)],[False,True,True,False])

    @patch.dict("os.environ",{"API_FOOTBALL_KEY":"fake","ODDS_BACKUP_CALLS":"2"},clear=True)
    @patch("time.time",return_value=NOW)
    @patch("requests.get")
    def test_backup(self,get,clock):
        g=game(1,5000)
        hist={f"{NOW+5000}|home1|away":dict(updated=stamp(NOW-2800),prices=[2,3,4],until=NOW+300,
                pin_fetched=NOW-1400,attempt=NOW-1400)}
        get.side_effect=[response(fixtures([g])),response([])]
        b.supplement([g],lambda j:dict(euro=[2,3,4]),lambda j:(j["home"],j["away"]),str.lower,hist)
        self.assertEqual(g["backup_pin"],[2,3,4])
        self.assertEqual(get.call_count,2)

    @patch.object(m,"ODDS_API_KEY","demo")
    @patch("time.time",return_value=NOW)
    @patch("requests.get")
    def test_main(self,get,clock):
        g=dict(league="德甲",kickoff_ts=NOW+15000)
        sk=m.LEAGUE_TO_ODDS_API[g["league"]]
        cache=dict(remaining="487",leagues={sk:dict(ts=NOW-2000,events=[
            dict(euro_pin=[2,3,4],pin_updated=stamp(NOW-2800),commence_ts=NOW+15000)])})
        get.return_value=Mock(status_code=503,headers={})
        events,_,_=m.fetch_odds_api_smart([g],cache)
        self.assertTrue(get.called)
        self.assertEqual(events[0]["euro_pin"],[2,3,4])
