import json
import time
import unittest
from unittest.mock import Mock, patch
from datetime import datetime, timezone
import jc_polymarket_monitor as monitor
import backup_odds


def reply(text, finish="stop"):
    data = {"choices":[{"message":{"content":text},"finish_reason":finish}]}
    return Mock(status_code=200,json=Mock(return_value=data))


@patch.dict("os.environ",{"DEEPSEEK_API_KEY":"d","DASHSCOPE_API_KEY":"q"},clear=True)
class Review(unittest.TestCase):
    def run_case(self, bad):
        draft = reply('{"a":{"text":"【评级与倾向】主胜"}}')
        ok = reply('{"revised_verdicts":{},"revised_strategies":{}}')
        with patch("requests.post",side_effect=[draft,bad,ok]) as post, patch.object(
                monitor,"_build_match_brief",return_value=dict(key="a",signal_tags=["test"])):
            result, mode = monitor.fetch_batch_analysis([dict(jc=dict(key="a",match_num="001",web_injury_status="known"))])
        self.assertEqual([c.kwargs["json"]["model"] for c in post.call_args_list],
                         ["deepseek-v4-pro","MiniMax-M2.5","qwen3.7-plus"])
        self.assertIn("QWEN + 红队",mode)
        self.assertIn("主胜",result["a"]["text"])
        return mode

    def test_cutoff(self):
        self.assertIn("输出截断",self.run_case(reply("{","length")))

    def test_format(self):
        self.assertIn("JSON解析失败",self.run_case(reply("not JSON")))

    def test_wrong_game(self):
        self.assertIn("标识不合格",self.run_case(reply('{"revised_verdicts":{"bad":"【评级与倾向】客胜"},"revised_strategies":{}}')))


@patch.dict("os.environ",{"API_FOOTBALL_KEY":"k","ODDS_BACKUP_CALLS":"2"},clear=True)
class Backup(unittest.TestCase):
    def setUp(self):
        self.history = {}
        ts=int(time.time())+6000
        self.matches=[dict(kickoff_ts=ts,home=h,away="B") for h in ("A","C")]
        self.fixtures=[dict(fixture=dict(id=i,timestamp=ts,status=dict(short="NS")),
            teams=dict(home=dict(name=j["home"]),away=dict(name="B"))) for i,j in enumerate(self.matches,1)]

    def collect(self):
        return backup_odds.supplement(self.matches,lambda j:{},lambda j:(j["home"],j["away"]),str.lower,self.history)

    @patch("requests.get")
    def test_rotation(self,get):
        get.return_value.json.side_effect=[{"response":self.fixtures},{"response":[]}] * 2
        get.return_value.status_code=200
        self.assertIn("额度轮候1场",self.collect())
        self.collect()
        self.assertEqual([c.kwargs["params"]["fixture"] for c in get.call_args_list[1::2]],[1,2])

    @patch("requests.get")
    def test_cache(self,get):
        self.matches=self.matches[:1]
        stamp=datetime.now(timezone.utc).isoformat()
        odds=dict(fixture=dict(id=1),update=stamp,bookmakers=[dict(id=4,name="Pinnacle",bets=[
             dict(id=1,name="Match Winner",values=[dict(value=k,odd=o) for k,o in zip(["Home","Draw","Away"],[2,3,4])])])])
        get.return_value.status_code=200
        get.return_value.json.side_effect=[{"response":self.fixtures},{"response":[odds]}]
        self.collect()
        self.assertIn("缓存1场",self.collect())
        self.assertEqual(get.call_count,2)

    def test_off(self):
        with patch.dict("os.environ",{},clear=True):
            self.assertIn("未配置",self.collect())
        self.matches=[]
        self.assertIn("等待补采窗口",self.collect())
