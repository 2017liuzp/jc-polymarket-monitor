import json
import os
import time
import unittest
from pathlib import Path
from unittest.mock import patch
from datetime import datetime, timezone
import test_collector
from collector import refresh as r
from ai_channels import Channels
import backup_odds
from jc_polymarket_monitor import review_reason


class Refresh(unittest.TestCase):
    def setUp(self):
        test_collector.Collector.setUp(self)
        self.addCleanup(os.chdir, Path.cwd())
        os.chdir(self.path)
        r.git("init","--bare","-b","main","central")
        r.git("clone","central","runner")
        os.chdir("runner")
        r.git("-c","user.name=test","-c","user.email=test@example.org","commit","--allow-empty","-m","init")
        r.git("push","origin","main")
        r.git("clone","../central","../ecs")
        self.env = self.path/"env"
        env = patch.dict(os.environ,GITHUB_RUN_ID="101",GITHUB_RUN_ATTEMPT="1",GITHUB_ENV=str(self.env))
        env.start()
        self.addCleanup(env.stop)
        clock = patch.object(r,"time")
        clock.start().time.return_value = self.now
        self.addCleanup(clock.stop)

    def cycle(self, ok):
        def poll(_):
            os.chdir(self.path/"ecs")
            try:
                self.assertIsNone(r.pending(self.now+721))
                request = r.pending(self.now)
                self.assertIsNotNone(request)
                r.respond(request,self.path if ok else None,"paused")
                self.assertIsNone(r.pending(self.now))
            finally:
                os.chdir(self.path/"runner")
        with patch.object(r.time,"sleep",side_effect=poll):
            r.request_refresh()

    def test_roundtrip(self):
        self.cycle(True)
        head = r.git("rev-parse","HEAD")
        for m,path in r.FILES.items():
            self.assertEqual(Path(path).read_bytes(),(self.path/(m+".csv")).read_bytes())
        self.cycle(True)
        self.assertEqual(head,r.git("rev-parse","HEAD"))
        self.assertEqual(self.env.read_text().count("BF45_CAPTURED="),2)
        self.assertFalse(r.remote(r.PREFIX+"*"))

    def test_timeout(self):
        r.time.time.side_effect = [self.now, self.now+721]
        with self.assertRaisesRegex(SystemExit,"未收到"):
            r.request_refresh()
        self.assertFalse(self.env.exists())
        self.assertFalse(r.remote(r.PREFIX+"*"))

    def test_paused(self):
        with self.assertRaisesRegex(SystemExit,"暂停"):
            self.cycle(False)
        self.assertFalse(self.env.exists())
        self.assertFalse(r.remote(r.PREFIX+"*"))


class Analysis(unittest.TestCase):
    def test_change(self):
        draft = dict(text="A",primary_1x2="HOME",confidence=3)
        self.assertEqual(review_reason(draft,draft),"")
        self.assertEqual(review_reason(draft,dict(draft,text="B")),"仅文字变化")
        self.assertEqual(review_reason(draft,dict(draft,confidence=2)),"评级或风险变化")
        self.assertEqual(review_reason(draft,dict(draft,primary_1x2="DRAW")),"方向变化")

    @patch.dict(os.environ,{"DASHSCOPE_API_KEY":"fake","QWEN_REVIEW_MODEL":"qwen4-max"},clear=True)
    def test_review_fallback(self):
        client = Channels()
        def reply(raw):
            return {"choices":[dict(finish_reason="stop",message=dict(content=raw))]},""
        valid = reply('{"ok":true}')
        with patch.object(client,"post",side_effect=[reply("{"),valid,valid]) as post:
            for _ in range(2):
                self.assertTrue(client.ask("json",["QWEN"],time.time()+90,"review",json.loads)[0])
            models = [c.args[2]["model"] for c in post.call_args_list]
            self.assertNotEqual(models[0],models[1])
            self.assertEqual(models[1],models[2])

    def test_prices(self):
        now = int(time.time())
        def book(i):
            values = [dict(value=k,odd=i+2) for k in ("Home","Draw","Away")]
            return dict(id=i,name=str(i),bets=[dict(id=1,name="Match Winner",values=values)])
        row = dict(fixture=dict(id=12),update=datetime.fromtimestamp(now,timezone.utc).isoformat(),
                   bookmakers=[book(i) for i in (1,2,3,3)])
        self.assertEqual(backup_odds.quotes([row],12,now),(None,[4,4,4]))
        self.assertEqual(backup_odds.quotes([row],12,now+10801),(None,None))
        row["bookmakers"].pop(0)
        self.assertEqual(backup_odds.quotes([row],12,now),(None,None))
        self.assertIn("套餐",backup_odds.diagnose({"plan":"season"},200))
        self.assertIn("额度",backup_odds.diagnose({"quota":"limit"},200))
