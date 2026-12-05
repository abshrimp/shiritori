"""Disposable local vote burst, with Turnstile explicitly disabled. Never target external URLs."""
import asyncio, argparse, os, pathlib, sqlite3, tempfile, time, json, sys, ipaddress
from unittest.mock import patch
sys.path.insert(0,str(pathlib.Path(__file__).resolve().parents[1]))
from aiohttp import ClientSession, TCPConnector, ClientTimeout
from aiohttp.test_utils import TestServer
from app.realtime import App
from app.security import Security
from app.server import Game
async def main(n):
    lex=pathlib.Path(__file__).resolve().parents[1]/'data/dictionary.sqlite3'
    with tempfile.TemporaryDirectory() as tmp,patch.dict(os.environ,{'ALLOW_UNVERIFIED_VOTES':'1','SECURE_COOKIE':'0','TRUSTED_PROXY_CIDRS':'127.0.0.1/32','VOTE_BURST':str(max(1000,n))},clear=True):
        game=Game(lex,pathlib.Path(tmp)/'state.db',600000,600000,aligned=False);app=App(game,Security());server=TestServer(app.build());await server.start_server()
        word=game.db.execute("SELECT id FROM lex.words WHERE initial='し' LIMIT 1").fetchone()[0];gate=asyncio.Semaphore(64)
        try:
            async with ClientSession(connector=TCPConnector(limit=64),timeout=ClientTimeout(total=30)) as client:
                async def vote(i):
                    async with gate:
                        t=time.perf_counter();headers={'CF-Connecting-IP':str(ipaddress.IPv4Address(0x0a000001+i)),'X-Shiritori':'1'}
                        async with client.post(server.make_url('/api/vote'),headers=headers,json={'attempt':1,'id':word}) as r:
                            await r.read();return r.status,time.perf_counter()-t
                start=time.perf_counter();res=await asyncio.gather(*(vote(i) for i in range(n)));elapsed=time.perf_counter()-start
                await app.hub.run(lambda:game.db.execute('UPDATE state SET deadline=0'),priority=True);await app.hub.run(priority=True)
                accepted=sum(status==200 for status,_ in res);total=app.hub.common['result']['total'];assert accepted==total,(accepted,total)
                print(json.dumps({'requested':n,'concurrency':64,'accepted':accepted,'rejected':n-accepted,'counted':total,'elapsed_seconds':round(elapsed,3),'p95_ms':round(sorted(t for _,t in res)[int((n-1)*.95)]*1000,2),'turnstile':'disabled for local test'}))
        finally:
            for c in list(server.runner.server.connections):c.force_close()
            await server.close();game.db.close()
if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('count',type=int,nargs='?',default=1000);a=p.parse_args();assert 1<=a.count<=10000;asyncio.run(main(a.count))
