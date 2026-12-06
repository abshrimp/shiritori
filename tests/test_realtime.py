from contextlib import closing
import asyncio, gzip, json, os, pathlib, sqlite3, sys, tempfile, unittest
from unittest.mock import patch, MagicMock
from aiohttp import ClientSession, CookieJar
from aiohttp.test_utils import TestServer
sys.path.insert(0,str(pathlib.Path(__file__).resolve().parents[1]))
from app.server import Game
from app.realtime import App, StatePacket
from app.security import Security
from test_game import SCHEMA,row

async def event(response,kind='state',with_kind=False):
    async def read():
        while True:
            first=await response.content.readline()
            if not first:raise EOFError('stream closed')
            if first.startswith(b'event: '):
                data=await response.content.readline();await response.content.readline()
                name=first[7:].strip().decode()
                if kind is None or name==kind:
                    value=json.loads(data[6:]);return (name,value) if with_kind else value
    return await asyncio.wait_for(read(),5)

def merge_state(base,kind,message):
    if kind=='state':return message
    assert kind=='delta' and base is not None
    state=dict(base,**message['s'])
    for key in message.get('d',[]):state.pop(key)
    if 'h' in message:
        drop,append=message['h'];state['history']=base['history'][drop:]+append
    return state

class StatePackets(unittest.TestCase):
    def test_delta_sliding_history_and_skipped_snapshots(self):
        rows=[{'round':i,'word':'しりとり'+str(i),'reading':'しりとり','id':str(i)} for i in range(12)]
        a=StatePacket({'history':rows[:8],'phase':'vote','round':8,'voted':None,'obsolete':1})
        b=StatePacket({'history':rows[1:9],'phase':'results','round':9,'voted':'private'})
        c=StatePacket({'history':rows[2:10],'phase':'vote','round':10,'voted':None})
        for previous in (a,b):
            payload=c.encode(previous);kind,raw=payload.splitlines()[:2]
            self.assertEqual(kind,b'event: delta');self.assertLess(len(payload),len(c.full))
            self.assertEqual(merge_state(previous.data,'delta',json.loads(raw[6:])),c.data)
            self.assertIs(c.encode(previous),payload)
        self.assertEqual(c.encode(None),c.full)
        self.assertNotIn(b'private',c.encode(b))
    def test_delta_replaces_unrelated_history_and_bounds_cache(self):
        base=StatePacket({'history':[{'round':1,'word':'old'}],'padding':'x'*1000})
        nxt=StatePacket({'history':[{'round':20,'word':'new'}],'padding':'x'*1000})
        data=json.loads(nxt.encode(base).splitlines()[1][6:])
        self.assertEqual(merge_state(base.data,'delta',data),nxt.data)
        for _ in range(40):nxt.encode(StatePacket(base.data))
        self.assertLessEqual(len(nxt.deltas),32)

class Realtime(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        root=pathlib.Path(self.tmp.name);lex=root/'lex.db';state=root/'state.db'
        with closing(sqlite3.connect(lex)) as db, db:db.executescript(SCHEMA);db.executemany('insert into words values(?,?,?,?,?,?,?,?,?,?)',[row('j:1','しし','しし'),row('j:2','しらし','しらし')])
        self.env=patch.dict(os.environ,{'ALLOW_UNVERIFIED_VOTES':'1','SECURE_COOKIE':'0','TRUSTED_PROXY_CIDRS':'127.0.0.1/32'},clear=True);self.env.start();self.addCleanup(self.env.stop)
        self.game=Game(lex,state,60000,60000,aligned=False);self.addCleanup(self.game.db.close)
        self.app=App(self.game,Security());self.server=TestServer(self.app.build());await self.server.start_server()
        self.sessions=[];self.responses=[]
    async def asyncTearDown(self):
        for r in self.responses:r.close()
        for s in self.sessions:await s.close()
        # Explicitly cancel remaining SSE handlers for immediate test shutdown.
        for conn in list(self.server.runner.server.connections):conn.force_close()
        await self.server.close()
    def session(self,ip):
        s=ClientSession(cookie_jar=CookieJar(unsafe=True),headers={'CF-Connecting-IP':ip});self.sessions.append(s);return s
    async def stream(self,s,compact=False):
        r=await s.get(self.server.make_url('/api/events?v=2' if compact else '/api/events'));self.responses.append(r);self.assertEqual(r.status,200);return r,await event(r)
    async def vote(self,s,id='j:1'):
        async with s.post(self.server.make_url('/api/vote'),headers={'X-Shiritori':'1'},json={'attempt':1,'id':id}) as r:return r.status,await r.json()
    async def test_stream_network_cap_and_cleanup(self):
        h=self.app.hub;h.max_per_ip=1;self.app.sec.ipv6_prefix=128
        a=self.session('2001:db8:1::1');b=self.session('2001:db8:1::2');c=self.session('2001:db8:2::1')
        ra,_=await self.stream(a)
        async with b.get(self.server.make_url('/api/events')) as r:self.assertEqual(r.status,429)
        await self.stream(c)
        self.assertEqual(len(h.networks['2001:db8:1::/64']),1)
        ra.close()
        # Push a frame to trigger disconnect detection even if the participant count is unchanged.
        for _ in range(20):
            h.broadcast();await asyncio.sleep(.05)
            if '2001:db8:1::/64' not in h.networks:break
        self.assertNotIn('2001:db8:1::/64',h.networks)
        await self.stream(b)
    async def test_stream_full_still_allows_bounded_polling(self):
        h=self.app.hub;h.max_streams=1;h.max_fallback=1
        await self.stream(self.session('192.0.2.1'))
        b=self.session('192.0.2.2');c=self.session('192.0.2.3')
        async with b.get(self.server.make_url('/api/state')) as r:self.assertEqual(r.status,200)
        async with c.get(self.server.make_url('/api/state')) as r:self.assertEqual(r.status,429)
        self.assertEqual(len(h.fallback),1)
    async def test_stream_browser_cap(self):
        h=self.app.hub;h.max_per_client=2
        a=self.session('192.0.2.4');await self.stream(a);await self.stream(a)
        async with a.get(self.server.make_url('/api/events')) as r:self.assertEqual(r.status,429)
    async def test_stream_vote_private_and_transition(self):
        a,b,c=[self.session(ip) for ip in ('192.0.2.1','192.0.2.2','192.0.2.1')]
        ra,sa=await self.stream(a);rb,sb=await self.stream(b);rc,sc=await self.stream(c)
        self.assertEqual(sc['participants'],2);self.assertEqual(sa['phase'],'vote')
        self.assertEqual((await self.vote(a))[0],200)
        va,vc=await asyncio.gather(event(ra),event(rc));self.assertEqual(va['voted']['id'],'j:1');self.assertTrue(vc['ipBlocked']);self.assertIsNone(vc['voted'])
        self.assertEqual((await self.vote(c))[0],400)
        self.assertEqual((await self.vote(b,'j:2'))[0],200);await event(rb)
        # Force a boundary through the same serialized game executor.
        await self.app.hub.run(lambda:self.game.db.execute('update state set deadline=0'))
        ea,eb,ec=await asyncio.gather(event(ra),event(rb),event(rc))
        # A deadline-only change can precede the phase update.
        async def results(r,d):
            while d['phase']!='results':d=await event(r)
            return d
        ea,eb,ec=await asyncio.gather(results(ra,ea),results(rb,eb),results(rc,ec))
        self.assertEqual(ea['personal']['w']['id'],'j:1');self.assertEqual(eb['personal']['w']['id'],'j:2');self.assertIsNone(ec['personal']);self.assertEqual(ea['result']['total'],2)
        rr,sr=await self.stream(a);self.assertEqual(sr['personal'],ea['personal'])
        await self.app.hub.run(lambda:self.game.db.execute('update state set deadline=0'))
        while True:
            n=await event(ra)
            if n['phase']=='vote':break
        self.assertEqual(n['round'],2);self.assertIsNone(n['voted']);self.assertFalse(n['ipBlocked'])
    async def test_compact_stream_private_vote_transition_and_reconnect(self):
        a,b,c=[self.session(ip) for ip in ('192.0.2.1','192.0.2.2','192.0.2.1')]
        ra,sa=await self.stream(a,True);rb,sb=await self.stream(b);rc,sc=await self.stream(c,True)
        self.assertEqual((await self.vote(a))[0],200)
        ka,da=await event(ra,None,True)
        while ka=='tick':ka,da=await event(ra,None,True)
        kc,dc=await event(rc,None,True)
        while kc=='tick':kc,dc=await event(rc,None,True)
        self.assertEqual(ka,'delta');sa=merge_state(sa,ka,da);sc=merge_state(sc,kc,dc)
        self.assertEqual(sa['voted']['id'],'j:1');self.assertTrue(sc['ipBlocked']);self.assertIsNone(sc['voted'])
        self.assertEqual((await self.vote(b,'j:2'))[0],200);self.assertEqual((await event(rb))['voted']['id'],'j:2')
        async def advance(r,state,phase,round_number):
            while state['phase']!=phase or state['round']!=round_number:
                k,d=await event(r,None,True)
                if k in ('state','delta'):state=merge_state(state,k,d)
            return state
        await self.app.hub.run(lambda:self.game.db.execute('update state set deadline=0'))
        sa,sc=await asyncio.gather(advance(ra,sa,'results',1),advance(rc,sc,'results',1))
        self.assertEqual(sa['personal']['w']['id'],'j:1');self.assertIsNone(sc['personal']);self.assertEqual(sa['result']['total'],2)
        rr,sr=await self.stream(a,True);self.assertEqual(sr['personal'],sa['personal']);self.assertEqual(sr['history'],sa['history'])
        await self.app.hub.run(lambda:self.game.db.execute('update state set deadline=0'))
        sa,sc,sr=await asyncio.gather(advance(ra,sa,'vote',2),advance(rc,sc,'vote',2),advance(rr,sr,'vote',2))
        self.assertEqual(len(sa['history']),1);self.assertEqual(sa['history'],sc['history']);self.assertEqual(sa['history'],sr['history']);self.assertIsNone(sa['personal']);self.assertIsNone(sa['voted']);self.assertFalse(sc['ipBlocked'])
        self.assertGreater(self.app.hub.metrics['sse_full_state_bytes'],self.app.hub.metrics['sse_state_bytes'])
    async def test_async_turnstile_fail_closed(self):
        hub=self.app.hub;sec=hub.sec;sec.enabled=True;sec.hostname='example.test';sec.secret='private-test-key';sec.origin='https://example.test';sec.sitekey='public-test-key'
        class Body:
            def __init__(self,data):self.data=data
            async def iter_chunked(self,n):yield self.data
        class Response:
            status=200
            def __init__(self,data):self.content=Body(json.dumps(data).encode())
            async def __aenter__(self):return self
            async def __aexit__(self,*args):return False
        a=self.session('192.0.2.9');await self.stream(a)
        async def submit(token,origin='https://example.test'):
            async with a.post(self.server.make_url('/api/vote'),headers={'Origin':origin,'X-Shiritori':'1'},json={'attempt':1,'id':'j:1','token':token}) as r:return r.status
        with patch.object(hub.verify_session,'post',return_value=Response({'success':True,'hostname':'wrong.test','action':'vote'})) as post:
            self.assertEqual(await submit(''),403);post.assert_not_called()
            self.assertEqual(await submit('test'),403)
        with patch.object(hub.verify_session,'post',return_value=Response({'success':True,'hostname':'example.test','action':'vote'})) as post:
            self.assertEqual(await submit('test','https://evil.test'),403);post.assert_not_called()
            self.assertEqual(await submit('test'),200);self.assertEqual(await submit('test'),400)
            self.assertEqual(post.call_count,1);self.assertFalse(post.call_args.kwargs['allow_redirects']);self.assertEqual(post.call_args.kwargs['json']['remoteip'],'192.0.2.9')
        self.assertEqual(hub.verifying,0)
    async def test_empty_search_api(self):
        a=self.session('192.0.2.3');await self.stream(a)
        for q in ('',' 　'):
            async with a.get(self.server.make_url('/api/search'),params={'q':q,'attempt':1}) as r:
                self.assertEqual(r.status,200)
                self.assertEqual(await r.json(),{'options':[],'message':'候補が複数あります。もう少し入力してください'})
        async with a.get(self.server.make_url('/api/search'),params={'q':'','attempt':2}) as r:
            self.assertEqual((await r.json())['message'],'ラウンドが変わりました')
        async with a.get(self.server.make_url('/api/search'),params={'q':'abc','attempt':1}) as r:
            self.assertEqual((await r.json())['message'],'一致する言葉がありません')
    async def test_cached_search_and_static(self):
        a=self.session('192.0.2.3');await self.stream(a)
        url=self.server.make_url('/api/search?q=しし&attempt=1')
        async with a.get(url) as r:self.assertEqual((await r.json())['options'][0]['id'],'j:1')
        with patch.object(self.game,'search',side_effect=AssertionError('cache miss')):
            async with a.get(url) as r:self.assertEqual((await r.json())['options'][0]['id'],'j:1')
        async with a.get(self.server.make_url('/'),auto_decompress=False,headers={'Accept-Encoding':'gzip'}) as r:
            self.assertEqual(r.headers['Content-Encoding'],'gzip');self.assertIn('全人類しりとり',gzip.decompress(await r.read()).decode());etag=r.headers['ETag'];self.assertNotIn('Set-Cookie',r.headers)
        async with a.get(self.server.make_url('/'),headers={'If-None-Match':etag}) as r:self.assertEqual(r.status,304)
        async with a.get(self.server.make_url('/api/state')) as r:self.assertEqual(r.headers['Cache-Control'],'no-store');self.assertEqual((await r.json())['phase'],'vote')
