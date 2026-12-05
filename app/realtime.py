"""Single-process asynchronous HTTP/SSE transport. All game DB work is serialized.
SSE writes never hold the game lock; one latest state and one tick per connection.
"""
import asyncio, heapq, itertools, base64, collections, concurrent.futures, gzip, hashlib, hmac, json, logging, os, re, secrets, threading, time, subprocess, sys, shutil, sqlite3
from pathlib import Path
from aiohttp import web, ClientSession, ClientTimeout, TCPConnector, ClientError
from app.security import Security, digest, canonical_device_signal, device_group
from app.import_dictionary import norm
from app.server import now, QueryBudgetExceeded, parse_start_at
from app.analytics import configure_analytics
from app.seo import SEO
from app.operations import control
from app.health import write_status

ROOT=Path(__file__).resolve().parents[1]

def dump(x):return json.dumps(x,ensure_ascii=False,separators=(',',':')).encode()
def frame(event,data):return b'event: '+event.encode()+b'\ndata: '+dump(data)+b'\n\n'
class StatePacket:
    """A full snapshot with bounded, shared encodings against the last written state."""
    sequence=itertools.count()
    def __init__(self,data):
        self.data=data;self.full=frame('state',data);self.serial=next(self.sequence);self.deltas={}
    def encode(self,previous):
        if previous is None:return self.full
        if previous.serial in self.deltas:return self.deltas[previous.serial]
        old,new=previous.data,self.data
        changes={k:v for k,v in new.items() if k!='history' and (k not in old or old[k]!=v)}
        removed=[k for k in old if k not in new]
        patch={'s':changes}
        if removed:patch['d']=removed
        if 'history' in new and old.get('history')!=new['history']:
            a,b=old.get('history',[]),new['history']
            overlap=min(len(a),len(b))
            while overlap and a[-overlap:]!=b[:overlap]:overlap-=1
            patch['h']=[len(a)-overlap,b[overlap:]]
        delta=frame('delta',patch)
        payload=delta if len(delta)<len(self.full) else self.full
        if len(self.deltas)<32:self.deltas[previous.serial]=payload
        return payload

class Busy(Exception):pass
class PriorityLock:
    """Writer gate: scheduler outranks queued votes; never interrupts an active transaction."""
    def __init__(self):self.held=False;self.waiters=[];self.sequence=0
    async def acquire(self,priority=1):
        if not self.held:self.held=True;return
        self.sequence+=1;f=asyncio.get_running_loop().create_future();heapq.heappush(self.waiters,(priority,self.sequence,f))
        try:await f
        except BaseException:
            if f.done() and not f.cancelled():self.release()
            else:f.cancel()
            raise
    def release(self):
        while self.waiters:
            _,_,f=heapq.heappop(self.waiters)
            if not f.done():f.set_result(None);return
        self.held=False
    async def __aenter__(self):await self.acquire();return self
    async def __aexit__(self,*args):self.release()
    from contextlib import asynccontextmanager
    @asynccontextmanager
    async def at(self,priority):
        await self.acquire(priority)
        try:yield
        finally:self.release()


def limit(name,default,minimum=1,maximum=1000000):
    value=int(os.getenv(name,str(default)))
    if not minimum<=value<=maximum:raise RuntimeError(f"Invalid {name}")
    return value
class Stream:
    def __init__(self,client,group,network=None):
        self.client=client;self.group=group;self.network=network or group;self.wake=asyncio.Event();self.state=None;self.tick=None
    def push(self,data,full=False):
        if full:self.state=data;self.tick=None
        else:self.tick=data
        self.wake.set()

class Hub:
    def __init__(self,g,sec):
        self.g=g;self.sec=sec;self.g.live_count=0;self.lock=PriorityLock();self.executor=concurrent.futures.ThreadPoolExecutor(max_workers=1,thread_name_prefix='game-db')
        self.verify_limit=limit('MAX_TURNSTILE_INFLIGHT',128,1,1024);self.verifying=0;self.verify_session=None;self.pending=0
        self.read_limit=limit('MAX_DB_READ_QUEUE',64,1,256);self.vote_limit=limit('MAX_VOTE_INFLIGHT',256,1,2048);self.pending_groups=set();self.pending_clients=set();self.pending_tokens=set();self.last_scheduler_ok=time.monotonic();self.last_metrics_log=time.monotonic();self.metrics=collections.Counter();self.search_tasks={};self.history_pending=0;self.history_limit=limit("MAX_HISTORY_QUEUE",8,1,64);self.history_executor=concurrent.futures.ThreadPoolExecutor(max_workers=2,thread_name_prefix="history-db")
        self.search_executor=concurrent.futures.ThreadPoolExecutor(max_workers=limit("SEARCH_WORKERS",4,1,16),thread_name_prefix="search-db");self.admit_limit=limit("MAX_ADMIT_INFLIGHT",64,1,128);self.admitting=set();self.admit_tokens=set();self.admit_used=collections.OrderedDict();self.admit_session=None;self.impaired_attempt=None;self.persisted_impairment=None;self.min_free=limit("MIN_FREE_MIB",256,1,1048576)*1024*1024;self.last_disk_check=0;self.disk_ok=True;self.disk_free=0;self.stream_ttl=limit("STREAM_TTL",900,30,3600);self.streams=set();self.groups=collections.defaultdict(set);self.networks=collections.defaultdict(set);self.clients=collections.defaultdict(set);self.fallback=collections.OrderedDict()
        self.max_streams=limit('MAX_STREAMS',10000,1,100000);self.max_per_ip=limit('MAX_STREAMS_PER_IP',8,1,256);self.max_per_client=limit('MAX_STREAMS_PER_CLIENT',2,1,16);self.max_fallback=limit('MAX_FALLBACK_GROUPS',1000,1,100000)
        self.health_id=secrets.token_hex(8);self.last_health_write=0;self.common=None;self.votes={};self.words={};self.counts={};self.ips=set();self.cache=collections.OrderedDict();self.history_cache=collections.OrderedDict();self.sent_count=-1;self.last_tick=0
    def count(self):return len(self.groups)+len(self.fallback)
    def load_level(self):
        if not self.disk_ok or time.monotonic()-self.last_scheduler_ok>5:return 3
        if self.verifying>=max(1,self.verify_limit*3//4) or self.pending>=max(4,self.vote_limit//2) or len(self.search_tasks)>=max(2,self.read_limit*3//4):return 2
        if len(self.streams)>=self.max_streams*.85 or len(self.search_tasks)>=max(2,self.read_limit//2):return 1
        return 0
    def impairment(self):
        if self.common and self.common['phase']=='vote':self.impaired_attempt=self.common['attempt']

    def prune(self):
        t=time.monotonic()
        while self.fallback and next(iter(self.fallback.values()))<=t:self.fallback.popitem(last=False)
    def ipkey(self,group):return self.g.ip_key(self.common['attempt'],group)
    def blocked(self,group):return any(k in self.ips for k in self.g.ip_keys(self.common['attempt'],group))
    def data(self,client,group):
        k=self.votes.get(client);w=self.words.get(k);personal={'w':w,'n':self.counts[k]} if w and self.common['phase']=='results' else None
        return dict(self.common,serverTime=now(),participants=self.count(),voted=w,personal=personal,ipBlocked=bool(not w and self.ips and self.blocked(group)),turnstileSiteKey=self.sec.sitekey)
    def broadcast(self):
        # Serialize identical payloads once, not once per viewer. Private data never crosses clients.
        frames={};count=self.count();t=now();common=dict(self.common,serverTime=t,participants=count,turnstileSiteKey=self.sec.sitekey)
        for s in self.streams:
            k=self.votes.get(s.client);blocked=bool(not k and self.ips and self.blocked(s.group));key=(k,blocked)
            if key not in frames:
                w=self.words.get(k);personal={'w':w,'n':self.counts[k]} if w and common['phase']=='results' else None
                frames[key]=StatePacket(dict(common,voted=w,personal=personal,ipBlocked=blocked))
            s.push(frames[key],True)
        self.sent_count=count;self.last_tick=time.monotonic()
    def sync_game(self,fn,args,kwargs,count):
        self.g.live_count=count;
        if self.impaired_attempt is not None and self.impaired_attempt!=self.persisted_impairment:
            a=self.impaired_attempt;self.g.mark_impaired(a);self.persisted_impairment=a
        self.g.advance();result=None;error=None
        try:
            if fn:result=fn(*args,**kwargs)
        except Exception as e:error=e
        s=self.g.s();ctl=control(self.g.db,now());key=(s['attempt'],s['phase'],s['deadline'],ctl['revision'],ctl['maintenance']);current=(self.common['attempt'],self.common['phase'],self.common['deadline'],self.common.get('revision'),self.common.get('maintenance')) if self.common else None
        return result,error,self.g.snapshot() if key!=current else None
    async def run(self,fn=None,*args,priority=False,**kwargs):
        if not priority and self.pending>=self.read_limit:raise Busy()
        self.pending+=1
        try:
            async with self.lock.at(0 if fn is None else 1 if priority else 2):
                result,error,snap=await asyncio.get_running_loop().run_in_executor(self.executor,self.sync_game,fn,args,kwargs,self.count())
                if snap:
                    self.common,self.votes,self.words,self.counts,self.ips=snap;self.cache.clear();self.history_cache.clear();self.broadcast()
                if error:raise error
                return result
        finally:self.pending-=1
    async def search(self,q,a):
        c=self.common;key=(a,norm(q),c.get('revision',0))
        if c.get('maintenance') or c['attempt']!=a or c['phase']!='vote' or now()>=c['deadline']:
            return {'options':[],'message':'ラウンドが変わりました'}
        if key in self.cache:
            self.metrics['search_cache_hit']+=1;self.cache.move_to_end(key);return self.cache[key]
        if key in self.search_tasks:
            self.metrics['search_coalesced']+=1;return await asyncio.shield(self.search_tasks[key])
        if self.load_level()==3 or (self.load_level()>=2 and self.verifying>=max(1,self.verify_limit*3//4)) or len(self.search_tasks)>=self.read_limit:raise Busy()
        async def query():
            try:
                minimum=c['cycle']-1
                from functools import partial
                res=await asyncio.get_running_loop().run_in_executor(self.search_executor,partial(self.g.search,key[1],a,isolated=True,minimum=minimum))
                if self.common.get('maintenance') or self.common.get('revision')!=c.get('revision') or self.common['attempt']!=a or self.common['phase']!='vote' or now()>=c['deadline']:return {'options':[],'message':'ラウンドが変わりました'}
                if self.common['attempt']==a and self.common['phase']=='vote' and len(dump(res))<=16384:
                    self.cache[key]=res
                    if len(self.cache)>4096:self.cache.popitem(last=False)
                return res
            finally:self.search_tasks.pop(key,None)
        task=asyncio.create_task(query());self.search_tasks[key]=task
        # Retrieve exceptions even when all requesting clients disconnect.
        task.add_done_callback(lambda t: None if t.cancelled() else t.exception())
        return await asyncio.shield(task)
    async def history(self,q,page,cursor=False):
        key=(q,page,self.common['attempt'],self.common['phase'],cursor)
        if key in self.history_cache:
            self.history_cache.move_to_end(key);return self.history_cache[key]
        if self.load_level()>=2 or self.history_pending>=self.history_limit:raise Busy()
        self.history_pending+=1
        try:res=await asyncio.get_running_loop().run_in_executor(self.history_executor,self.g.history_cursor if cursor else self.g.history,q,page)
        finally:self.history_pending-=1
        if key[2:4]==(self.common['attempt'],self.common['phase']) and len(dump(res))<=65536:
            self.history_cache[key]=res
            if len(self.history_cache)>128:self.history_cache.popitem(last=False)
        return res
    async def verify(self,token,ip,action="vote"):
        if not self.sec.enabled:return self.sec.dev
        if not isinstance(token,str) or not 1<=len(token)<=2048:return False
        if action=="vote":
            if self.verifying>=self.verify_limit:self.impairment();raise Busy()
            self.verifying+=1
        try:
            payload={'secret':self.sec.secret,'response':token,'remoteip':ip}
            async with (self.verify_session if action=="vote" else self.admit_session).post('https://challenges.cloudflare.com/turnstile/v0/siteverify',json=payload,allow_redirects=False,headers={'Accept-Encoding':'identity'},auto_decompress=False) as res:
                if res.status!=200:
                    self.metrics['verification_service_error']+=1
                    if action=="vote":self.impairment()
                    return False
                if getattr(res,'headers',{}).get('Content-Encoding','identity').lower()!='identity':return False
                body=bytearray()
                async for chunk in res.content.iter_chunked(8192):
                    body.extend(chunk)
                    if len(body)>65536:return False
                result=json.loads(body)
                if action=="vote" and isinstance(result,dict) and "internal-error" in result.get("error-codes",[]):self.impairment()
                return self.sec.valid_result(result,action)
        except (ClientError,asyncio.TimeoutError):
            self.metrics['verification_service_error']+=1
            if action=="vote":self.impairment()
            return False
        except (ValueError,TypeError):return False
        finally:
            if action=="vote":self.verifying-=1
    async def admit(self,group,ip,token):
        if not isinstance(token,str) or not 1<=len(token)<=2048:raise PermissionError()
        key=hashlib.sha256(token.encode()).digest();t=time.monotonic()
        while self.admit_used and next(iter(self.admit_used.values()))<=t:self.admit_used.popitem(last=False)
        if key in self.admit_used:raise PermissionError()
        if len(self.admit_used)>=20000:raise Busy()
        if self.load_level()>=2 or len(self.admitting)>=self.admit_limit or group in self.admitting or key in self.admit_tokens:raise Busy()
        self.admitting.add(group);self.admit_tokens.add(key)
        try:
            if not await self.verify(token,ip,"connect"):raise PermissionError()
            self.admit_used[key]=time.monotonic()+300
        finally:self.admitting.discard(group);self.admit_tokens.discard(key)

    async def vote(self,client,attempt,word,group,ip,token):
        # Reserve before hitting SQLite or the external verification service.
        # Do not let duplicate concurrent attempts occupy all verification slots.
        if not self.disk_ok or self.load_level()==3:self.impairment();raise Busy()
        if group in self.pending_groups or client in self.pending_clients:raise Busy()
        if len(self.pending_groups)>=self.vote_limit:self.impairment();raise Busy()
        if self.common.get('maintenance') or self.common['phase']!='vote' or self.common['attempt']!=attempt or now()>=self.common['deadline']:raise ValueError('受付終了')
        if client in self.votes:raise ValueError('投票済みです')
        if self.blocked(group):raise ValueError('この端末からは投票済みです')
        if self.sec.enabled and (not isinstance(token,str) or not 1<=len(token)<=2048):raise web.HTTPForbidden(text='認証に失敗しました。もう一度お試しください')
        token_key=hashlib.sha256(token.encode()).digest() if self.sec.enabled else None
        if token_key is not None and token_key in self.pending_tokens:raise Busy()
        self.pending_groups.add(group);self.pending_clients.add(client)
        if token_key is not None:self.pending_tokens.add(token_key)
        try:
            await self.run(self.g.validate_vote,client,attempt,word,group,priority=True)
            if not await self.verify(token,ip):
                self.metrics['verification_rejected']+=1
                raise web.HTTPForbidden(text='認証に失敗しました。もう一度お試しください')
            async with self.lock.at(1):
                result,error,snap=await asyncio.get_running_loop().run_in_executor(self.executor,self.sync_game,self.g.vote,(client,attempt,word,group,token if self.sec.enabled else None),{},self.count())
                if snap:self.common,self.votes,self.words,self.counts,self.ips=snap;self.cache.clear();self.history_cache.clear();self.broadcast()
                if error:raise error
                self.metrics['votes_accepted']+=1
                if self.common['attempt']==attempt and self.common['phase']=='vote':
                    w=result['voted'];self.votes[client]=w['id'];self.words[w['id']]=w;self.counts[w['id']]=self.counts.get(w['id'],0)+1;self.ips.add(self.ipkey(group))
                    for s in self.groups.get(group,set())|self.clients.get(client,set()):s.push(StatePacket(self.data(s.client,s.group)),True)
                return dict(result,turnstileSiteKey=self.sec.sitekey)
        finally:
            self.pending_groups.discard(group);self.pending_clients.discard(client);self.pending_tokens.discard(token_key)
    async def ticker(self):
        while True:
            try:
                self.prune();t=time.monotonic()
                if t-self.last_disk_check>=10:
                    self.disk_free=shutil.disk_usage(self.g.state_path.parent).free
                    self.disk_ok=self.disk_free>=self.min_free;self.last_disk_check=t
                if not self.disk_ok:self.impairment()
                await self.run(priority=True);self.last_scheduler_ok=time.monotonic()
                t=time.monotonic();count=self.count()
                if t-self.last_health_write>=15:
                    try:
                        await asyncio.to_thread(write_status,self.g.state_path.parent,'game',{'instance':self.health_id,'streams':len(self.streams),'max_streams':self.max_streams,'fallback_groups':len(self.fallback),'participants':count,'disk_free':self.disk_free,'disk_ok':self.disk_ok,'phase':self.common['phase'],'attempt':self.common['attempt'],'deadline':self.common['deadline'],'maintenance':self.common.get('maintenance',False),'counters':dict(self.metrics)})
                    except OSError:logging.exception('health snapshot failed')
                    self.last_health_write=t
                if t-self.last_metrics_log>=60:
                    logging.info('health streams=%d participants=%d db_pending=%d verifying=%d counters=%s',len(self.streams),count,self.pending,self.verifying,dict(self.metrics));self.last_metrics_log=t
                if (count!=self.sent_count and t-self.last_tick>=5) or t-self.last_tick>=10:
                    payload=frame('tick',{'participants':count,'serverTime':now(),'attempt':self.common['attempt'],'phase':self.common['phase']})
                    for s in self.streams:s.push(payload)
                    self.sent_count=count;self.last_tick=t
            except Exception:self.metrics['scheduler_errors']+=1;logging.exception('scheduler failed')
            await asyncio.sleep(.25 if self.common.get('maintenance') and self.common['phase'] in ('paused','waiting') else max(.025,min(.25,(self.common['deadline']-now())/1000)))
    def register(self,s):
        if self.load_level()>=2:raise Busy()
        if len(self.streams)>=self.max_streams or len(self.networks.get(s.network,()))>=self.max_per_ip or len(self.clients.get(s.client,()))>=self.max_per_client:raise Busy()
        self.streams.add(s);self.groups[s.group].add(s);self.networks[s.network].add(s);self.clients[s.client].add(s);self.fallback.pop(s.group,None)
    def unregister(self,s):
        self.streams.discard(s)
        for index,k in ((self.groups,s.group),(self.networks,s.network),(self.clients,s.client)):
            if k in index:
                index[k].discard(s)
                if not index[k]:del index[k]

class App:
    def __init__(self,g,sec):
        self.hub=Hub(g,sec);self.sec=sec;self.g=g
        self.max_requests=limit("MAX_HTTP_INFLIGHT",512,1,10000);self.active_requests=0;self.active_votes=0;self.active_admit=0
        self.global_limits={"/api/admit":(limit("ADMIT_BURST",160),limit("ADMIT_RPS",80)),"/api/search":(limit("SEARCH_BURST",1500),limit("SEARCH_RPS",1000)),"/api/history":(limit("HISTORY_BURST",40),limit("HISTORY_RPS",20)),"/api/vote":(limit("VOTE_BURST",1000),limit("VOTE_RPS",500)),"/api/events":(limit("SSE_CONNECT_BURST",400),limit("SSE_CONNECT_RPS",200)),"/api/state":(limit("STATE_BURST",1500),limit("STATE_RPS",1000))}
        self.allowed_hosts={x.strip().lower() for x in os.getenv("ALLOWED_HOSTS","").split(",") if x.strip()}
        self.seo=SEO(sec);self.public_resources=self.seo.resources(ROOT/'static')
        template=(ROOT/'static/index.html').read_bytes()
        initial=g.s()
        if initial['phase']=='waiting':template=template.replace(b'data-start-at="0"',f'data-start-at="{initial["deadline"]}"'.encode(),1)
        raw,ga_enabled=configure_analytics(self.seo.render(template));self.html=raw;self.compressed=gzip.compress(raw,compresslevel=9,mtime=0)
        try:
            import brotli
            self.brotli=brotli.compress(raw,quality=9)
        except ImportError:self.brotli=None
        self.etag='W/"'+hashlib.sha256(raw).hexdigest()[:24]+'"'
        hashes=['\'sha256-'+base64.b64encode(hashlib.sha256(m).digest()).decode()+'\'' for m in re.findall(rb'<script(?: type="application/ld\+json")?>(.*?)</script>',raw,re.S)]
        self.headers={'X-Content-Type-Options':'nosniff','Referrer-Policy':'strict-origin-when-cross-origin','X-Frame-Options':'DENY','Content-Security-Policy':"default-src 'self'; script-src 'self' "+' '.join(hashes)+" https://challenges.cloudflare.com; style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; font-src 'self' https://fonts.gstatic.com; frame-src https://challenges.cloudflare.com; connect-src 'self' https://challenges.cloudflare.com; img-src 'self' data:; object-src 'none'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'"}
        self.headers.update({'Permissions-Policy':'camera=(), microphone=(), geolocation=(), payment=(), usb=()', 'X-Permitted-Cross-Domain-Policies':'none'})
        if getattr(sec,'origin','').startswith('https://'):self.headers['Strict-Transport-Security']='max-age=31536000'
        if ga_enabled:
            csp=self.headers['Content-Security-Policy']
            csp=csp.replace('https://challenges.cloudflare.com; style-src','https://challenges.cloudflare.com https://www.googletagmanager.com; style-src',1)
            csp=csp.replace("connect-src 'self' https://challenges.cloudflare.com;", "connect-src 'self' https://challenges.cloudflare.com https://*.google-analytics.com https://*.analytics.google.com https://www.googletagmanager.com https://*.google.com;")
            csp=csp.replace("img-src 'self' data:;", "img-src 'self' data: https://*.google-analytics.com https://www.googletagmanager.com;")
            self.headers['Content-Security-Policy']=csp
    def identity(self,req):
        v=req.cookies.get('sid','')
        if re.fullmatch(r'[a-f0-9]{48}\.[a-f0-9]{64}',v):
            sid,mac=v.split('.')
            if hmac.compare_digest(mac,digest(self.g.secret,'sid',sid)):return sid,None
        sid=secrets.token_hex(24);return sid,sid+'.'+digest(self.g.secret,'sid',sid)
    def cookie(self,res,value):
        if value:res.set_cookie('sid',value,path='/',httponly=True,samesite='Strict',max_age=31536000,secure=os.getenv('SECURE_COOKIE','1' if self.sec.enabled else '0')=='1')
        return res
    def admission(self,req,client,group):
        value=req.cookies.get('admission','')
        if re.fullmatch(r'[0-9]{1,12}\.[a-f0-9]{64}\.[a-f0-9]{64}',value):
            exp,signal,mac=value.split('.')
            if int(time.time())<int(exp)<=int(time.time())+3600 and hmac.compare_digest(mac,digest(self.g.secret,'admission-device',f'{client}:{group}:{exp}:{signal}')):return signal
        # Existing leases must be renewed; development fixtures can still use the legacy path.
        return '' if self.sec.dev and not req.headers.get('X-Shiritori-Device') else None
    def grant(self,res,client,group,signal):
        exp=str(int(time.time())+1800);value=exp+'.'+signal+'.'+digest(self.g.secret,'admission-device',f'{client}:{group}:{exp}:{signal}')
        res.set_cookie('admission',value,path='/',httponly=True,secure=not self.sec.dev,samesite='Strict',max_age=1800)
        return res
    def reply(self,status,data):
        headers=dict(self.headers,**{'Cache-Control':'no-store','X-Robots-Tag':'noindex'})
        if status in (429,503):headers['Retry-After']='1'
        return web.Response(status=status,body=dump(data),content_type='application/json',headers=headers)
    def peer(self,req):return req.transport.get_extra_info('peername')[0]
    async def request(self,req):
        p=req.path;post=req.method=='POST';h=self.hub;sec=self.sec;cookie=None;admitted=False;vote_admitted=False;admit_admitted=False
        try:
            if req.method not in ('GET','HEAD','POST') or (req.method=='HEAD' and p not in ('/','/api/health','/healthz') and p not in self.public_resources):return self.reply(405,{'error':'method not allowed'})
            peer=self.peer(req)
            if p=='/api/health' and not post and peer in ('127.0.0.1','::1') and not req.headers.getall('CF-Connecting-IP',[]):
                ok=time.monotonic()-h.last_scheduler_ok<10 and h.common is not None and h.disk_ok
                return self.reply(200 if ok else 503,{'ok':ok})
            if len(req.raw_path)>8192:return self.reply(414,{'error':'URI too long'})
            if len(req.headers.getall('Host',[]))!=1 or (self.allowed_hosts and req.host.lower() not in self.allowed_hosts):raise PermissionError()
            if req.headers.get('Upgrade') or 'upgrade' in req.headers.get('Connection','').lower().split(','):return self.reply(400,{'error':'upgrade not supported'})
            if req.headers.get('Content-Encoding','identity').lower()!='identity':return self.reply(415,{'error':'unsupported content encoding'})
            # aiohttp CIMultiDict uses getall, Security expects email.Message's get_all.
            class Headers:
                def get_all(self,k):return req.headers.getall(k,[])
            ip=sec.address(peer,Headers());group=sec.group(ip)
            if p=='/healthz' and not post:
                if not sec.allow((group,'healthz'),10,1,guest=True):raise Busy()
                c=h.common
                ok=bool(c and time.monotonic()-h.last_scheduler_ok<10 and h.disk_ok and (c.get('maintenance') or c['phase']=='paused' or now()<c['deadline']+2000))
                return self.reply(200 if ok else 503,{'ok':ok})
            if not post and p in self.public_resources:
                if not sec.allow((group,'public-assets'),60,6,guest=True):raise Busy()
                body,kind,etag,age=self.public_resources[p]
                headers=dict(self.headers,**{'Cache-Control':f'public, max-age={age}','ETag':etag})
                if p=='/manifest.json':headers['X-Robots-Tag']='noindex'
                if kind=='text/html' and not self.seo.indexable:headers['X-Robots-Tag']='noindex';headers['Cache-Control']='no-store'
                if req.headers.get('If-None-Match')==etag:return web.Response(status=304,headers=headers)
                return web.Response(body=body,content_type=kind,charset='utf-8' if kind=='text/html' else None,headers=headers)
            if not post and p=='/':
                if not sec.allow((group,'html'),30,3,guest=True):raise Busy()
                headers=dict(self.headers,**{'Cache-Control':'public, max-age=300, stale-while-revalidate=60','ETag':self.etag,'Vary':'Accept-Encoding'})
                if not self.seo.indexable:headers['X-Robots-Tag']='noindex';headers['Cache-Control']='no-store'
                if req.headers.get('If-None-Match')==self.etag:return web.Response(status=304,headers=headers)
                accepted={}
                for x in req.headers.get('Accept-Encoding','').lower().split(','):
                    parts=x.split(';');quality=1.0
                    for param in parts[1:]:
                        if param.strip().startswith('q='):
                            try:quality=float(param.strip()[2:])
                            except ValueError:quality=0
                    accepted[parts[0].strip()]=max(0,min(1,quality))
                br=accepted.get('br',accepted.get('*',0)) if self.brotli else 0;gz=accepted.get('gzip',accepted.get('*',0))
                content=self.html
                if br>0 and br>=gz:headers['Content-Encoding']='br';content=self.brotli
                elif gz>0:headers['Content-Encoding']='gzip';content=self.compressed
                return web.Response(body=content,content_type='text/html',charset='utf-8',headers=headers)
            if not p.startswith('/api/'):return self.reply(404,{'error':'not found'})
            if p not in self.global_limits:return self.reply(404,{'error':'not found'})
            if post and p not in ('/api/vote','/api/admit'):return self.reply(405,{'error':'method not allowed'})
            if not post and p in ('/api/vote','/api/admit'):return self.reply(405,{'error':'method not allowed'})
            if req.headers.get('Sec-Fetch-Site')=='cross-site':raise PermissionError()
            client,cookie=self.identity(req);admitted_session=self.admission(req,client,group)
            guest=admitted_session is None
            vote_group=device_group(group,admitted_session)
            if p not in ('/api/state','/api/admit') and guest:return self.reply(403,{'error':'接続認証が必要です','admissionRequired':True})
            limits={'/api/admit':(3,.1),'/api/events':(8,.5),'/api/state':(15,1 if guest else 2),'/api/search':(15,3),'/api/history':(10,.5),'/api/vote':(6,.5)}
            if not sec.allow((group,'all'),120,10,guest=guest) or not sec.allow((group,p),*limits[p],guest=guest):raise Busy()
            # Use the signed session ID, not user-supplied attempt or device hints.
            # Charge cache hits too; keep guest traffic outside the session table.
            if not guest:
                if p=='/api/search' and not sec.allow_session(client,p,30,attempt=h.common['attempt']):raise Busy()
                if p=='/api/history' and not sec.allow_session(client,p,20):raise Busy()
                if p=='/api/state' and not sec.allow_session(client,p,60):raise Busy()
            if p=='/api/vote':
                if self.active_votes>=h.vote_limit:h.impairment();raise Busy()
                self.active_votes+=1;vote_admitted=True
            elif p=='/api/admit':
                if self.active_admit>=h.admit_limit:raise Busy()
                self.active_admit+=1;admit_admitted=True
            elif p!='/api/events' and not guest:
                if self.active_requests>=self.max_requests:raise Busy()
                self.active_requests+=1;admitted=True
            if post:
                if req.headers.get('X-Shiritori')!='1' or req.content_type!='application/json':raise PermissionError()
                if sec.origin and req.headers.get('Origin')!=sec.origin:raise PermissionError()
                if req.headers.get('Transfer-Encoding') or not req.content_length or req.content_length>8192:return self.reply(413,{'error':'invalid body'})
                b=await asyncio.wait_for(req.json(),timeout=3)
                if p=='/api/admit':
                    if not isinstance(b,dict) or not isinstance(b.get('token'),str) or not 1<=len(b['token'])<=2048:raise ValueError('invalid token')
                    signal=digest(self.g.secret,'device-signal',canonical_device_signal(b.get('fingerprint')))
                    if not sec.allow_global(p,*self.global_limits[p]):raise Busy()
                    await h.admit(group,ip,b['token']);return self.cookie(self.grant(self.reply(200,{'ok':True}),client,group,signal),cookie)
                if not isinstance(b,dict) or type(b.get('attempt')) is not int or not 1<=b['attempt']<=2**53-1 or not isinstance(b.get('id'),str):raise ValueError('invalid vote')
                attempt=b['attempt'];word=b['id']
                if not 1<=len(word)<=2048:raise ValueError('invalid word')
                if h.common.get('maintenance') or h.common['phase']!='vote' or h.common['attempt']!=attempt or now()>=h.common['deadline']:raise ValueError('受付終了')
                if client in h.votes:raise ValueError('投票済みです')
                if h.blocked(vote_group):raise ValueError('この端末からは投票済みです')
                if vote_group in h.pending_groups or client in h.pending_clients:raise Busy()
                token=b.get('token')
                if sec.enabled and (not isinstance(token,str) or not 1<=len(token)<=2048):raise web.HTTPForbidden(text='認証に失敗しました。もう一度お試しください')
                if not sec.allow_global(p,*self.global_limits[p]):h.impairment();raise Busy()
                res=self.reply(200,await h.vote(client,attempt,word,vote_group,ip,token))
            elif p=='/api/events' and req.method=='GET':
                if not sec.allow_global(p,*self.global_limits[p]):raise Busy()
                network=sec.stream_group(ip)
                if network!=group and not sec.allow((network,'sse-network'),8,.5):raise Busy()
                return await self.events(req,client,vote_group,cookie,network)
            elif p=='/api/state':
                if not sec.allow_global(p if not guest else 'guest-state',*(self.global_limits[p] if not guest else (400,200))):raise Busy()
                if guest:
                    # Public snapshot only: never register presence or consult private votes
                    # before admission. Keep the existing guest-specific rate limits.
                    preview=dict(h.common,serverTime=now(),participants=h.count(),
                                 voted=None,personal=None,ipBlocked=False)
                    return self.cookie(self.reply(200,{'admissionRequired':True,'turnstileSiteKey':sec.sitekey,'preview':preview}),cookie)
                h.prune()
                if vote_group not in h.groups:
                    if h.load_level()>=2 and vote_group not in h.fallback:raise Busy()
                    if vote_group not in h.fallback and len(h.fallback)>=h.max_fallback:raise Busy()
                    h.fallback[vote_group]=time.monotonic()+15;h.fallback.move_to_end(vote_group)
                if not h.common.get('maintenance') and now()>=h.common['deadline']:raise Busy()
                res=self.reply(200,h.data(client,vote_group))
            elif p=='/api/search':
                q=req.query.get('q','');a=int(req.query.get('attempt','0'))
                if len(q)>512 or not 1<=a<=2**53-1:raise ValueError('invalid search')
                q=norm(q)
                if not q or not re.fullmatch('[ぁ-ゖゝゞー]+',q):return self.reply(200,{'options':[],'message':'一致する言葉がありません'})
                if not sec.allow_global(p,*self.global_limits[p]):raise Busy()
                res=self.reply(200,await h.search(q,a))
            elif p=='/api/history':
                q=req.query.get('q','');before=int(req.query.get('before','0'))
                if len(q)>512 or not 0<=before<2**63-1:raise ValueError('invalid history')
                if not sec.allow_global(p,*self.global_limits[p]):raise Busy()
                res=self.reply(200,await h.history(q,before,cursor=True))
            else:res=self.reply(404,{'error':'not found'})
            # Keep dynamic response compression off the event loop; static assets are precompressed.
            return self.cookie(res,cookie)
        except (Busy,QueryBudgetExceeded):
            h.metrics['rate_or_capacity_rejected']+=1
            return self.reply(429,{'error':'アクセスが多すぎます。少し時間をおいてください'})
        except PermissionError:return self.reply(403,{'error':'forbidden'})
        except web.HTTPForbidden as e:return self.reply(403,{'error':e.text})
        except ValueError as e:return self.reply(400,{'error':str(e) if str(e) in ('受付終了','投票済みです','この端末からは投票済みです','投票できない単語です','認証をやり直してください') else '入力が無効です'})
        except (KeyError,TypeError,OverflowError,asyncio.TimeoutError):return self.reply(400,{'error':'入力が無効です'})
        except (ConnectionError,asyncio.CancelledError):raise
        except Exception:h.metrics['http_5xx']+=1;logging.exception('request failed');return self.reply(500,{'error':'server error'})
        finally:
            if admitted:self.active_requests-=1
            if vote_admitted:self.active_votes-=1
            if admit_admitted:self.active_admit-=1
    async def events(self,req,client,group,cookie,network=None):
        h=self.hub;s=Stream(client,group,network);h.register(s)
        try:
            res=web.StreamResponse(headers=dict(self.headers,**{'Content-Type':'text/event-stream; charset=utf-8','Cache-Control':'no-cache, no-store, no-transform','X-Accel-Buffering':'no','X-Robots-Tag':'noindex'}));self.cookie(res,cookie)
            await asyncio.wait_for(res.prepare(req),5)
            s.push(StatePacket(h.data(client,group)),True)
            compact=req.query.get('v')=='2';previous=None
            expires=time.monotonic()+h.stream_ttl*(.8+secrets.randbelow(200)/1000)
            if not self.sec.dev:expires=min(expires,time.monotonic()+max(0,int(req.cookies["admission"].split(".")[0])-time.time()))
            if req.transport:req.transport.set_write_buffer_limits(high=65536,low=16384)
            while time.monotonic()<expires:
                remaining=expires-time.monotonic()
                try:await asyncio.wait_for(s.wake.wait(),min(15,max(0,remaining)))
                except asyncio.TimeoutError:
                    if time.monotonic()>=expires:break
                    raise
                if time.monotonic()>=expires:break
                s.wake.clear();state,tick=s.state,s.tick;s.state=s.tick=None
                for packet in (state,tick):
                    if packet:
                        remaining=expires-time.monotonic()
                        if remaining<=0:break
                        is_state=isinstance(packet,StatePacket)
                        payload=packet.encode(previous if compact else None) if is_state else packet
                        await asyncio.wait_for(res.write(payload),min(5,remaining))
                        h.metrics['sse_payload_bytes']+=len(payload)
                        if is_state:
                            h.metrics['sse_full_state_bytes']+=len(packet.full)
                            h.metrics['sse_state_bytes']+=len(payload)
                            # Never base a delta on a queued snapshot that was overwritten or not written.
                            if compact:previous=packet
        except asyncio.TimeoutError:
            h.metrics['sse_timeout']+=1
            if req.transport:req.transport.abort()
        except ConnectionError:
            if req.transport:req.transport.abort()
        finally:h.unregister(s)
        return res
    def build(self):
        app=web.Application(client_max_size=8192,handler_args={'auto_decompress':False,'max_line_size':8190,'max_field_size':8190});app.router.add_route('*','/{path:.*}',self.request)
        async def lifecycle(app):
            async with ClientSession(connector=TCPConnector(limit=self.hub.verify_limit,ttl_dns_cache=300,keepalive_timeout=30),timeout=ClientTimeout(total=4)) as session:
                self.hub.verify_session=session
                self.hub.admit_session=ClientSession(connector=TCPConnector(limit=self.hub.admit_limit,ttl_dns_cache=300),timeout=ClientTimeout(total=4))
                await self.hub.run(priority=True);task=asyncio.create_task(self.hub.ticker())
                try:yield
                finally:
                    task.cancel();await asyncio.gather(task,return_exceptions=True)
                    if self.hub.search_tasks:await asyncio.gather(*list(self.hub.search_tasks.values()),return_exceptions=True)
                    await self.hub.admit_session.close();self.hub.executor.shutdown(wait=True);self.hub.history_executor.shutdown(wait=True);self.hub.search_executor.shutdown(wait=True)
        app.cleanup_ctx.append(lifecycle);return app

def main(Game):
    logging.basicConfig(level=logging.INFO);sec=Security()
    os.umask(0o077)
    if not sec.dev:
        from importlib.metadata import version
        for package,minimum in [('aiohttp',(3,14,5)),('brotli',(1,2,1))]:
            installed=version(package);match=re.match(r'^(\d+)\.(\d+)\.(\d+)(?:$|[.+-])',installed)
            if not match or tuple(map(int,match.groups()))<minimum:raise RuntimeError(f'Unsafe or unsupported {package} version; run pip install -r requirements.txt')
        if not os.getenv('ALLOWED_HOSTS'):os.environ['ALLOWED_HOSTS']=sec.hostname
    if sec.dev:logging.warning('ALLOW_UNVERIFIED_VOTES=1: local development only')
    from app.instance_lock import acquire
    state=Path(os.getenv('STATE_DB','data/state.sqlite3'));state.parent.mkdir(parents=True,exist_ok=True)
    lock=acquire(state.with_name(state.name+'.lock'))
    g=Game(os.getenv('DICTIONARY_DB','data/dictionary.sqlite3'),state,skip_unattended=not sec.dev,start_at=parse_start_at(os.getenv('GAME_START_AT','')),seed_shiritori=True)
    state.chmod(0o600)
    if os.getenv('NICO_AUTO_UPDATE','1')=='1':
        updater=subprocess.Popen([sys.executable,'-m','app.update_dictionary',str(g.dictionary),'--schedule'],start_new_session=True)
        import atexit
        atexit.register(lambda:updater.terminate() if updater.poll() is None else None)
    app=App(g,sec)
    if not sec.dev:
        def watchdog():
            while True:
                time.sleep(10)
                if app.hub.common is not None and time.monotonic()-app.hub.last_scheduler_ok>90 and shutil.disk_usage(state.parent).free>=app.hub.min_free:
                    logging.critical('Scheduler stalled for over 90 seconds; exiting for supervisor restart');os._exit(70)
        threading.Thread(target=watchdog,daemon=True,name='watchdog').start()
    try:
        web.run_app(app.build(),host=os.getenv('HOST','127.0.0.1'),port=int(os.getenv('PORT','8000')),access_log=None,handler_cancellation=False,shutdown_timeout=5)
    finally:
        g.db.close();os.close(lock)
