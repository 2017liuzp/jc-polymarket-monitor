import copy
import unittest
from pathlib import Path
import jc_polymarket_monitor as m

ENGINE = ("V6.8 DEEPSEEK/deepseek-v4-pro、QWEN/qwen4-max · QWEN + 红队风控复核通过"
          "（跨通道复核方向一致1/2场） · AI研判16/16场 · 千问Flash 伤停联网有引用4/16场"
          " · 本轮成功响应7次 · 已知82,149 Tokens · 已知标价估算¥0.7262（未扣赠额及折扣，按高峰价） · 不含搜索工具费")


class Header(unittest.TestCase):
    def test_16_games(self):
        games = []
        for i in range(16):
            jc = dict(euro_pin=[2,3,4] if i<9 else None, euro=[2,3,4] if i<9 else None,
                      raw_consensus=[2,3,4],bf_big_trades=i<13)
            pm = dict(by_side={k:dict(prob=33,vol=2500 if i<3 else 100) for k in m.market.SIDES})
            games.append(dict(jc=jc,pm=pm if i<14 else None))
        old=copy.deepcopy(games)
        trades={k:dict(recent=[{}]*n) for k,n in zip(("标盘","大小","亚盘"),(17,32,24))}
        html=m._mail_glance(games,16,16,15,14,14,trades,"本次重新采集 12-19 13:50",
                            "暂停补采 · iSports未配置 · 周六008报价明细",ENGINE)
        self.assertEqual(games,old)
        for token in ("16/16","15/16","14/16","13/16","平博缺有效报价7场","PM仅观察11场","PM未匹配2场",
                      "API-Football 受限","iSports 未配置","跨通道一致1/2","伤停引用4/16","82,149 Tokens",
                      "¥0.7262","不含搜索费","13:50","标盘17笔","大小32笔","亚盘24笔","DeepSeek + Qwen"):
            self.assertIn(token,html)
        self.assertEqual(html.count(">9/16<"),2)
        self.assertIn(">3/16<",html)
        self.assertNotIn("周六008",html)
        self.assertEqual(html.count("<td "),8)

    def test_missing_and_failed(self):
        s=m._mail_glance([dict(jc={},pm={"by_side":{}})],0,0,0,1,0,{},"500暂停",
                         "额度已用尽","复核失败，保留初判 · 用量不全1次，未定价0次")
        for label in ("PM缺项1场","复核失败","部分未计","500 暂停","The Odds API 额度用尽"):
            self.assertIn(label,s)
        self.assertNotIn("¥",s)
        self.assertNotIn("PM仅观察",s)

    def test_empty(self):
        self.assertEqual(m._mail_glance([],0,0,0,0,0,{},"","",""),"")

    def test_order(self):
        template=Path(m.__file__).read_text().split('    html = f"""')[-1].split('    subject =')[0]
        labels=["_mail_glance(","_mail_panel(combos_html)","join(cards)","market_audit.appendix_html",
                "系统运行与数据源明细","source_badges(","{odds_note}{pin_detail}","{ns_note}",
                "{jc_rate_note}","{bf_status}","{pm_detail}","{ai_mode}"]
        positions=[template.index(k) for k in labels]
        self.assertEqual(positions,sorted(positions))
