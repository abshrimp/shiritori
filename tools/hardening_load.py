"""Local disposable 1,000-stream integration load test; never uses production data or a real Turnstile key."""
import asyncio, ipaddress, json, os, pathlib, sqlite3, statistics, sys, tempfile, time
from unittest.mock import patch
sys.path.insert(0,str(pathlib.Path(__file__).resolve().parents[1]))
from aiohttp import ClientSession, TCPConnector, ClientTimeout
from aiohttp.test_utils import TestServer
from app.realtime import App
from app.server import Game
from app.security import Security
ROOT=pathlib.Path(__file__).resolve().parents[1]
def stats(values):return {'p50_ms':round(statistics.median(values)*1000,2),'p95_ms':round(sorted(values)[int((len(values)-1)*.95)]*1000,2)}
async def event(response,kind):
    while True:
        line=await response.content.readline()
        if not line:raise EOFError()
        if line.startswith(b'event: '):
            data=await response.content.readline();await response.content.readline()
            if line.strip()==b'event: '+kind.encode():return json.loads(data[6:])
async def main(n):
    lex=ROOT/'data/dictionary.sqlite3'
    with sqlite3.connect(lex) as db:queries=[r[0] for r in db.execute("SELECT DISTINCT reading FROM words WHERE initial='し' ORDER BY reading LIMIT 1000")]
    with tempfile.TemporaryDirectory() as tmp,patch.dict(os.environ,{'ALLOW_UNVERIFIED_VOTES':'1','SECURE_COOKIE':'0','TRUSTED_PROXY_CIDRS':'127.0.0.1/32','SSE_CONNECT_BURST':str(max(1000,n))},clear=True):
        game=Game(lex,pathlib.Path(tmp)/'state.sqlite3',600000,600000,aligned=False);app=App(game,Security());server=TestServer(app.build());await server.start_server()
        streams=[];gate=asyncio.Semaphore(32)
        async with ClientSession(connector=TCPConnector(limit=0),timeout=ClientTimeout(total=20)) as client:
            def headers(i):return {'CF-Connecting-IP':str(ipaddress.IPv4Address(0x0a000001+i))}
            try:
                async def connect(i):
                    async with gate:
                        t=time.perf_counter();r=await client.get(server.make_url('/api/events'),headers=headers(i));assert r.status==200,r.status;streams.append(r);await event(r,'state');return time.perf_counter()-t
                con=await asyncio.gather(*(connect(i) for i in range(n)))
                async def search(i):
                    async with gate:
                        t=time.perf_counter()
                        async with client.get(server.make_url('/api/search'),params={'q':queries[i%len(queries)],'attempt':1},headers=headers(i)) as r:
                            data=await r.json();return r.status,time.perf_counter()-t
                sr=await asyncio.gather(*(search(i) for i in range(n)))
                assert all(x[0] in (200,429) for x in sr),str({x[0] for x in sr})
                retry_ids=[i for i,x in enumerate(sr) if x[0]==429]
                if retry_ids:
                    await asyncio.sleep(1.1)
                    retry_gate=asyncio.Semaphore(8)
                    async def retry(i):
                        async with retry_gate:return await search(i)
                    retried=await asyncio.gather(*(retry(i) for i in retry_ids))
                    assert all(x[0]==200 for x in retried),str({x[0] for x in retried})
                # Read-only overload must not reject a vote on a distinct IP.
                valid=game.search(queries[0],1)['options'][0]['id']
                async with client.post(server.make_url('/api/vote'),json={'attempt':1,'id':valid},headers=dict(headers(n+1),**{'X-Shiritori':'1'})) as r:assert r.status==200,await r.text()
                t=time.perf_counter()
                await app.hub.run(lambda:game.db.execute('UPDATE state SET deadline=0'),priority=True)
                async def result(r):
                    while True:
                        x=await event(r,'state')
                        if x['phase']=='results':return time.perf_counter()-t
                times=await asyncio.gather(*(result(r) for r in streams))
                print(json.dumps({'streams':len(con),'connect':stats(con),'search_first_success':sum(x[0]==200 for x in sr),'search_first_429':len(retry_ids),'search_after_retry_success':len(sr),'search_first_200':stats([x[1] for x in sr if x[0]==200]),'result_delivery_after_trigger':stats(times),'vote_accepted':True,'turnstile':'disabled for local test'},ensure_ascii=False))
            finally:
                for r in streams:r.close()
                for c in list(server.runner.server.connections):c.force_close()
                await server.close();game.db.close()
if __name__=='__main__':asyncio.run(main(int(sys.argv[1]) if len(sys.argv)>1 else 1000))
