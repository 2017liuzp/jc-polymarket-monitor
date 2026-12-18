import json
import unittest
import bfindex_csv_parser as bf


class Rolling(unittest.TestCase):
    def setUp(self):
        self.a=dict(market="亚盘",option="Perth 1.25",side="卖",amount=5247,
                    record_ts=9100,kickoff_ts=20000,price=1.56,home="悉尼",away="珀斯")

    def test_batches(self):
        a=self.a
        _,state,_=bf.recent_trade_window([a,a],{},9500)
        b=dict(a,amount=3276,option="Perth 1",record_ts=9800)
        rows,state,note=bf.recent_trade_window([b,b],json.loads(json.dumps(state)),10000)
        self.assertEqual(rows,[b,a])
        self.assertIn("含往批1笔",note)
        rows,state,note=bf.recent_trade_window([a,b],state,10100)
        self.assertEqual(rows,[b,a])
        self.assertNotIn("含往批",note)
        rows,state,note=bf.recent_trade_window([],state,12701)
        self.assertEqual(rows,[b])
        self.assertIn("仅往批",note)
        self.assertFalse(bf.recent_trade_window([],state,13401)[0])

    def test_buckets(self):
        a=self.a
        b=dict(a,side="买",amount=20,record_ts=8200)
        c=dict(a,side="中",amount=30,record_ts=6400)
        groups=dict(bf.trade_windows([a,a,b,c,dict(c,record_ts=6399),dict(a,market="大小"),
                                      dict(a,option="Perth 1"),dict(a,kickoff_ts=9999),
                                      dict(a,record_ts=10001)],10000))
        self.assertEqual(len(groups),3)
        self.assertEqual(groups["亚盘","Perth 1.25"],[[0,5247,0],[20,5247,0],[20,5247,30]])
        html=bf.window_html([dict(a,option="<x>")],10000)
        self.assertIn("&lt;x&gt;",html)
        self.assertIn("卖$5,247",html)
