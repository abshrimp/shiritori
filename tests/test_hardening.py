from contextlib import closing
import asyncio, os, tempfile, pathlib, sqlite3, unittest, json, time
from unittest.mock import patch
import test_realtime
from app.realtime import Busy
from app.server import Game
from app.security import Security
from app.instance_lock import acquire
from test_game import SCHEMA,row
from app.update_dictionary import pairs,refresh,SameHostRedirect
from tools.backup import backup

# Reuse fixture methods without inheriting the original tests.
class Hardening(unittest.IsolatedAsyncioTestCase):
    asyncSetUp=test_realtime.Realtime.asyncSetUp
    asyncTearDown=test_realtime.Realtime.asyncTearDown
    session=test_realtime.Realtime.session
    stream=test_realtime.Realtime.stream
    vote=test_realtime.Realtime.vote
    async def test_concurrent_ip_reservation(self):
        a,b=[self.session('192.0.2.88') for _ in range(2)]
        await self.stream(a);await self.stream(b)
        entered=asyncio.Event();release=asyncio.Event();calls=0
        async def verify(*args):
            nonlocal calls
            calls+=1;entered.set();await release.wait();return True
        with patch.object(self.app.hub,'verify',side_effect=verify):
            task=asyncio.create_task(self.vote(a));await asyncio.wait_for(entered.wait(),2)
            try:self.assertEqual((await self.vote(b))[0],429)
            finally:release.set()
            self.assertEqual((await task)[0],200);self.assertEqual(calls,1)
            self.assertFalse(self.app.hub.pending_groups)
    async def test_same_query_coalescing(self):
        hub=self.app.hub;original=self.game.search
        def slow(*args,**kwargs):time.sleep(.05);return original(*args,**kwargs)
        with patch.object(self.game,'search',side_effect=slow) as fn:
            results=await asyncio.gather(*(hub.search('しし',1) for _ in range(64)))
            self.assertEqual(fn.call_count,1);self.assertEqual(results[0]['options'][0]['id'],'j:1');self.assertTrue(all(x==results[0] for x in results))
            self.assertEqual(hub.metrics['search_coalesced'],63)
    async def test_global_rate_across_ips(self):
        self.app.global_limits['/api/search']=(2,0)
        for i,expected in enumerate((200,200,429)):
            async with self.session(f'192.0.2.{i+1}').get(self.server.make_url('/api/search?q=しし&attempt=1')) as r:
                self.assertEqual(r.status,expected)
                if expected==429:self.assertEqual(r.headers['Retry-After'],'1')
    async def test_strict_body_and_host(self):
        a=self.session('192.0.2.7');await self.stream(a)
        for body in ({'attempt':True,'id':'j:1'},{'attempt':'1','id':'j:1'},{'attempt':1,'id':123},[],{'attempt':2**54,'id':'j:1'}):
            async with a.post(self.server.make_url('/api/vote'),json=body,headers={'X-Shiritori':'1'}) as r:self.assertEqual(r.status,400)
        async with a.post(self.server.make_url('/api/vote'),data=b'x',headers={'X-Shiritori':'1','Content-Type':'application/json','Content-Encoding':'gzip'}) as r:self.assertEqual(r.status,415)
        self.app.allowed_hosts={'valid.example'}
        async with a.get(self.server.make_url('/api/state'),headers={'Host':'evil.example'}) as r:self.assertEqual(r.status,403)
        async with a.get(self.server.make_url('/api/state'),headers={'Host':'valid.example'}) as r:self.assertEqual(r.status,200)
    async def test_health_reports_stall(self):
        # Suspend ticker long enough to inspect readiness without waiting 10 seconds.
        h=self.app.hub;await asyncio.sleep(.3)
        async with h.lock:
            await asyncio.sleep(0);h.last_scheduler_ok=time.monotonic()-20
            import aiohttp
            async with aiohttp.ClientSession() as s:
                async with s.get(self.server.make_url('/api/health')) as r:self.assertEqual(r.status,503)
    async def test_vote_reserve_when_reads_saturated(self):
        h=self.app.hub;h.pending=h.read_limit
        try:
            with self.assertRaises(Busy):await h.run(self.game.search,'しし',1)
            await h.run(self.game.validate_vote,'x',1,'j:1','192.0.2.55',priority=True)
        finally:h.pending=0

class Storage(unittest.TestCase):
    def test_instance_lock(self):
        with tempfile.TemporaryDirectory() as d:
            path=pathlib.Path(d)/'state.lock';fd=acquire(path)
            try:
                with self.assertRaises(RuntimeError):acquire(path)
            finally:os.close(fd)
            os.close(acquire(path))
    def test_backup_and_restore(self):
        with tempfile.TemporaryDirectory() as d:
            root=pathlib.Path(d);lex=root/'dictionary.sqlite3';state=root/'state.sqlite3'
            with closing(sqlite3.connect(lex)) as db, db:db.executescript(SCHEMA);db.execute('insert into words values(?,?,?,?,?,?,?,?,?,?)',row('j:1','しし','しし'))
            g=Game(lex,state,aligned=False)
            try:
                g.vote('a',1,'j:1');g.db.execute('update state set deadline=0');g.advance();out=backup(root,root/'backups')
                restored=Game(out/'dictionary.sqlite3',out/'state.sqlite3',aligned=False)
                try:self.assertEqual(restored.history('',0)['items'][0]['word'],'しし');self.assertEqual(restored.secret,g.secret)
                finally:restored.db.close()
            finally:g.db.close()
    def test_dictionary_rejects_loss_of_initial(self):
        with tempfile.TemporaryDirectory() as d:
            root=pathlib.Path(d);lex=root/'lex';dest=root/'pending'
            with closing(sqlite3.connect(lex)) as db, db:db.executescript(SCHEMA);db.executemany('insert into words values(?,?,?,?,?,?,?,?,?,?)',[row('j:1','しし','しし'),row('n:2','るる','るる',0,'るる')])
            with self.assertRaises(ValueError):refresh(lex,dest,{('しし','しし')},min_count=1)
            self.assertFalse(dest.exists())
    def test_reject_all_proxy_network(self):
        with patch.dict(os.environ,{'ALLOW_UNVERIFIED_VOTES':'1','TRUSTED_PROXY_CIDRS':'0.0.0.0/0'},clear=True):
            with self.assertRaises(RuntimeError):Security()
