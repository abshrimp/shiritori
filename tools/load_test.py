import asyncio, aiohttp, time, statistics, json, os, sys, ipaddress, sqlite3, random, pathlib
N=int(sys.argv[1]);BASE='http://127.0.0.1:18932'
# Local-only load test: requires a disposable server, trusted loopback proxy and a fresh state DB.
with sqlite3.connect(pathlib.Path(__file__).resolve().parents[1]/'data/dictionary.sqlite3') as db:
    QUERIES=[r[0] for r in db.execute("SELECT DISTINCT reading FROM words WHERE initial='し' ORDER BY reading LIMIT 1000")]
random.Random(42).shuffle(QUERIES)
def ip(i):return str(ipaddress.IPv4Address(0x0a000000+i+1))
def stats(xs):return {'p50':round(statistics.median(xs)*1000,2),'p95':round(sorted(xs)[int(.95*(len(xs)-1))]*1000,2),'max':round(max(xs)*1000,2)}
async def event(r,kind='state'):
    while True:
        line=await r.content.readline()
        if not line:raise RuntimeError('closed')
        if line.startswith(b'event: '):
            body=await r.content.readline();await r.content.readline()
            if line.strip()==b'event: '+kind.encode():return json.loads(body[6:])
async def main():
    async with aiohttp.ClientSession(connector=aiohttp.TCPConnector(limit=0,limit_per_host=0),cookie_jar=aiohttp.DummyCookieJar(),timeout=aiohttp.ClientTimeout(total=None,sock_connect=12,sock_read=25)) as s:
        lat=[];gate=asyncio.Semaphore(100);start=time.perf_counter()
        async def connect(i):
            async with gate:
                t=time.perf_counter();r=await s.get(BASE+'/api/events',headers={'CF-Connecting-IP':ip(i)});assert r.status==200,(i,r.status);d=await event(r);lat.append(time.perf_counter()-t);return r,d
        opened=await asyncio.gather(*(connect(i) for i in range(N)));print('connections',N,'total s',round(time.perf_counter()-start,3),'ms',stats(lat),flush=True)
        latest=await event(opened[-1][0],'tick');print('tick',latest,flush=True)
        attempt=latest['attempt'];start=time.perf_counter();lat=[];lens=[];statuses={}
        async def search(i):
            async with gate:
                t=time.perf_counter();q=QUERIES[i%len(QUERIES)]
                async with s.get(BASE+'/api/search',params={'q':q,'attempt':attempt},headers={'CF-Connecting-IP':ip(i)}) as r:
                    data=await r.read();lat.append(time.perf_counter()-t);lens.append(len(data));statuses[r.status]=statuses.get(r.status,0)+1
        await asyncio.gather(*(search(i) for i in range(N)));print('search',N,'total s',round(time.perf_counter()-start,3),'ms',stats(lat),'bytes mean',round(statistics.mean(lens)),statuses,flush=True)
        async def boundary(r,d):
            while True:
                x=await event(r)
                if x['phase']=='results' and x['attempt']>=attempt:return max(0,time.time()*1000-x['result']['started'])/1000
        times=await asyncio.gather(*(boundary(*r) for r in opened));print('results delivery ms from result started',stats(times),flush=True)
        for r,d in opened:r.close()
asyncio.run(main())
