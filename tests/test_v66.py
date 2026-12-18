import copy
import json
import unittest
from datetime import datetime, timezone

import anchor_tracks as a
import test_v65 as base


class Windows(unittest.TestCase):
    def setUp(self):
        fx = base.Parallel()
        fx.setUp()
        self.j, self.pm, self.old = fx.j, fx.pm, fx.old
        for row in self.old["feeds"].values():
            row.pop("history", None)

    def run_at(self, minutes, previous):
        now = base.T + minutes * 60
        stamp = datetime.fromtimestamp(now, timezone.utc).isoformat()
        return a.track(dict(self.j, pin_updated=stamp, euro_updated=stamp),
                       self.pm, json.loads(json.dumps(previous)), now)

    def test_upgrade_and_three_intervals(self):
        state = self.old
        for t, price in [(30,1.9),(45,1.8),(60,1.7)]:
            self.j["euro_pin"] = self.j["euro"] = [price,3,4]
            state, msg = self.run_at(t,state)
        for w in a.WINDOWS:
            self.assertIn(f"{w}分钟 · 主胜同向增强 2/4路",msg)
        self.assertIn("主胜连续三段上升", msg)
        self.assertIn("PM 持平",msg)

    def test_tolerance(self):
        for minutes in (12,18):
            self.assertIn("15分钟 · 4路",self.run_at(minutes,self.old)[1])
        for minutes in (11,19):
            self.assertIn("暂无同源样本",self.run_at(minutes,self.old)[1])

    def test_switch_and_thin(self):
        self.j["pin_feed"] = "B"
        self.pm["by_side"]["home"]["vol"] = 100
        _, msg = self.run_at(15,self.old)
        self.assertIn("15分钟 · 2路",msg)
        self.assertNotIn("平博",msg.split("多价格锚联合研判")[1])
        self.assertNotIn("PM",msg.split("多价格锚联合研判")[1])

    def test_no_duplicate_betfair(self):
        changes = {"必发（BFindex）":[3,-1,-2],"必发（B）":[3,-1,-2]}
        self.assertIn("仅1路",a._joint(changes))
        changes["PM支持率"] = [-2,1,1]
        self.assertIn("主胜分歧",a._joint(changes))
        self.assertEqual("",a._trend(dict.fromkeys(a.WINDOWS,changes)))

    def test_bounded_and_resets(self):
        state = copy.deepcopy(self.old)
        for t in range(1,90):
            state, msg = self.run_at(t,state)
        self.assertLessEqual(len(state["feeds"]["PM支持率"]["history"]),63)
        self.j["kickoff_ts"] += 600
        self.assertIn("暂无同源样本",self.run_at(90,state)[1])

    def test_nearest_and_sign(self):
        hist = [dict(time=100,values=[30,30,40]),dict(time=180,values=[40,30,30])]
        self.assertEqual(a._compare(hist,[42,29,29],170),[2,-1,-1])
        self.assertIsNone(a._compare(hist,[42,29,29],400))
