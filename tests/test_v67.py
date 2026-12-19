import json
import time
import unittest
from unittest.mock import patch
from test_v42 import reply
import ai_cost
from ai_channels import Channels
import jc_polymarket_monitor as m


def exhausted():
    return reply({"error":{"code":"AllocationQuota.FreeTierOnly"}},403)


@patch.dict("os.environ",{"DEEPSEEK_API_KEY":"d","DASHSCOPE_API_KEY":"q"},clear=True)
class Costs(unittest.TestCase):
    @patch("requests.post")
    def test_quota_scoped_and_persisted(self,post):
        post.side_effect=[exhausted(),reply("ok"),reply("ok")]
        c=Channels()
        self.assertEqual(c.ask("a",["MINIMAX","QWEN"],c.deadline)[0],"ok")
        state=json.loads(json.dumps({"cooldown":c.cooldown}))
        other=Channels()
        other.cooldown=state["cooldown"]
        self.assertEqual(other.ask("a",["MINIMAX","QWEN"],other.deadline)[0],"ok")
        self.assertEqual([x.kwargs["json"]["model"] for x in post.call_args_list],
                         ["MiniMax-M2.5","qwen3.7-plus","qwen3.7-plus"])
        self.assertEqual(other.remaining,9)

    @patch("requests.post")
    def test_plus_explicit(self,post):
        post.side_effect=[exhausted(),reply("ok")]
        with patch.dict("os.environ",{"QWEN_MODEL":"qwen3.8-max"}):
            c=Channels()
            self.assertIsNone(c.ask("a",["QWEN"],c.deadline)[0])
            with patch.dict("os.environ",{"AI_QWEN_PLUS_FALLBACK":"true"}):
                self.assertEqual(c.ask("a",["QWEN"],c.deadline)[1],"QWEN/qwen3.7-plus")
        self.assertEqual(post.call_count,2)

    @patch("requests.post")
    def test_other_denial(self,post):
        post.return_value=reply({"code":"InvalidAccess"},403)
        c=Channels()
        c.ask("a",["QWEN"],c.deadline)
        self.assertFalse(c.cooldown)
        self.assertIn("QWEN",c.disabled)

    @patch("requests.post")
    def test_flash_quota(self,post):
        post.side_effect=[exhausted(),reply("ok")]
        with patch.dict("os.environ",{"QWEN_SEARCH_MODEL":"qwen3.8-flash"}):
            c=Channels()
            c.injuries([{} for _ in range(6)])
            self.assertEqual(c.ask("a",["QWEN"],c.deadline)[0],"ok")
        self.assertEqual(post.call_count,2)

    def test_usage(self):
        meter=ai_cost.Meter()
        meter.record(dict(usage=dict(input_tokens=1000,output_tokens=100)),"qwen3.8-flash",False,True)
        meter.record(dict(usage=dict(prompt_tokens=1000,completion_tokens=100)),"deepseek-v4-pro",False)
        meter.record(dict(usage=dict(prompt_tokens=10,completion_tokens=2)),"deepseek-v4-pro",True)
        meter.record({},"other",False)
        self.assertAlmostEqual(meter.estimated,0.01277)
        self.assertEqual(meter.tokens,2212)
        self.assertIn("用量不全1次，未定价1次",meter.summary())

    def game(self):
        return dict(jc=dict(key="a",match_num="001",web_injury_status="known",
                            phase="早盘",kickoff_ts=round(time.time())+40000))

    @patch("requests.post")
    def test_reuse_and_no_strategy(self,post):
        post.side_effect=[reply('{"a":{"text":"主胜","primary_1x2":"HOME"},"_strategies":{"稳胆":"空仓"}}'),
                          reply('{"revised_verdicts":{},"revised_strategies":{}}')]
        state={}
        it=self.game()
        with patch.object(m,"_build_match_brief",return_value=dict(key="a",signal_tags=["x"])):
            m.fetch_batch_analysis([it],cost_state=state)
            fresh=dict(jc=it["jc"],ai_history=[dict(accepted=dict(side="HOME"))])
            data,status=m.fetch_batch_analysis([fresh],cost_state=state)
        self.assertIn("早盘复用1场",status)
        self.assertNotIn("_strategies",data)
        self.assertNotIn("cross_review",fresh)
        self.assertEqual(post.call_count,2)

    def test_early_invalidation(self):
        it=self.game()
        b=dict(key="a",had=[1,2,3])
        sig=ai_cost.signature(it,b)
        row=dict(at=time.time(),signature=sig,value=dict(text="主胜",primary_1x2="HOME"))
        def hit(game,brief):
            state={"analysis":{ai_cost.identity(it["jc"]):row}}
            return ai_cost.split([game],[brief],state,[],lambda x:dict(side="HOME"),m.audit.unpack)[2]
        self.assertTrue(hit(it,b))
        self.assertFalse(hit(it,dict(b,had=[2,2,3])))
        self.assertFalse(hit(dict(it,anomalies=["变化"]),b))
        self.assertFalse(hit(dict(jc=dict(it["jc"],phase="临场")),b))
        row["at"]-=1801
        self.assertFalse(hit(it,b))

    @patch("requests.post")
    def test_injury_cache(self,post):
        j=self.game()["jc"]
        state={"injuries":{ai_cost.identity(j):dict(at=time.time(),phase="早盘",
               note="伤停引文 example.org（内容未独立核实）")}}
        self.assertTrue(ai_cost.injuries(Channels(),[j],state)[1])
        post.assert_not_called()
        j["phase"]="临场"
        post.return_value=exhausted()
        self.assertFalse(ai_cost.injuries(Channels(),[j],state)[1])
        post.assert_called_once()

    @patch("requests.post")
    def test_opt_in_before_other_max(self,post):
        post.side_effect=[exhausted(),reply("ok")]
        with patch.dict("os.environ",{"QWEN_MODEL":"qwen3.8-max","QWEN_REVIEW_MODEL":"qwen4-max","AI_QWEN_PLUS_FALLBACK":"true"}):
            c=Channels()
            self.assertEqual(c.ask("a",["QWEN"],c.deadline,system="review")[1],"QWEN/qwen3.7-plus")
        self.assertEqual(post.call_count,2)

    @patch("requests.post")
    def test_retry_charged_and_capped(self,post):
        with patch.dict("os.environ",{"AI_MAX_CALLS":"1"}):
            c=Channels()
        post.return_value=reply(dict(usage=dict(prompt_tokens=7,completion_tokens=3),choices=[]))
        c.ask("a",["QWEN","DEEPSEEK"],c.deadline,system="review")
        self.assertEqual(c.meter.tokens,10)
        post.assert_called_once()

    @patch("requests.post")
    def test_injury_cache_round_trip(self,post):
        j=self.game()["jc"]
        j.pop("web_injury_status")
        state={}
        search=reply(dict(output=dict(search_info=dict(search_results=[dict(index=1,url="https://example.org/news")]),
             choices=[dict(finish_reason="stop",message=dict(content=[dict(text="[1] 伤停信息[ref_1]")]))])))
        post.side_effect=[search,reply('{"a":{"text":"观察"}}'),reply('{"a":{"text":"观察"}}')]
        with patch.object(m,"_build_match_brief",return_value=dict(key="a")):
            m.fetch_batch_analysis([dict(jc=dict(j))],cost_state=state)
            self.assertNotIn("/news",json.dumps(state))
            _,status=m.fetch_batch_analysis([dict(jc=dict(j))],cost_state=state)
        self.assertIn("伤停引用缓存1场",status)
        self.assertEqual(post.call_count,3)
