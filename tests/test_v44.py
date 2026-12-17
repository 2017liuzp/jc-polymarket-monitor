import json
import os
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import backup_odds as odds
import bfindex_csv_parser as bf
import jc_polymarket_monitor as m
from collector import watch, heartbeat


class Changes(unittest.TestCase):
    def test_window(self):
        one=dict(market='标盘',option='主胜',side='买',amount=5000,record_ts=100,price=2)
        two=dict(one,record_ts=200,price=3)
        rows, start=bf.annotate_big_trades_delta([one,one])
        self.assertEqual(len(rows),1)
        _, nxt=bf.annotate_big_trades_delta([two],start)
        self.assertIn('净买+\u00245.0k',nxt['delta_summary'])
        _, last=bf.annotate_big_trades_delta([one,dict(one,record_ts=90)],nxt)
        self.assertEqual(last['new_count'],0)
        self.assertFalse(last['delta_summary'])
        self.assertNotEqual(bf.big_trade_uid(one),bf.big_trade_uid(dict(one,price=3)))

    @patch.dict(os.environ,{'API_FOOTBALL_KEY':'test'},clear=True)
    @patch('requests.get')
    def test_exact_alias(self,get):
        ts=int(time.time())+4000
        game=dict(home='贝红星',away='特拉布宗',kickoff_ts=ts)
        row=dict(fixture=dict(id=52,timestamp=ts,status=dict(short='NS')),
                 teams=dict(home=dict(name='Crvena Zvezda'),away=dict(name='Trabzonspor')))
        get.return_value.status_code=200
        get.return_value.json.side_effect=[{'response':[row]},{'response':[]},{'response':[row,row]}]
        def run():
            return odds.supplement([game],lambda j:{},m._get_en_pair,m._norm_en_text)
        self.assertIn('2次请求',run())
        self.assertIn('未唯一匹配',run())
        self.assertNotIn('backup_pin',game)

    @patch.dict(os.environ,{'DASHSCOPE_API_KEY':'q','DEEPSEEK_API_KEY':'d'},clear=True)
    @patch('requests.post')
    def test_review(self,post):
        games=[dict(jc=dict(key=str(i),match_num=str(i),web_injury_status='known')) for i in range(5)]
        def reply(obj):
            return Mock(status_code=200,json=Mock(return_value={'choices':[dict(finish_reason='stop',
                        message={'content':json.dumps(obj)})]}))
        draft={str(i):dict(text='【评级与倾向】原判') for i in range(5)}
        draft['_strategies']={'稳胆':'空仓'}
        ok=reply(dict(revised_verdicts={},revised_strategies={}))
        post.side_effect=[reply(draft),reply(dict(revised_verdicts={'0':{'text':'【评级与倾向】改判'}},
                                                    revised_strategies={})),ok,ok]
        with patch.object(m,'_build_match_brief',side_effect=lambda it:dict(key=it['jc']['key'],signal_tags=['x'])):
            data,status=m.fetch_batch_analysis(games)
        self.assertEqual(post.call_count,4)
        self.assertIn('改判',data['0']['text'])
        self.assertIn('只审策略',post.call_args.kwargs['json']['messages'][1]['content'])

    def test_alert(self):
        state=dict(time=1000,incident=123,code='ok')
        self.assertIsNone(watch.incident(state,1001))
        self.assertEqual(watch.incident(state,6500)[0],'offline-1000')
        state['code']='failed'
        self.assertEqual(watch.incident(state,1050)[0],'failed-123')
        state['code']='paused'
        self.assertEqual(watch.incident(state,1050)[0],'paused-123')

    @patch.dict(os.environ,{'QQ_EMAIL':'example@example.com','QQ_AUTH_CODE':'dummy','NOTICE':'故障'},clear=True)
    @patch('smtplib.SMTP_SSL')
    def test_mail(self,smtp):
        with patch.object(Path,'write_text'),patch('builtins.open',unittest.mock.mock_open()):
            with patch('collector.watch.ssl.create_default_context'):
                watch.send()
        smtp.return_value.__enter__.return_value.send_message.assert_called_once()

    def test_branch(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)
            git=lambda *args:subprocess.check_output(['git',*args],cwd=d,stderr=subprocess.PIPE).decode().strip()
            git('init','-b','main')
            git('init','--bare','remote')
            git('remote','add','origin',str(root/'remote'))
            real=subprocess.run
            def local(cmd,**kw):
                if cmd[1]=='remote':
                    return subprocess.CompletedProcess(cmd,0,'git@github.com:2017liuzp/jc-polymarket-monitor.git')
                return real(cmd,**kw)
            with patch.object(heartbeat,'ROOT',root),patch.object(subprocess,'run',local):
                for code in ['ok','ok','failed','ok']:
                    heartbeat.report(root,code)
            self.assertEqual(git('rev-list','--count','origin/bf43-health'),'3')
            self.assertEqual(git('ls-tree','--name-only','origin/bf43-health'),'health.json')
