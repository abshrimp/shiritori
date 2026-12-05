from contextlib import closing
import asyncio, os, pathlib, sqlite3, tempfile, unittest
from unittest.mock import patch
from datetime import datetime, timezone, timedelta
from aiohttp.test_utils import TestServer
from aiohttp import ClientSession, CookieJar
from app.server import Game, parse_start_at
from app.realtime import App
from app.security import Security
from test_game import SCHEMA, row
from test_realtime import event

BASE=1800000000000
class Launch(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        root=pathlib.Path(self.tmp.name);self.lex=root/'lex.db';self.state=root/'state.db'
        with closing(sqlite3.connect(self.lex)) as db, db:db.executescript(SCHEMA);db.execute('insert into words values(?,?,?,?,?,?,?,?,?,?)',row('j:1','しし','しし'))
        self.t=BASE;self.g=None;self.addCleanup(self.close)
        self.clock=patch('app.server.now',side_effect=lambda:self.t);self.clock.start();self.addCleanup(self.clock.stop)
    def close(self):
        if self.g:self.g.db.close();self.g=None
    def start(self,target=None):
        self.close();self.g=Game(self.lex,self.state,start_at=target,skip_unattended=True);return self.g
    def test_seeded_launch_and_restart(self):
        with closing(sqlite3.connect(self.lex)) as db, db:
            db.executemany('insert into words values(?,?,?,?,?,?,?,?,?,?)',[
                row('j:2','しりとり','しりとり'),row('j:3','尻取り','しりとり'),
                row('j:4','りす','りす')])
        self.start(BASE+35000);self.close()
        self.g=Game(self.lex,self.state,seed_shiritori=True)
        self.assertEqual(self.g.history('',0)['total'],0)
        self.t=BASE+35000;self.g.advance();s=self.g.state('a')
        self.assertEqual((s['phase'],s['round'],s['attempt'],s['letter']),('vote',2,2,'り'))
        self.assertEqual([(r['round'],r['word']) for r in s['history']],[(1,'しりとり')])
        self.assertEqual(self.g.history_cursor('',0)['total'],1)
        self.assertEqual(self.g.db.execute('SELECT count(*) FROM round_results').fetchone()[0],0)
        self.assertEqual(dict(self.g.db.execute('SELECT key,n FROM usage')),{'j:2':1,'j:3':1})
        self.assertEqual(self.g.search('りす',2)['options'][0]['id'],'j:4')
        self.close();self.g=Game(self.lex,self.state,seed_shiritori=True)
        self.assertEqual(self.g.history('',0)['total'],1)
        self.assertEqual(self.g.state('a')['round'],2)
    def test_seeded_immediate_launch_without_dictionary_entry(self):
        self.t=BASE+5000;self.g=Game(self.lex,self.state,seed_shiritori=True)
        s=self.g.state('a')
        self.assertEqual((s['round'],s['letter']), (2,'り'))
        self.assertEqual(s['history'][0]['word'],'しりとり')
        self.assertEqual(self.g.history_cursor('',0)['total'],1)
    def test_parser(self):
        self.assertIsNone(parse_start_at(''))
        self.assertEqual(parse_start_at('2026-12-05T12:00:05'),parse_start_at('2026-12-05T03:00:05Z'))
        self.assertEqual(parse_start_at('2026-12-05T12:00:35+09:00'),parse_start_at('2026-12-05T03:00:35Z'))
        for bad in ('2026-12-05T12:00:00','2026-12-05T12:00:30','2026-12-05T12:00:05.1','2026-02-30T12:00:05','05','2026-12-05'):
            with self.assertRaises(ValueError):parse_start_at(bad)
    def test_wait_and_first_vote(self):
        self.start(BASE+35000);self.t=BASE+34999;self.g.advance();s=self.g.state('a')
        self.assertEqual((s['phase'],s['round'],s['attempt']),('waiting',1,1));self.assertEqual(self.g.history('',0)['total'],0)
        self.assertEqual(self.g.search('しし',1)['options'],[])
        self.assertEqual(self.g.search('しし',1,isolated=True,minimum=0)['options'],[])
        with self.assertRaises(ValueError):self.g.vote('a',1,'j:1')
        self.t=BASE+35000;self.g.advance();self.assertEqual((self.g.s()['phase'],self.g.s()['deadline']),('vote',BASE+60000))
        self.g.vote('a',1,'j:1');self.t=BASE+60000;self.g.advance();self.assertEqual(self.g.history('',0)['items'][0]['at'],BASE+60000)
    def test_restart_and_reschedule(self):
        self.start(BASE+35000);self.start();self.assertEqual(self.g.s()['deadline'],BASE+35000)
        self.start(BASE+65000);self.assertEqual(self.g.s()['deadline'],BASE+65000)
        self.t=BASE+65000;self.start(BASE+65000);self.assertEqual(self.g.s()['phase'],'vote')
        self.start(BASE+125000);self.assertEqual(self.g.s()['phase'],'vote');self.assertEqual(self.g.s()['deadline'],BASE+90000)
    def test_missed_launch(self):
        self.start(BASE+5000);self.t=BASE+92000;self.start(BASE+5000)
        self.assertEqual(self.g.s()['phase'],'results');self.assertEqual(self.g.history('',0)['total'],0)
        self.t=BASE+95000;self.g.advance();self.assertEqual(self.g.s()['phase'],'vote');self.assertEqual(self.g.s()['round'],1)
    def test_fresh_after_launch(self):
        self.t=BASE+76000;self.start(BASE+5000);self.assertEqual(self.g.s()['phase'],'vote');self.assertEqual(self.g.history('',0)['total'],0)

class LaunchHTTP(unittest.IsolatedAsyncioTestCase):
    async def test_wait_http_sse_and_transition(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ,{'ALLOW_UNVERIFIED_VOTES':'1','SECURE_COOKIE':'0'},clear=True):
            root=pathlib.Path(tmp);lex=root/'lex.db';state=root/'state.db'
            with closing(sqlite3.connect(lex)) as db, db:db.executescript(SCHEMA);db.execute('insert into words values(?,?,?,?,?,?,?,?,?,?)',row('j:1','しし','しし'))
            t=BASE
            with patch('app.server.now',side_effect=lambda:t),patch('app.realtime.now',side_effect=lambda:t):
                g=Game(lex,state,start_at=BASE+5000);app=App(g,Security());server=TestServer(app.build());await server.start_server()
                try:
                    async with ClientSession(cookie_jar=CookieJar(unsafe=True)) as s:
                        async with s.get(server.make_url('/')) as r:self.assertIn(f'data-start-at="{BASE+5000}"',await r.text())
                        async with s.get(server.make_url('/api/state')) as r:self.assertEqual((await r.json())['phase'],'waiting')
                        async with s.get(server.make_url('/api/search?q=しし&attempt=1')) as r:self.assertEqual((await r.json())['options'],[])
                        async with s.post(server.make_url('/api/vote'),headers={'X-Shiritori':'1'},json={'attempt':1,'id':'j:1'}) as r:self.assertEqual(r.status,400)
                        stream=await s.get(server.make_url('/api/events'))
                        try:
                            self.assertEqual((await event(stream))['phase'],'waiting');t=BASE+5000;await app.hub.run(priority=True)
                            started=await event(stream);self.assertEqual((started['phase'],started['deadline'],started['round']),('vote',BASE+30000,1))
                            async with s.post(server.make_url('/api/vote'),headers={'X-Shiritori':'1'},json={'attempt':1,'id':'j:1'}) as r:self.assertEqual(r.status,200)
                        finally:stream.close()
                finally:
                    for conn in list(server.runner.server.connections):conn.force_close()
                    await server.close();g.db.close()
