"""Local-only two-process SSE test, so server and client have independent FD limits."""
import argparse, asyncio, ipaddress, json, multiprocessing as mp, os, pathlib, sys, tempfile, time
from unittest.mock import patch
sys.path.insert(0,str(pathlib.Path(__file__).resolve().parents[1]))
from aiohttp import ClientSession, TCPConnector, ClientTimeout
from aiohttp.test_utils import TestServer
from app.realtime import App
from app.security import Security
from app.server import Game
from tools.hardening_load import event,stats

def serve(pipe,n):
    async def run():
        lex=pathlib.Path(__file__).resolve().parents[1]/'data/dictionary.sqlite3'
        with tempfile.TemporaryDirectory() as tmp,patch.dict(os.environ,{'ALLOW_UNVERIFIED_VOTES':'1','SECURE_COOKIE':'0','TRUSTED_PROXY_CIDRS':'127.0.0.1/32','MAX_STREAMS':str(n),'SSE_CONNECT_BURST':str(n),'RATE_BUCKET_LIMIT':str(max(200000,n*4))},clear=True):
            game=Game(lex,pathlib.Path(tmp)/'state.db',600000,600000,aligned=False);app=App(game,Security());server=TestServer(app.build());await server.start_server();pipe.send(str(server.make_url('/api/events')))
            try:
                command=await asyncio.to_thread(pipe.recv)
                if command!='open':return
                t=time.perf_counter();pipe.send(t);await app.hub.run(lambda:game.db.execute('UPDATE state SET deadline=0'),priority=True);await app.hub.run(priority=True)
                await asyncio.to_thread(pipe.recv)
            finally:
                for c in list(server.runner.server.connections):c.force_close()
                await server.close();game.db.close()
    try:asyncio.run(run())
    finally:pipe.close()

async def client_side(pipe,n):
    if not await asyncio.to_thread(pipe.poll,20):raise TimeoutError('test server startup')
    url=pipe.recv();gate=asyncio.Semaphore(64);streams=[]
    async with ClientSession(connector=TCPConnector(limit=0),timeout=ClientTimeout(total=None,sock_connect=10)) as client:
        async def connect(i):
            async with gate:
                t=time.perf_counter();r=await client.get(url,headers={'CF-Connecting-IP':str(ipaddress.IPv4Address(0x0a000001+i))});assert r.status==200,r.status;streams.append(r);await asyncio.wait_for(event(r,'state'),10);return time.perf_counter()-t
        try:
            times=await asyncio.gather(*(connect(i) for i in range(n)));pipe.send('open');start=await asyncio.to_thread(pipe.recv)
            async def opening(r):
                while True:
                    d=await event(r,'state')
                    if d['phase']=='results':return time.perf_counter()-start
            results=await asyncio.wait_for(asyncio.gather(*(opening(r) for r in streams)),20)
            print(json.dumps({'connections':len(streams),'connect':stats(times),'opening':stats(results),'auth':'development only','network':'loopback; no proxy'},ensure_ascii=False))
        finally:
            for r in streams:r.close()
            try:pipe.send('stop')
            except (OSError,EOFError):pass
if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('count',type=int,nargs='?',default=10000);a=p.parse_args();assert 1<=a.count<=10000
    ctx=mp.get_context('spawn');parent,child=ctx.Pipe();proc=ctx.Process(target=serve,args=(child,a.count));proc.start();child.close()
    try:asyncio.run(client_side(parent,a.count))
    finally:
        parent.close();proc.join(15)
        if proc.is_alive():proc.terminate();proc.join()
        if proc.exitcode!=0:raise SystemExit(f'test server exit code {proc.exitcode}')
