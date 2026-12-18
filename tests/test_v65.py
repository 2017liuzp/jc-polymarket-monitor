import copy
import unittest
from datetime import datetime, timezone

from anchor_tracks import track
import jc_polymarket_monitor as m

T = 1800000000


class Parallel(unittest.TestCase):
    def setUp(self):
        stamp = datetime.fromtimestamp(T, timezone.utc).isoformat()
        self.j = dict(event_id="002", kickoff_ts=T+9000, euro_pin=[2,3,4],
                      euro=[2,3,4], pin_feed="A", euro_feed="A",
                      pin_updated=stamp, euro_updated=stamp,
                      bfindex=dict(sides=[dict(key=k, price=p) for k,p in
                                         zip(("away","home","draw"),(4,2,3))]))
        self.pm = dict(by_side={k:dict(prob=p, vol=2000)
                               for k,p in zip(("home","draw","away"),(46,31,23))})
        self.old, _ = track(self.j, self.pm, None, T)

    def test_switch(self):
        self.assertEqual(len(self.old["feeds"]),4)
        self.j["pin_feed"] = "B"
        self.j["bfindex"]["sides"][1]["price"] = 4
        self.pm["by_side"]["home"]["prob"] = 48
        before = copy.deepcopy((self.j,self.pm,self.old))
        _, msg = track(self.j,self.pm,self.old,T+60)
        self.assertEqual(before,(self.j,self.pm,self.old))
        self.assertIn("同源建档 · 平博（B）", msg)
        self.assertIn("-16.2 / +9.2 / +6.9", msg)
        self.assertIn("+2.0 / +0.0 / +0.0", msg)
        self.assertIn("综合欧赔（A） 较", msg)

    def test_gap(self):
        self.pm["by_side"]["draw"]["vol"] = 1999
        state, msg = track(dict(self.j,euro_pin=None,raw_pin=[2,3,4]),self.pm,self.old,T+60)
        self.assertNotIn("PM支持率 较",msg)
        self.assertNotIn("平博",msg)
        self.assertEqual(state["feeds"]["PM支持率"]["time"],T)
        _, msg = track(self.j,None,state,T+120)
        self.assertIn("平博（A） 较",msg)

    def test_stale_and_reset(self):
        _, msg = track(self.j,None,self.old,T+3600)
        self.assertNotIn("平博",msg)
        for kwargs in (dict(event_id="003"),dict(kickoff_ts=T+9500)):
            _, msg = track(dict(self.j,**kwargs),self.pm,self.old,T+60)
            self.assertNotIn("较",msg)

    def test_html(self):
        hist = [dict(anchor_source=s,anchor_feed="A",pin_probs=[44,30,26],bf_vol=v)
                for s,v in zip(("Betfair","Pinnacle"),(20000,50000))]
        old = m._build_ai_evolution_html(hist,{},None)
        new = m._build_ai_evolution_html(hist,{},None,"必发 <A>")
        self.assertEqual(old.split("价格锚不可比")[0],new.split("主锚切换")[0])
        self.assertIn("必发总成交",new)
        self.assertIn("&lt;A&gt;",new)
