import os
import time
from unittest import TestCase
from unittest.mock import patch, Mock
import jc_polymarket_monitor as m
import backup_odds
from ai_channels import Channels


def reply(data,remaining="0"):
    r=Mock(status_code=200,headers={"x-requests-remaining":remaining})
    r.json.return_value=data
    return r


@patch.dict(os.environ,{"BF45_TRIGGER":"workflow_dispatch","DEEPSEEK_API_KEY":"demo",
                        "API_FOOTBALL_KEY":"demo","DASHSCOPE_API_KEY":"demo"},clear=True)
class Recovery(TestCase):
    @patch("requests.get")
    def test_balance(self,get):
        get.return_value=reply({"is_available":False,"balance_infos":"never disclose"})
        c=Channels()
        c.check_direct_balance()
        self.assertNotIn("DEEPSEEK",c.order)
        self.assertIn("QWEN",c.order)
        self.assertNotIn("disclose",c.status())
        self.assertFalse(get.call_args.kwargs["allow_redirects"])
        get.return_value=reply({"is_available":True})
        c=Channels()
        c.check_direct_balance()
        self.assertIn("DEEPSEEK",c.order)

    @patch("requests.get")
    def test_relay_not_sent_to_direct(self,get):
        with patch.dict(os.environ,DEEPSEEK_USE_RELAY="true",DEEPSEEK_RELAY_KEY="demo",
                        ALIYUN_AI_BASE_URL="https://relay.example.org"):
            Channels().check_direct_balance()
        get.assert_not_called()

    @patch.object(m,"ODDS_API_KEY","demo")
    @patch("requests.get")
    def test_restored_pin(self,get):
        now=time.time()
        sk=m.LEAGUE_TO_ODDS_API["美职足"]
        cache=dict(remaining="0",quota_retry=now+1500,leagues={sk:dict(ts=now-11000,events=[])})
        game=dict(league="美职足",kickoff_ts=now+5000)
        outcomes=[dict(name=k,price=v) for k,v in [("A",2),("Draw",3),("B",4)]]
        book=dict(key="pinnacle",markets=[dict(key="h2h",outcomes=outcomes)])
        event=dict(home_team="A",away_team="B",bookmakers=[book],commence_time="2026-12-18T09:00:00Z")
        get.side_effect=[reply([], "8"),reply([event],"7")]
        events,cache,_=m.fetch_odds_api_smart([game],cache)
        self.assertEqual(events[0]["euro_pin"],[2,3,4])
        self.assertEqual(cache["quota_retry"],0)
        self.assertEqual(get.call_args.kwargs["params"]["markets"],"h2h")

    @patch.object(m,"ODDS_API_KEY","demo")
    @patch("requests.get")
    def test_no_credits(self,get):
        get.return_value=reply([])
        _,_,msg=m.fetch_odds_api_smart([dict(league="美职足",kickoff_ts=time.time()+5000)],{"remaining":"0"})
        self.assertIn("额度已用尽",msg)
        self.assertEqual(get.call_count,1)
        self.assertTrue(get.call_args.args[0].endswith("/sports/"))

    @patch("requests.get")
    def test_manual_after_denial(self,get):
        get.return_value=reply({"response":[]})
        cache={"_access":{"attempt":time.time()}}
        game=dict(home="西布罗姆",away="谢菲联",kickoff_ts=time.time()+5000)
        backup_odds.supplement([game],lambda j:{},m._get_en_pair,m._norm_en_text,cache)
        self.assertNotIn("_access",cache)
        self.assertEqual(get.call_args.args[0],"https://v3.football.api-sports.io/fixtures")
        self.assertEqual(get.call_args.kwargs["headers"]["x-apisports-key"],"demo")

    def test_safe_access_messages(self):
        for text,label in [("your IP is restricted","IP"),("domain blocked","域名"),
                           ("please verify your email","邮箱")]:
            msg=backup_odds.diagnose({"access":text+" secret"},200)
            self.assertIn(label,msg)
            self.assertNotIn("secret",msg)
