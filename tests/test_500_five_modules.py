import unittest
from datetime import datetime, timezone, timedelta

import jc_polymarket_monitor as m

BJ_TZ = timezone(timedelta(hours=8))

EVERTON_MANCITY_YAZHI = """
<table>
<tr xls="row"><td><a>威***</a><span>主</span></td>
  <td><table class="pl_table_data"><tr><td>0.800↓</td><td>受一球降</td><td>0.910↑</td></tr></table></td>
  <td>12-30 04:15</td>
  <td><table class="pl_table_data"><tr><td>0.910</td><td>受半球/一球</td><td>0.800</td></tr></table></td></tr>
<tr xls="row"><td><a>*门</a><span>主</span></td>
  <td><table class="pl_table_data"><tr><td>0.890↓</td><td>受一球降</td><td>0.950↑</td></tr></table></td>
  <td>12-30 04:04</td>
  <td><table class="pl_table_data"><tr><td>1.020</td><td>受半球/一球</td><td>0.820</td></tr></table></td></tr>
<tr xls="row"><td><a>立*</a><span>主</span></td>
  <td><table class="pl_table_data"><tr><td>1.250↑</td><td>受半球</td><td>0.570↓</td></tr></table></td>
  <td>12-29 22:58</td>
  <td><table class="pl_table_data"><tr><td>1.200</td><td>受半球</td><td>0.600</td></tr></table></td></tr>
<tr xls="row"><td><a>B*****</a><span>主</span></td>
  <td><table class="pl_table_data"><tr><td>0.900↓</td><td>受一球降</td><td>0.950↑</td></tr></table></td>
  <td>12-30 04:15</td>
  <td><table class="pl_table_data"><tr><td>1.050</td><td>受半球/一球</td><td>0.800</td></tr></table></td></tr>
<tr xls="row"><td><a>I*********</a><span>主</span></td>
  <td><table class="pl_table_data"><tr><td>0.800↑</td><td>受一球</td><td>0.950↓</td></tr></table></td>
  <td>12-30 03:49</td>
  <td><table class="pl_table_data"><tr><td>0.670</td><td>受一球</td><td>1.100</td></tr></table></td></tr>
<tr xls="row"><td><a>*冠</a><span>主</span></td>
  <td><table class="pl_table_data"><tr><td>0.910↓</td><td>受一球降</td><td>0.980↑</td></tr></table></td>
  <td>12-30 04:15</td>
  <td><table class="pl_table_data"><tr><td>0.990</td><td>受半球/一球</td><td>0.890</td></tr></table></td></tr>
<tr xls="row"><td><a>易**</a><span>主</span></td>
  <td><table class="pl_table_data"><tr><td>0.930↓</td><td>受一球降</td><td>0.980↑</td></tr></table></td>
  <td>12-30 04:15</td>
  <td><table class="pl_table_data"><tr><td>1.010</td><td>受半球/一球</td><td>0.830</td></tr></table></td></tr>
<tr xls="row"><td><a>伟*</a><span>主</span></td>
  <td><table class="pl_table_data"><tr><td>0.890↓</td><td>受一球降</td><td>0.900↑</td></tr></table></td>
  <td>12-30 04:10</td>
  <td><table class="pl_table_data"><tr><td>0.990</td><td>受半球/一球</td><td>0.810</td></tr></table></td></tr>
<tr xls="row"><td><a>P********</a><span>主</span></td>
  <td><table class="pl_table_data"><tr><td>0.900↓</td><td>受一球降</td><td>1.000↑</td></tr></table></td>
  <td>12-30 04:15</td>
  <td><table class="pl_table_data"><tr><td>0.970</td><td>受半球/一球</td><td>0.850</td></tr></table></td></tr>
</table>
"""

DAXIAO_MULTI = """
<table>
<tr xls="row"><td><a title="Pinnacle平博">平*</a></td>
  <td><table class="pl_table_data"><tr><td>0.98↑</td><td>3</td><td>0.90↓</td></tr></table></td>
  <td><table class="pl_table_data"><tr><td>0.86</td><td>2.5/3</td><td>1.00</td></tr></table></td></tr>
<tr xls="row"><td><a title="皇冠">*冠</a></td>
  <td><table class="pl_table_data"><tr><td>1.00↑</td><td>3</td><td>0.88↓</td></tr></table></td>
  <td><table class="pl_table_data"><tr><td>0.88</td><td>2.5/3</td><td>0.98</td></tr></table></td></tr>
<tr xls="row"><td><a title="Bet365">B*****</a></td>
  <td><table class="pl_table_data"><tr><td>0.95</td><td>3</td><td>0.91</td></tr></table></td>
  <td><table class="pl_table_data"><tr><td>0.85</td><td>2.5/3</td><td>0.99</td></tr></table></td></tr>
</table>
"""

OUZHI_STACKED = """
<div><table><tr><th>初始</th><th>即时</th></tr></table></div>
<table>
<tr xls="row" ttl="zy"><td><a title="Pinnacle平博">平博</a></td>
  <td><table class="pl_table_data">
    <tr><td>4.80</td><td>4.10</td><td>1.65</td></tr>
    <tr><td>5.02↑</td><td>4.23↑</td><td>1.68↑</td></tr>
  </table></td>
  <td><table class="pl_table_data">
    <tr><td>0.94</td><td>0.95</td><td>0.96</td></tr>
    <tr><td>0.96</td><td>0.97</td><td>1.03</td></tr>
  </table></td></tr>
<tr xls="row" ttl="zy"><td><a title="皇冠">皇冠</a></td>
  <td><table class="pl_table_data">
    <tr><td>4.75</td><td>4.00</td><td>1.64</td></tr>
    <tr><td>5.10↑</td><td>4.15↑</td><td>1.69↑</td></tr>
  </table></td>
  <td><table class="pl_table_data">
    <tr><td>0.93</td><td>0.94</td><td>0.95</td></tr>
    <tr><td>0.95</td><td>0.96</td><td>1.00</td></tr>
  </table></td></tr>
<tr xls="row" ttl="zy"><td><a title="Bet365">Bet365</a></td>
  <td><table class="pl_table_data">
    <tr><td>4.90</td><td>4.10</td><td>1.62</td></tr>
    <tr><td>5.00</td><td>4.20</td><td>1.67↑</td></tr>
  </table></td></tr>
</table>
"""

OUZHI_SIDE_BY_SIDE = """
<div><table><tr><th>即时欧赔</th><th>初始欧赔</th></tr></table></div>
<table>
<tr xls="row"><td><a title="Pinnacle平博">P********</a></td>
  <td><table class="pl_table_data"><tr><td>2.10↓</td><td>3.40</td><td>3.60↑</td></tr></table></td>
  <td><table class="pl_table_data"><tr><td>2.25</td><td>3.35</td><td>3.25</td></tr></table></td></tr>
<tr xls="row"><td><a title="威廉希尔">威***</a></td>
  <td><table class="pl_table_data"><tr><td>2.08↓</td><td>3.30</td><td>3.50↑</td></tr></table></td>
  <td><table class="pl_table_data"><tr><td>2.20</td><td>3.30</td><td>3.20</td></tr></table></td></tr>
</table>
"""

SHUJU_HTML = """
<html><body>
<div>埃弗顿 [14]</div>
<div>总成绩 18赛 4胜 6平 8负 进18球 失25球 18分</div>
<div>曼城 [2]</div>
<div>总成绩 18赛 12胜 3平 3负 进39球 失17球 39分</div>
<p>双方近6次交战，埃弗顿0胜2平4负，进4球，失13球，大球4次，小球2次。</p>
<p>近10场战绩3胜4平3负，进11球失10球，赢盘60%</p>
<p>近10场战绩7胜2平1负，进24球失9球，赢盘50%</p>
<div><h3>未来三场</h3>
  <tr><td>英超</td><td>2027-01-02</td><td>曼城 vs 切尔西</td></tr>
</div>
</body></html>
"""


class TestFiveHundredFiveModules(unittest.TestCase):
    def test_everton_mancity_asian_consensus_high_water_trap(self):
        parsed = m.parse_500_asian_html(EVERTON_MANCITY_YAZHI)
        self.assertIsNotNone(parsed)
        # Pinnacle masked P******** should be picked first
        self.assertEqual(parsed["company"], "平博")
        self.assertEqual(parsed["line"], 1.0)
        cons = parsed["consensus"]
        self.assertIsNotNone(cons)
        self.assertEqual(cons["fav_side"], "AWAY")
        self.assertEqual(cons["modal_open_line"], 0.75)
        self.assertEqual(cons["modal_live_line"], 1.0)
        self.assertGreaterEqual(cons["deepen_cnt"], 6)
        # Lagging Ladbrokes (0.570 on 受半球) must NOT drag down Asian core fav_water
        self.assertGreaterEqual(cons["fav_water"], 0.95)
        self.assertIn("集体升盘配高水", cons["signal"])
        self.assertIn("主流", parsed["consensus_text"])

    def test_totals_consensus_up_high_water(self):
        parsed = m.parse_500_total_html(DAXIAO_MULTI)
        self.assertIsNotNone(parsed)
        self.assertEqual(parsed["company"], "平博")
        cons = parsed["consensus"]
        self.assertEqual(cons["modal_open_line"], 2.75)
        self.assertEqual(cons["modal_live_line"], 3.0)
        self.assertEqual(cons["up_cnt"], 3)
        self.assertGreaterEqual(cons["over_water"], 0.96)
        self.assertIn("诱大", cons["signal"])

    def test_diagnose_500_euro_asian(self):
        # Everton vs Man City: 1.68 away odds vs -1.0 @ 0.97 water -> 盘硬水虚
        ah_parsed = m.parse_500_asian_html(EVERTON_MANCITY_YAZHI)
        diag_hard = m.diagnose_500_euro_asian({"euro_pin": [5.02, 4.23, 1.68], "ah_500": ah_parsed})
        self.assertEqual(diag_hard["status"], "盘硬水虚(欧亚倒挂)")
        self.assertEqual(diag_hard["fav_side"], "AWAY")

        # Soft line: 1.52 away odds (~63% -> -1.0) yet AH only -0.75 @ 0.95 water -> 亚盘开浅
        diag_soft = m.diagnose_500_euro_asian({
            "euro_pin": [5.80, 4.30, 1.52],
            "ah_500": {"line": 0.75, "home": 1.93, "away": 1.95},
        })
        self.assertEqual(diag_soft["status"], "亚盘开浅(开软防冷)")

        # Aligned line: 1.75 away odds (~55% -> -0.75) and AH -0.75 @ 0.90 water -> 欧亚吻合
        diag_ok = m.diagnose_500_euro_asian({
            "euro_pin": [4.80, 3.80, 1.75],
            "ah_500": {"line": 0.75, "home": 1.96, "away": 1.90},
        })
        self.assertEqual(diag_ok["status"], "欧亚吻合")

    def test_parse_500_ouzhi_stacked_and_side_by_side(self):
        stacked = m.parse_500_ouzhi_html(OUZHI_STACKED)
        self.assertIsNotNone(stacked)
        self.assertEqual(stacked["n_books"], 3)
        self.assertEqual(stacked["pin_live"], [5.02, 4.23, 1.68])
        self.assertEqual(stacked["fav_idx"], 2)
        self.assertEqual(stacked["fav_rise_cnt"], 3)
        self.assertTrue(stacked["kelly_warn"])
        self.assertIn("平博", stacked["key_books"])
        self.assertIn("初4.80/4.10/1.65→即5.02/4.23/1.68", stacked["key_books"]["平博"])

        sbs = m.parse_500_ouzhi_html(OUZHI_SIDE_BY_SIDE)
        self.assertIsNotNone(sbs)
        self.assertEqual(sbs["n_books"], 2)
        self.assertEqual(sbs["fav_idx"], 0)
        self.assertEqual(sbs["fav_drop_cnt"], 2)
        self.assertEqual(sbs["pin_live"], [2.10, 3.40, 3.60])

    def test_parse_500_shuju_html(self):
        ko = datetime(2026, 12, 30, 4, 15, tzinfo=BJ_TZ).timestamp()
        parsed = m.parse_500_shuju_html(SHUJU_HTML, home="埃弗顿", away="曼城", kickoff_ts=ko)
        self.assertIsNotNone(parsed)
        self.assertIn("主排名14", parsed["standings"])
        self.assertIn("客排名2", parsed["standings"])
        self.assertIn("双方近6次交战", parsed["h2h"])
        self.assertIn("赢盘60%", parsed["recent"])
        self.assertIn("密集赛程预警: 3天后", parsed["future"])

    def test_build_match_brief_exposes_five_modules(self):
        ah = m.parse_500_asian_html(EVERTON_MANCITY_YAZHI)
        ou = m.parse_500_total_html(DAXIAO_MULTI)
        oz = m.parse_500_ouzhi_html(OUZHI_STACKED)
        sj = m.parse_500_shuju_html(SHUJU_HTML, home="埃弗顿", away="曼城")
        jc = {
            "key": "k1", "match_num": "周二014", "league": "英超", "home": "埃弗顿", "away": "曼城",
            "phase": "临场", "hours_left": 1.0, "had": [5.05, 4.30, 1.41], "hhad": [2.25, 3.55, 2.40],
            "goal_line": "+1", "euro": [5.00, 4.20, 1.67], "euro_pin": [5.02, 4.23, 1.68],
            "kelly_var": None, "bf_back": None, "bf_lay": None, "asian": "",
            "ah_500": ah, "ou_500": ou, "ouzhi_500": oz, "shuju_500": sj,
        }
        jc["euro_ah_500"] = m.diagnose_500_euro_asian(jc)
        it = {
            "jc": jc, "pm": None, "init": {}, "prev": {},
            "cross_data": {}, "signal_tags": [], "anomalies": [], "bf_top": [], "quant": None,
        }
        brief = m._build_match_brief(it)
        self.assertIn("集体升盘配高水", brief["asian_500"])
        self.assertIn("诱大", brief["totals_500"])
        self.assertIsInstance(brief["ouzhi_500"], dict)
        self.assertIn("欧亚倒挂预警", brief["euro_ah_500"])
        self.assertIn("双方近6次交战", brief["fundamentals_500"])

    def test_compute_500_changes_and_anomaly_alert(self):
        prev_d = {
            "ah_500": {"consensus": {"modal_live_line": -0.5, "fav_water": 0.86}},
            "ou_500": {"consensus": {"modal_live_line": 2.5, "over_water": 0.90}},
            "ouzhi_500": {"live_avg": [1.85, 3.66, 3.70], "fav_idx": 0},
        }
        jc = {
            "had": None, "hhad": None, "kelly_var": None, "pin_factor": None,
            "ah_500": {"consensus": {"modal_live_line": -0.75, "fav_water": 0.96}},
            "ou_500": {"consensus": {"modal_live_line": 2.75, "over_water": 0.97}},
            "ouzhi_500": {"live_avg": [1.78, 3.72, 3.85], "fav_idx": 0},
            "euro_ah_500": {"status": "盘硬水虚(欧亚倒挂)"},
        }
        chg = m.compute_500_changes(jc, prev_d, prev_d)
        self.assertIsNotNone(chg)
        self.assertIn("较上轮:", chg["summary"])
        self.assertIn("500亚盘较上轮变盘-0.25", chg["alerts"])
        self.assertIn("500欧指较上轮主胜-0.07", chg["alerts"])
        jc["changes_500"] = chg
        anomalies = m.detect_anomalies(jc, prev_d, prev_d, None, False)
        self.assertIn("500亚盘较上轮变盘-0.25", anomalies)
        self.assertIn("盘硬水虚(欧亚倒挂)", anomalies)


if __name__ == "__main__":
    unittest.main()
