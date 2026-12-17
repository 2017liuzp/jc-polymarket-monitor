import json
import time
import unittest
from datetime import datetime, timezone
from unittest.mock import Mock, patch

from ai_channels import Channels
import backup_odds
import daily_review
import jc_polymarket_monitor as m


def response(content, status=200):
    data = {"choices":[{"message":{"content":content}, "finish_reason":"stop"}]} if isinstance(content, str) else content
    return Mock(status_code=status, json=Mock(return_value=data))


@patch.dict("os.environ", {"DEEPSEEK_API_KEY":"ds", "OPENAI_API_KEY":"oa", "AI_PRIMARY":"OPENAI"}, clear=True)
class Engines(unittest.TestCase):
    @patch("requests.post")
    def test_both_channels(self, post):
        items = [dict(jc=dict(key="abc",match_num="周四001",web_injury_status="known"))]
        post.side_effect = [response(json.dumps({"abc":{"text":"【评级与倾向】主胜","primary_1x2":"HOME"}})),
                            response('{"revised_verdicts":{},"revised_strategies":{}}')]
        with patch.object(m, "_build_match_brief", return_value={"key":"abc","signal_tags":["A"]}):
            result, label = m.fetch_batch_analysis(items)
        self.assertEqual(result["abc"]["primary_1x2"],"HOME")
        self.assertIn("复核通过", label)
        self.assertIn("OPENAI/", label)
        self.assertIn("DEEPSEEK/", label)
        self.assertEqual([call.kwargs["headers"]["Authorization"] for call in post.call_args_list], ["Bearer oa","Bearer ds"])

    @patch("requests.post")
    def test_402_no_repeat(self, post):
        post.side_effect = [response("private",402),response("ok"),response("ok")]
        c = Channels()
        for i in range(2):
            self.assertEqual(c.ask("q",c.order,c.deadline)[0],"ok")
        self.assertEqual(post.call_count,3)
        self.assertNotIn("private",c.status())
        self.assertIn("402",c.status())

    @patch("requests.post")
    def test_invalid_json_and_budget(self, post):
        with patch.dict("os.environ", {"AI_MAX_CALLS":"2"}):
            c = Channels()
        post.side_effect = [response("not-json"),response('{"ok":true}')]
        self.assertTrue(c.ask("q",c.order,c.deadline,parser=json.loads)[0]["ok"])
        self.assertIsNone(c.ask("q",c.order,c.deadline)[0])
        self.assertEqual(post.call_count,2)

    @patch("requests.post")
    def test_review_single_engine(self, post):
        post.return_value = response("【调优建议】<b>")
        with patch.dict("os.environ", {"OPENAI_API_KEY":""}):
            text, label = daily_review.fetch_ai_review([],[],dict(total=0),{}, {})
        self.assertIn("DEEPSEEK",label)
        self.assertIn("&lt;b&gt;",text)

    @patch("requests.post")
    def test_relay(self, post):
        post.return_value = response("ok")
        with patch.dict("os.environ", {"OPENAI_USE_RELAY":"true","ALIYUN_AI_BASE_URL":"https://example.org/v1"}):
            self.assertNotIn("OPENAI",Channels().order)
            with patch.dict("os.environ", {"OPENAI_RELAY_KEY":"independent"}):
                c = Channels()
                c.ask("q",c.order,c.deadline)
                self.assertEqual(post.call_args.args[0],"https://example.org/v1/chat/completions")
                self.assertEqual(post.call_args.kwargs["headers"]["Authorization"],"Bearer independent")
                self.assertFalse(post.call_args.kwargs["allow_redirects"])
                self.assertIn("未联网",c.injuries([{}]))
                self.assertEqual(post.call_count,1)

    @patch("requests.post")
    def test_search_citation(self, post):
        post.return_value = response({"status":"completed","output":[{"content":[dict(text="[1] 一队缺阵资料\n[2] 二队消息",annotations=[
            dict(type="url_citation",url="https://example.org/news",start_index=6)])]}]})
        group = [{},{}]
        self.assertIn("1/2",Channels().injuries(group))
        self.assertIn("example.org",group[0]["web_injury_note"])
        self.assertNotIn("web_injury_note",group[1])

    @patch("requests.post")
    def test_no_credentials(self, post):
        with patch.dict("os.environ", {}, clear=True):
            self.assertEqual(m.fetch_batch_analysis([{}])[0],{})
        post.assert_not_called()


class Markets(unittest.TestCase):
    def setUp(self):
        self.now = int(time.time())
        self.book = dict(id=4,name="Pinnacle",bets=[dict(id=1,name="Match Winner",
            values=[dict(value=k,odd=p) for k,p in zip(("Away","Home","Draw"),("4","2","3"))])])
        self.quote = dict(fixture=dict(id=91), update=datetime.now(timezone.utc).isoformat(),bookmakers=[self.book])
        self.match = dict(kickoff_ts=self.now+4000)
        self.fixture = dict(fixture=dict(id=91,timestamp=self.now+4000,status=dict(short="NS")),
                            teams=dict(home=dict(name="ABC"),away=dict(name="XYZ")))

    def test_exact_book(self):
        self.assertEqual(backup_odds.pinnacle([self.quote],91,self.now+1)[0],[2,3,4])
        self.assertIsNone(backup_odds.pinnacle([self.quote],91,self.now+12000))
        self.assertIsNone(backup_odds.pinnacle([self.quote],92,self.now+1))
        self.book["name"]="Other"
        self.assertIsNone(backup_odds.pinnacle([self.quote],91,self.now+1))

    @patch.dict("os.environ", {"API_FOOTBALL_KEY":"fake"},clear=True)
    @patch("requests.get")
    def test_backup(self, get):
        def run():
            return backup_odds.supplement([self.match],lambda jc:{}, lambda jc:("abc","xyz"),str.lower)
        get.side_effect=[response({"response":[self.fixture]}),response({"response":[self.quote]})]
        self.assertIn("补齐平博1场", run())
        self.assertEqual(self.match.pop("backup_pin"),[2,3,4])
        self.fixture["teams"]["away"]["name"]="XYZ Women"
        get.side_effect=[response({"response":[self.fixture]})]
        run()
        self.assertNotIn("backup_pin",self.match)
        get.side_effect=[response({"errors":{"limit":"quota"}})]
        self.assertIn("异常",run())

    def test_alerts(self):
        init = dict(had=[2,3,4])
        jc = dict(had=[1.98,3,4])
        self.assertEqual(m.alert_level(jc,init,{},["波动"]),"普通波动")
        jc["had"]=[1.6,3,4]
        self.assertEqual(m.alert_level(jc,init,{},["波动"]),"值得关注")
        jc["pin_factor"]=dict(steam_dir="客胜",steam_delta=4)
        self.assertEqual(m.alert_level(jc,init,{},["波动"]),"值得关注")
        jc["pin_factor"]["steam_dir"]="主胜"
        self.assertEqual(m.alert_level(jc,init,{},["波动"]),"重大异动")


class Relay(unittest.TestCase):
    @patch("requests.get")
    def test_data_relay(self, get):
        import nowscore_client as ns
        get.return_value = Mock(status_code=200, text="data")
        with patch.object(ns,"RELAY_BASE",""), patch.object(ns,"RELAY_TOKEN","sample"):
            ns._fetch_via_relay(ns.EURO_URL)
            self.assertEqual(get.call_args.args[0],ns.EURO_URL)
            self.assertNotIn("sample",str(get.call_args))
        with patch.object(ns,"RELAY_BASE","https://example.org/"), patch.object(ns,"RELAY_TOKEN","sample"):
            ns._fetch_via_relay(ns.EURO_URL)
            self.assertEqual(get.call_args.kwargs["params"]["token"],"sample")
