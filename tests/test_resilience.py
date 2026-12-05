from contextlib import closing
import asyncio, pathlib, sqlite3, tempfile, time, unittest, os, json, threading
from unittest.mock import patch
from app.realtime import PriorityLock, Busy
import test_realtime
from test_realtime import event
from test_game import SCHEMA,row
from app.server import Game
from app.archive_index import index_history
from tools.maintenance import keep_backups
from app.security import Security

class Resilience(unittest.IsolatedAsyncioTestCase):
    asyncSetUp=test_realtime.Realtime.asyncSetUp
    asyncTearDown=test_realtime.Realtime.asyncTearDown
    session=test_realtime.Realtime.session
    stream=test_realtime.Realtime.stream
    vote=test_realtime.Realtime.vote
    async def test_priority_writer(self):
        gate=PriorityLock();order=[]
        async def worker(n,p):
            async with gate.at(p):order.append(n)
        async with gate:
            jobs=[asyncio.create_task(worker(i,1)) for i in range(10)]
            await asyncio.sleep(0);jobs.append(asyncio.create_task(worker('scheduler',0)));await asyncio.sleep(0)
        await asyncio.gather(*jobs);self.assertEqual(order[0],'scheduler')
    async def test_read_worker_cannot_block_opening(self):
        h=self.app.hub;entered=threading.Event();release=threading.Event();original=self.game.search
        def slow(*a,**kw):entered.set();release.wait(3);return original(*a,**kw)
        with patch.object(self.game,'search',side_effect=slow):
            task=asyncio.create_task(h.search('しし',1));await asyncio.to_thread(entered.wait,1)
            try:
                await asyncio.wait_for(h.run(lambda:self.game.db.execute('update state set deadline=0'),priority=True),1)
                await asyncio.wait_for(h.run(priority=True),1)
                self.assertEqual(h.common['phase'],'results');self.assertFalse(task.done())
            finally:release.set()
            self.assertEqual((await task)['options'],[])
    async def test_rate_rejected_before_global(self):
        h=self.app.hub;sec=h.sec;s=self.session('192.0.2.8')
        for _ in range(15):sec.allow(('192.0.2.8','/api/search'),15,0)
        self.app.global_limits['/api/search']=(1,0)
        async with s.get(self.server.make_url('/api/search?q=しし&attempt=1')) as r:self.assertEqual(r.status,429)
        async with self.session('192.0.2.9').get(self.server.make_url('/api/search?q=しし&attempt=1')) as r:self.assertEqual(r.status,200)
    async def test_production_admission_ip_binding(self):
        h=self.app.hub;sec=h.sec;sec.dev=False;sec.enabled=True;sec.hostname='example.test';sec.origin='https://example.test';sec.sitekey='site'
        a=self.session('192.0.2.1');headers={'Origin':sec.origin,'X-Shiritori':'1'}
        async with a.get(self.server.make_url('/api/state')) as r:
            self.assertTrue((await r.json())['admissionRequired']);sid=r.cookies['sid'].value
        async with a.get(self.server.make_url('/api/events')) as r:self.assertEqual(r.status,403)
        with patch.object(h,'verify',return_value=True) as verify:
            async with a.post(self.server.make_url('/api/admit'),json={'token':'valid','fingerprint':{'language':'ja-JP','timezone':'Asia/Tokyo','platform':'MacIntel','screenWidth':1440,'screenHeight':900,'pixelRatio':2,'touchPoints':0}},headers=dict(headers,Cookie='sid='+sid)) as r:
                self.assertEqual(r.status,200);lease=r.cookies['admission'].value
            verify.assert_awaited_once_with('valid','192.0.2.1','connect')
        cookies='sid='+sid+'; admission='+lease
        r=await a.get(self.server.make_url('/api/events'),headers={'Cookie':cookies});self.responses.append(r);self.assertEqual(r.status,200);self.assertEqual((await event(r))['participants'],1)
        b=self.session('192.0.2.2')
        async with b.get(self.server.make_url('/api/events'),headers={'Cookie':cookies}) as r:self.assertEqual(r.status,403)
        async with a.get(self.server.make_url('/api/search?q=しし&attempt=1'),headers={'Cookie':cookies+'0'}) as r:self.assertEqual(r.status,403)
    async def test_admission_replay_and_separate_capacity(self):
        h=self.app.hub;h.sec.enabled=True
        h.verifying=h.verify_limit
        # A vote saturation invokes shrink mode, protecting established users from new admits.
        with self.assertRaises(Busy):await h.admit('192.0.2.1','192.0.2.1','token')
        h.verifying=0
        with patch.object(h,'verify',return_value=True):
            await h.admit('192.0.2.1','192.0.2.1','token')
            with self.assertRaises(PermissionError):await h.admit('192.0.2.2','192.0.2.2','token')
    async def test_low_disk_fails_closed(self):
        h=self.app.hub;h.disk_ok=False
        with self.assertRaises(Busy):await h.vote('client',1,'j:1','192.0.2.1','192.0.2.1',None)
        self.assertEqual(h.impaired_attempt,1);self.assertEqual(self.game.db.execute('select count(*) from votes').fetchone()[0],0)
    async def test_impairment_suppresses_auto_but_not_real_votes(self):
        h=self.app.hub;h.impairment();await h.run(lambda:self.game.db.execute('UPDATE state SET deadline=0'),priority=True);await h.run(priority=True)
        self.assertTrue(h.common['result']['impaired']);self.assertFalse(h.common['result']['auto']);self.assertEqual(self.game.history('',0)['total'],0)
    async def test_impaired_round_preserves_real_vote(self):
        a=self.session('192.0.2.2');await self.stream(a);self.assertEqual((await self.vote(a))[0],200)
        h=self.app.hub;h.impairment();await h.run(lambda:self.game.db.execute('UPDATE state SET deadline=0'),priority=True);await h.run(priority=True)
        self.assertEqual(h.common['result']['total'],1);self.assertFalse(h.common['result']['impaired'])
    async def test_history_degrades_search_still_works(self):
        h=self.app.hub
        with patch.object(h,'load_level',return_value=2):
            with self.assertRaises(Busy):await h.history('',0,cursor=True)
            self.assertEqual((await h.search('しし',1))['options'][0]['id'],'j:1')
    async def test_guest_bucket_isolation(self):
        s=self.app.sec;s.bucket_limit=1
        for i in range(128):self.assertTrue(s.allow((i,'guest'),1,0,guest=True))
        self.assertFalse(s.allow(('new','guest'),1,0,guest=True));self.assertTrue(s.allow(('member','vote'),1,0))

class Archive(unittest.TestCase):
    def test_history_cursor_and_ngrams(self):
        with tempfile.TemporaryDirectory() as d:
            root=pathlib.Path(d);lex=root/'lex';state=root/'state'
            with closing(sqlite3.connect(lex)) as db, db:db.executescript(SCHEMA);db.execute('insert into words values(?,?,?,?,?,?,?,?,?,?)',row('j:1','しし','しし'))
            g=Game(lex,state,aligned=False)
            try:
                g.db.execute('BEGIN')
                for i in range(1,252):
                    word='水色' if i%2 else '青色';reading='みずいろ' if i%2 else 'あおいろ'
                    g.db.execute('INSERT INTO history VALUES(?,?,?,?,?,?,?,?,?,?)',(i,word,reading,'j:1','j:1',None,None,i,0,1));index_history(g.db,i,word,reading)
                g.db.execute('COMMIT')
                for query,expected in [('色',251),('水色',126),('みず',126),('ミズイロ',126),('ずいろ',126),('青水',0),('#123',1),('',251)]:
                    cursor=0;ids=[]
                    while True:
                        page=g.history_cursor(query,cursor);ids.extend(r['round'] for r in page['items']);cursor=page['next']
                        if cursor is None:break
                    self.assertEqual(len(ids),expected,query);self.assertEqual(ids,sorted(set(ids),reverse=True))
                g.db.execute('DROP TABLE history_fts');g.db.execute('DROP TABLE archive_meta');g.db.close();g=Game(lex,state,aligned=False)
                self.assertEqual(g.history_cursor('',0)['total'],251);self.assertEqual(len(g.history_cursor('水色',0)['items']),100)
            finally:g.db.close()
    def test_restart_expired_no_votes_does_not_auto_select(self):
        with tempfile.TemporaryDirectory() as d:
            root=pathlib.Path(d);lex=root/'lex';state=root/'state'
            with closing(sqlite3.connect(lex)) as db, db:db.executescript(SCHEMA);db.execute('insert into words values(?,?,?,?,?,?,?,?,?,?)',row('j:1','しし','しし'))
            g=Game(lex,state,aligned=False);g.db.execute('UPDATE state SET deadline=0');g.db.close()
            g=Game(lex,state,aligned=False,skip_unattended=True)
            try:self.assertEqual(g.history('',0)['total'],0);self.assertTrue(g.state('x')['result']['impaired'])
            finally:g.db.close()
    def test_backup_retention_only_managed(self):
        with tempfile.TemporaryDirectory() as d:
            root=pathlib.Path(d);(root/'manual').mkdir()
            for i in range(1,5):
                p=root/f'2026120{i}T040000.000000Z';p.mkdir();(p/'state.sqlite3').touch();(p/'dictionary.sqlite3').touch()
            keep_backups(root,2);self.assertEqual(len(list(root.iterdir())),3);self.assertTrue((root/'manual').exists())
