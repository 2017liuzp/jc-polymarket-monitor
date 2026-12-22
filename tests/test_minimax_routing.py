import json
import unittest
from unittest.mock import patch
from test_v42 import reply
import ai_cost
from ai_channels import Channels
import jc_polymarket_monitor as m


def exhausted():
    return reply({"error": {"code": "AllocationQuota.FreeTierOnly"}}, 403)


@patch.dict("os.environ", {"DEEPSEEK_API_KEY": "d", "DASHSCOPE_API_KEY": "q"}, clear=True)
class MiniMaxRoutingTests(unittest.TestCase):
    def test_default_order_and_review_order(self):
        c = Channels()
        self.assertEqual(c.order, ["DEEPSEEK", "MINIMAX", "QWEN"])
        self.assertEqual(c.routes["MINIMAX"][2], "MiniMax-M2.5")
        self.assertEqual(c.routes["QWEN"][2], "qwen3.7-plus")
        self.assertEqual(c.review_order(c.order), ["MINIMAX", "QWEN", "DEEPSEEK"])

    def test_review_order_when_minimax_is_primary(self):
        with patch.dict("os.environ", {"AI_PRIMARY": "MINIMAX"}):
            c = Channels()
        self.assertEqual(c.order, ["MINIMAX", "DEEPSEEK", "QWEN"])
        self.assertEqual(c.review_order(c.order), ["QWEN", "DEEPSEEK", "MINIMAX"])

    def test_disable_minimax_flag(self):
        with patch.dict("os.environ", {"AI_ENABLE_MINIMAX": "false"}):
            c = Channels()
        self.assertNotIn("MINIMAX", c.routes)
        self.assertEqual(c.order, ["DEEPSEEK", "QWEN"])
        self.assertEqual(c.review_order(c.order), ["QWEN", "DEEPSEEK"])

    @patch("requests.post")
    def test_minimax_payload_and_think_strip(self, post):
        post.return_value = reply('<think>internal reasoning</think>\n{"revised_verdicts":{},"revised_strategies":{}}')
        c = Channels()
        val, label, err = c.ask("review", ["MINIMAX"], c.deadline, system="critic", parser=json.loads)
        self.assertEqual(err, "")
        self.assertEqual(label, "MINIMAX/MiniMax-M2.5")
        self.assertEqual(val, {"revised_verdicts": {}, "revised_strategies": {}})
        body = post.call_args.kwargs["json"]
        self.assertEqual(body["model"], "MiniMax-M2.5")
        self.assertNotIn("enable_thinking", body)
        self.assertNotIn("temperature", body)
        self.assertNotIn("response_format", body)
        self.assertIn("/compatible-mode/v1/chat/completions", post.call_args.args[0])

    @patch("requests.post")
    def test_minimax_quota_exhausted_falls_back_to_qwen37_plus_for_cross_review(self, post):
        draft = {"a": {"text": "【评级与倾向】主胜", "primary_1x2": "HOME"}}
        ok_review = {"revised_verdicts": {}, "revised_strategies": {}}
        post.side_effect = [reply(json.dumps(draft)), exhausted(), reply(json.dumps(ok_review))]
        item = {"jc": {"key": "a", "match_num": "001", "web_injury_status": "known"}}
        with patch.object(m, "_build_match_brief", return_value={"key": "a", "signal_tags": ["x"]}):
            _, status = m.fetch_batch_analysis([item])
        self.assertEqual([call.kwargs["json"]["model"] for call in post.call_args_list],
                         ["deepseek-v4-pro", "MiniMax-M2.5", "qwen3.7-plus"])
        self.assertTrue(item["cross_review"])
        self.assertIn("跨通道复核方向一致1/1场", status)

    def test_minimax_cost_rate(self):
        meter = ai_cost.Meter()
        meter.record({"usage": {"prompt_tokens": 100000, "completion_tokens": 10000}}, "MiniMax-M2.5", False)
        self.assertAlmostEqual(meter.estimated, 0.294)
        self.assertEqual(meter.unpriced, 0)

    @patch("requests.post")
    def test_injury_search_defaults_to_qwen37_plus(self, post):
        post.return_value = reply(dict(output=dict(
            search_info=dict(search_results=[dict(index=1, url="https://example.org/inj")]),
            choices=[dict(finish_reason="stop", message=dict(content=[dict(text="[1] 主力伤缺[ref_1]")]))])))
        group = [{}]
        summary = Channels().injuries(group)
        self.assertEqual(post.call_args.kwargs["json"]["model"], "qwen3.7-plus")
        self.assertIn("qwen3.7-plus", summary)
        self.assertIn("example.org/inj", group[0]["web_injury_note"])

    @patch("ai_channels.time.sleep")
    @patch("requests.post")
    def test_gemini_becomes_primary_and_falls_back_to_flash_on_429(self, post, sleep):
        post.side_effect = [reply({}, 429), reply('{"a":{"text":"主胜"}}'), reply('{"a":{"text":"主胜"}}')]
        with patch.dict("os.environ", {"GEMINI_API_KEY": "g", "DEEPSEEK_API_KEY": "d", "DASHSCOPE_API_KEY": "q"}, clear=True):
            c = Channels()
            self.assertEqual(c.order[0], "GEMINI")
            self.assertEqual(c.routes["GEMINI"][2], "gemini-3.1-pro-preview")
            self.assertEqual(c.review_order(c.order)[-1], "GEMINI")
            val, label, err = c.ask("analyze", c.order, c.deadline, parser=json.loads)
            # Second call within cooldown should skip gemini-3.1-pro-preview directly
            val2, label2, err2 = c.ask("review", ["GEMINI"], c.deadline, system="critic", parser=json.loads)
        self.assertEqual(err, "")
        self.assertEqual(err2, "")
        self.assertEqual(label, "GEMINI/gemini-3-flash-preview")
        self.assertEqual(label2, "GEMINI/gemini-3-flash-preview")
        self.assertEqual([call.kwargs["json"]["model"] for call in post.call_args_list],
                         ["gemini-3.1-pro-preview", "gemini-3-flash-preview", "gemini-3-flash-preview"])
        self.assertEqual(post.call_args_list[0].kwargs["json"]["reasoning_effort"], "medium")
        sleep.assert_called_once()

    def test_gemini_cost_rates(self):
        meter = ai_cost.Meter()
        meter.record({"usage": {"prompt_tokens": 10000, "completion_tokens": 2000}}, "gemini-3.1-pro-preview", False)
        meter.record({"usage": {"prompt_tokens": 10000, "completion_tokens": 1000}}, "gemini-3-flash-preview", False)
        self.assertEqual(meter.unpriced, 0)
        self.assertAlmostEqual(meter.estimated, (10000 * 14.4 + 2000 * 86.4 + 10000 * 3.6 + 1000 * 21.6) / 1e6)

    def test_dashscope_ws_workspace_id_accepted(self):
        with patch.dict("os.environ", {"DASHSCOPE_API_KEY": "q", "DASHSCOPE_WORKSPACE": "ws-ti6fn9pneexxu7ah"}, clear=True):
            c = Channels()
        self.assertIn("ws-ti6fn9pneexxu7ah.cn-beijing.maas.aliyuncs.com", c.routes["QWEN"][0])
        self.assertIn("ws-ti6fn9pneexxu7ah.cn-beijing.maas.aliyuncs.com", c.routes["MINIMAX"][0])

    @patch("ai_channels.time.sleep")
    @patch("requests.post")
    def test_qiniu_red_team_priority_and_flash_fallback(self, post, sleep):
        post.side_effect = [reply({}, 429), reply('{"revised_verdicts":{},"revised_strategies":{}}')]
        with patch.dict("os.environ", {"GEMINI_API_KEY": "g", "QINIU_API_KEY": "qn", "DASHSCOPE_API_KEY": "q"}, clear=True):
            c = Channels()
            self.assertEqual(c.order, ["GEMINI", "QINIU", "MINIMAX", "QWEN"])
            self.assertEqual(c.review_order(c.order), ["QINIU", "MINIMAX", "QWEN", "GEMINI"])
            self.assertEqual(c.routes["QINIU"][0], "https://api.qnaigc.com/v1")
            self.assertEqual(c.routes["QINIU"][2], "deepseek/deepseek-v4-pro-0813")
            val, label, err = c.ask("review", ["QINIU"], c.deadline, system="critic", parser=json.loads)
        self.assertEqual(err, "")
        self.assertEqual(label, "QINIU/deepseek/deepseek-v4.1-flash-1214")
        self.assertEqual(val, {"revised_verdicts": {}, "revised_strategies": {}})
        self.assertEqual([call.kwargs["json"]["model"] for call in post.call_args_list],
                         ["deepseek/deepseek-v4-pro-0813", "deepseek/deepseek-v4.1-flash-1214"])
        self.assertEqual(post.call_args_list[0].kwargs["json"].get("thinking"), {"type": "disabled"})
        self.assertEqual(post.call_args_list[1].kwargs["json"].get("thinking"), {"type": "disabled"})
        self.assertNotIn("response_format", post.call_args_list[0].kwargs["json"])
        self.assertEqual(post.call_args_list[1].kwargs["json"].get("response_format"), {"type": "json_object"})
        self.assertEqual(post.call_args_list[0].args[0], "https://api.qnaigc.com/v1/chat/completions")
        sleep.assert_called_once()

    def test_qiniu_cost_rates(self):
        meter = ai_cost.Meter()
        meter.record({"usage": {"prompt_tokens": 10000, "completion_tokens": 2000}}, "deepseek/deepseek-v4-pro-0813", False)
        meter.record({"usage": {"prompt_tokens": 10000, "completion_tokens": 2000}}, "deepseek/deepseek-v4.1-flash-1214", False)
        self.assertEqual(meter.unpriced, 0)
        self.assertAlmostEqual(meter.estimated, (10000 * 9 + 2000 * 27 + 10000 * 2 + 2000 * 6) / 1e6)
