import unittest
from unittest.mock import patch, Mock
from ai_channels import Channels
import jc_polymarket_monitor as m


def reply(data, code=200):
    if isinstance(data,str):
        data = {"choices":[{"message":{"content":data},"finish_reason":"stop"}]}
    return Mock(status_code=code,json=Mock(return_value=data))


@patch.dict("os.environ",{"DEEPSEEK_API_KEY":"d","DASHSCOPE_API_KEY":"q"},clear=True)
class Qwen(unittest.TestCase):
    @patch("requests.post")
    def test_roles(self,post):
        post.side_effect=[reply('{"a":{"text":"主胜"}}'),reply('{"revised_verdicts":{},"revised_strategies":{}}')]
        with patch.object(m,"_build_match_brief",return_value=dict(key="a",signal_tags=["test"])):
            _, status=m.fetch_batch_analysis([dict(jc=dict(key="a",match_num="001",web_injury_status="known"))])
        self.assertIn("复核通过",status)
        self.assertEqual([c.kwargs["json"]["model"] for c in post.call_args_list],["deepseek-v4-pro","MiniMax-M2.5"])

    @patch("requests.post")
    def test_injury(self,post):
        post.return_value=reply(dict(output=dict(search_info=dict(search_results=[dict(index=1,url="https://example.org/a")]),
            choices=[dict(finish_reason="stop",message=dict(content=[dict(text="[1] 消息[ref_1]\n[2] 另一个[ref_3]")]))])))
        group=[{},{}]
        self.assertIn("1/2",Channels().injuries(group))
        self.assertIn("example.org",group[0]["web_injury_note"])
        self.assertFalse(group[1])

    @patch("requests.post")
    def test_failover(self,post):
        post.side_effect=[reply({},402),reply("ok")]
        c=Channels()
        self.assertEqual(c.ask("q",c.order,c.deadline)[1],"MINIMAX/MiniMax-M2.5")
        self.assertEqual(post.call_args.kwargs["headers"]["Authorization"],"Bearer q")

    def test_workspace(self):
        with patch.dict("os.environ",{"DASHSCOPE_WORKSPACE":"bad.example.org"}):
            routes = Channels().routes
            self.assertNotIn("QWEN",routes)
            self.assertNotIn("MINIMAX",routes)
        with patch.dict("os.environ",{"DASHSCOPE_WORKSPACE":"llm-abc","OPENAI_API_KEY":"o"}):
            c=Channels()
            self.assertIn("llm-abc.cn-beijing.maas.aliyuncs.com",c.routes["QWEN"][0])
            self.assertEqual(c.review_order(c.order),["MINIMAX","QWEN","OPENAI","DEEPSEEK"])
