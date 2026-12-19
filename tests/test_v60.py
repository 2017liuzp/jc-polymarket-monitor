from unittest import TestCase
from unittest.mock import Mock,patch
from datetime import datetime,timezone
import quality_v60 as q
import jc_polymarket_monitor as m
from modeling.monitor_adapter import build_quant_fallback_strategies as build

NOW = 1797594698


class Quality(TestCase):
    def test_lifecycle(self):
        state = None
        for level,reason,expected in [
                ("值得关注","主胜降水0.05","基线"),("值得关注","主胜降水0.07","持续"),
                ("重大异动","主胜降水0.09","升级"),("值得关注","主胜降水0.06","降级"),
                ("值得关注","客胜降水0.05","变更"),("普通波动","客胜降水0.03","解除"),
                ("","", ""), ("值得关注","大幅升水","新增")]:
            label,state = q.transition(state,level,[reason])
            self.assertEqual(label,expected)

    def test_citations(self):
        self.assertIn("未采信",q.citation("主力缺阵 http://bad.test"))
        self.assertEqual(q.citation("主力缺阵 https://club.test/a"),"伤停引文 club.test（内容未独立核实）")

    def test_citation_detail(self):
        self.assertIsNone(q.citation_detail("主力缺阵 http://bad.test"))
        self.assertIsNone(q.citation_detail("https://club.test/a"))
        d = q.citation_detail("主力<b>缺阵</b>\x07 [ref_1] https://club.test/a?x=1")
        self.assertEqual(d, dict(text="主力<b>缺阵</b>", url="https://club.test/a?x=1", host="club.test"))
        from modeling.monitor_adapter import build_quant_html
        html = build_quant_html({"probs": {"blended_1x2": {"home": 0.5, "draw": 0.3, "away": 0.2}}},
                                web_injury_note="伤停引文 club.test（内容未独立核实）", web_injury_detail=d)
        self.assertIn("主力&lt;b&gt;缺阵&lt;/b&gt;", html)
        self.assertIn("href='https://club.test/a?x=1'", html)
        self.assertNotIn("<b>缺阵", html)

    @patch("requests.get")
    def test_cooldown(self,get):
        get.side_effect = TimeoutError()
        q.extra_feed("",{},NOW)
        get.assert_not_called()
        get.side_effect = m.requests.Timeout("private")
        _,gate,note=q.extra_feed("fake",{},NOW)
        self.assertNotIn("private",note)
        q.extra_feed("fake",gate,NOW+120)
        get.assert_called_once()

    def test_consensus(self):
        rows=[dict(matchTime=NOW+8000,homeName="A",awayName="B",odds=[
            dict(changeTime=NOW-100,oddsDetail=[f"{i},book{i},1,1,1,2,3,4"]) for i in range(3)])]
        def match():
            return q.extra_consensus(rows,NOW+8000,{"a"},{"b"},str.lower,NOW)
        self.assertEqual(match()[0],[2,3,4])
        rows.append(rows[0])
        self.assertIsNone(match())
        rows.pop()
        rows[0]["odds"][0]["changeTime"]=NOW-3600
        self.assertIsNone(match())

    @patch.object(m,"ODDS_API_KEY","demo")
    @patch("time.time",return_value=NOW)
    @patch("requests.get")
    def test_migration(self,get,clock):
        get.return_value=Mock(status_code=200,headers={},json=lambda:[])
        games=[dict(league="德甲",kickoff_ts=NOW+27502),dict(league="意甲",kickoff_ts=NOW+20000)]
        cache=dict(remaining="487",leagues={"soccer_germany_bundesliga":dict(ts=NOW-200,events=[dict(euro=[2,3,4])])})
        m.fetch_odds_api_smart(games,cache)
        self.assertEqual([c.args[0].split("/")[-2] for c in get.call_args_list],
                         ["soccer_italy_serie_a","soccer_germany_bundesliga"])
        self.assertEqual(get.call_args.kwargs["params"]["markets"],"h2h")

    @patch.object(m,"ODDS_API_KEY","demo")
    @patch("time.time",return_value=NOW)
    @patch("requests.get")
    def test_exclude_stale_book(self,get,clock):
        books=[]
        for i in range(4):
            stamp=datetime.fromtimestamp(NOW-(4000 if i==3 else 60),timezone.utc).isoformat()
            outs=[dict(name=n,price=v if i<3 else 8) for n,v in zip(("A","Draw","B"),(2,3,4))]
            books.append(dict(key=str(i),last_update=stamp,markets=[dict(key="h2h",outcomes=outs)]))
        event=dict(home_team="A",away_team="B",bookmakers=books)
        get.return_value=Mock(status_code=200,headers={},json=lambda:[event])
        rows,_,_=m.fetch_odds_api_smart([dict(league="意甲",kickoff_ts=NOW+5000)],dict(remaining="487"))
        self.assertEqual(rows[0]["euro"],[2,3,4])
        self.assertTrue(m.backup_odds.current_quote(rows[0]["euro_updated"],NOW))

    def test_grade_report(self):
        row=dict(model_h=.5,model_d=.3,model_a=.2,result="主胜",_grade="A",
                 _ages={"euro":120},_valid=["euro"])
        report=q.quality_report([row,dict(row,model_d=1)])
        self.assertEqual(report["grades"]["A"]["n"],1)
        self.assertAlmostEqual(report["grades"]["A"]["brier"],.38)
        self.assertEqual(report["sources"]["euro@未知"]["median_age_min"],2)

    def test_fallback(self):
        item=dict(jc=dict(match_num="002",had=[1.8,3,4],euro=[1.9,3,4]),
                  quant=dict(evidence=dict(grade="A"),upset_alert=dict(score=1),
                             probs=dict(blended_1x2=dict(home=.6,draw=.2,away=.2))))
        self.assertIn("稳胆",build([item]))
        item["quant"]["evidence"]["grade"]="C"
        self.assertNotIn("稳胆",build([item]))
        item["quant"]["evidence"]["grade"]="A"
        item["jc"]["had"][0]=1.5
        self.assertNotIn("稳胆",build([item]))
