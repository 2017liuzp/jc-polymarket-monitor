import unittest
from test_v58 import sample
import market_audit_v62 as a


class MailLayout(unittest.TestCase):
    def test_appendix(self):
        it=sample(1)
        it["jc"].update(phase="临场",home="<Team>")
        it["review_trace"]=dict(author="A",reviewer="<B>",draft="HOME",confirmed=True,edited=False)
        it["market_audit"]=a.audit_item(it,{})
        html=a.appendix_html([it],[it])
        self.assertEqual(html.count("<td "),6)
        self.assertEqual(html.count('colspan="3"'),2)
        self.assertIn("临场单项已估值 3/6",html)
        self.assertIn("缺基本面比分参数",html)
        self.assertIn("&lt;Team&gt;",html)
        self.assertIn("&lt;B&gt;",html)
        self.assertLess(html.index("</table>"),html.index("明确确认"))

    def test_early_and_empty(self):
        self.assertEqual(a.appendix_html([],[]),"")
        it=sample(1)
        it["jc"]["phase"]="早盘"
        it["market_audit"]=a.audit_item(it,{})
        html=a.appendix_html([it],[])
        self.assertIn("早盘观察",html)
        self.assertNotIn("临场单项",html)
        self.assertIn("无完整复核记录",html)
