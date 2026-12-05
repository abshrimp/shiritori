"""Origin-side abuse controls. No raw IPs are persisted by the application."""
import hashlib, hmac, ipaddress, json, math, os, threading, time, urllib.request
from collections import OrderedDict, deque
from urllib.parse import urlsplit

class Security:
    def __init__(self):
        self.sitekey=os.getenv('TURNSTILE_SITE_KEY','').strip()
        self.secret=os.getenv('TURNSTILE_SECRET_KEY','').strip()
        self.hostname=os.getenv('TURNSTILE_HOSTNAME','').strip().lower()
        self.origin=os.getenv('PUBLIC_ORIGIN','').rstrip('/')
        if not self.hostname and self.origin:self.hostname=urlsplit(self.origin).hostname or ''
        self.dev=os.getenv('ALLOW_UNVERIFIED_VOTES','0')=='1'
        mode=os.getenv('DEPLOYMENT_MODE','auto')
        if mode not in ('auto','production','development'):raise RuntimeError('Invalid DEPLOYMENT_MODE')
        if self.dev and mode=='production':raise RuntimeError('Production authentication bypass is forbidden')
        if self.dev and self.origin and urlsplit(self.origin).hostname not in ('localhost','127.0.0.1','::1'):raise RuntimeError('Authentication bypass is restricted to local development')
        self.proxies=[ipaddress.ip_network(x.strip(),strict=False) for x in os.getenv('TRUSTED_PROXY_CIDRS','').split(',') if x.strip()]
        self.ipv6_prefix=int(os.getenv('IPV6_VOTE_PREFIX','64'))
        if self.ipv6_prefix not in (64,128):raise RuntimeError('IPV6_VOTE_PREFIX must be 64 or 128')
        if not self.dev and not (self.sitekey and self.secret and self.hostname and self.origin=='https://'+self.hostname):raise RuntimeError('Set TURNSTILE_SITE_KEY, TURNSTILE_SECRET_KEY, TURNSTILE_HOSTNAME and PUBLIC_ORIGIN; for local testing only set ALLOW_UNVERIFIED_VOTES=1')
        if bool(self.sitekey)!=bool(self.secret) or (self.sitekey and not self.hostname):raise RuntimeError('Incomplete Turnstile configuration')
        self.enabled=bool(self.sitekey)
        self.lock=threading.Lock();self.buckets=OrderedDict();self.guest_buckets=OrderedDict();self.global_buckets={};self.bucket_limit=int(os.getenv('RATE_BUCKET_LIMIT','200000'))
        self.session_buckets=OrderedDict()
        if not 1<=self.bucket_limit<=1000000:raise RuntimeError("Invalid RATE_BUCKET_LIMIT")
        if any(n.prefixlen==0 for n in self.proxies):raise RuntimeError("Never trust all proxy addresses")
        if not self.dev and os.getenv("SECURE_COOKIE","1")!="1":raise RuntimeError("Production requires SECURE_COOKIE=1")
    @staticmethod
    def normalize(value):
        ip=ipaddress.ip_address(value)
        if getattr(ip,'scope_id',None):raise ValueError('Invalid IP address')
        return getattr(ip,'ipv4_mapped',None) or ip
    def address(self,peer,headers):
        ip=self.normalize(peer)
        if self.proxies:
            if not any(ip in network for network in self.proxies):raise PermissionError('Untrusted proxy')
            values=headers.get_all('CF-Connecting-IP') or []
            if len(values)!=1:raise PermissionError('Missing or duplicate visitor IP')
            try:ip=self.normalize(values[0].strip())
            except ValueError:raise PermissionError('Invalid visitor IP') from None
        return str(ip)
    def group(self,ip):
        addr=self.normalize(ip)
        return str(ipaddress.ip_network(f'{addr}/{self.ipv6_prefix}',strict=False)) if addr.version==6 else str(addr)
    def stream_group(self,ip):
        addr=self.normalize(ip)
        return str(ipaddress.ip_network(f'{addr}/64',strict=False)) if addr.version==6 else str(addr)
    def allow(self,key,capacity,per_second,*,guest=False):
        t=time.monotonic()
        with self.lock:
            buckets=self.guest_buckets if guest else self.buckets
            ceiling=max(128,self.bucket_limit//8) if guest else self.bucket_limit
            # Guest floods cannot occupy authenticated-user buckets.
            for _ in range(128):
                if not buckets or t-next(iter(buckets.values()))[1]<=120:break
                buckets.popitem(last=False)
            old=buckets.pop(key,None)
            if old is None and len(buckets)>=ceiling:return False
            tokens,last=old or (capacity,t);tokens=min(capacity,tokens+(t-last)*per_second)
            buckets[key]=(max(0,tokens-1) if tokens>=1 else tokens,t)
            return tokens>=1
    def allow_session(self,client,route,capacity,*,attempt=None,period=60):
        """Bounded authenticated-session quotas; attempt is server-derived.
        Search uses one counter per attempt; other routes use sliding windows.
        Expired entries may be pruned, but active quotas are never evicted.
        """
        t=time.monotonic()
        key=(client,route)
        with self.lock:
            buckets=self.session_buckets
            for _ in range(128):
                if not buckets or t-next(iter(buckets.values()))[0]<=120:break
                buckets.popitem(last=False)
            old=buckets.pop(key,None)
            if old is None and len(buckets)>=self.bucket_limit:return False
            if old is None or old[1]!=attempt:
                value=0 if attempt is not None else deque()
            else:value=old[2]
            if attempt is not None:
                allowed=value<capacity
                if allowed:value+=1
            else:
                while value and t-value[0]>=period:value.popleft()
                allowed=len(value)<capacity
                if allowed:value.append(t)
            buckets[key]=(t,attempt,value)
            return allowed

    def allow_global(self,key,capacity,per_second):
        # Separate fixed route buckets: source-IP table exhaustion cannot evict them.
        t=time.monotonic()
        with self.lock:
            tokens,last=self.global_buckets.get(key,(capacity,t));tokens=min(capacity,tokens+(t-last)*per_second)
            self.global_buckets[key]=(tokens-1 if tokens>=1 else tokens,t)
            return tokens>=1
    def valid_result(self,result,action="vote"):
        return isinstance(result,dict) and result.get('success') is True and str(result.get('hostname','')).lower()==self.hostname and result.get('action')==action
    def verify(self,token,ip):
        if not self.enabled:return self.dev
        if not isinstance(token,str) or not 1<=len(token)<=2048:return False
        payload=json.dumps({'secret':self.secret,'response':token,'remoteip':ip}).encode()
        req=urllib.request.Request('https://challenges.cloudflare.com/turnstile/v0/siteverify',data=payload,headers={'Content-Type':'application/json'})
        try:
            with urllib.request.urlopen(req,timeout=4) as response:result=json.loads(response.read(65536))
            return self.valid_result(result)
        except (OSError,ValueError,TypeError,AttributeError):return False

def digest(secret,kind,value):return hmac.new(secret, (kind+'\0'+value).encode(),hashlib.sha256).hexdigest()


def canonical_device_signal(raw):
    """Low-entropy device hints, matching vote's seven-field design."""
    if not isinstance(raw,dict):raise ValueError('invalid device signal')
    language,timezone,platform=(raw.get(k) for k in ('language','timezone','platform'))
    for value,minimum,maximum in ((language,2,50),(timezone,1,80),(platform,0,80)):
        if not isinstance(value,str) or not minimum<=len(value)<=maximum:raise ValueError('invalid device signal')
    width,height,touch=(raw.get(k) for k in ('screenWidth','screenHeight','touchPoints'))
    if any(type(v) is not int or not lo<=v<=hi for v,lo,hi in ((width,100,20000),(height,100,20000),(touch,0,32))):raise ValueError('invalid device signal')
    ratio=raw.get('pixelRatio')
    if type(ratio) not in (int,float) or not .5<=ratio<=10:raise ValueError('invalid device signal')
    short,long=sorted((width,height))
    return json.dumps([language,timezone,platform,short,long,math.floor(ratio*10+.5),touch],ensure_ascii=True,separators=(',',':'))

def device_group(network,signal):
    # Network and device must both match. Raw signals are never persisted.
    return network+'|'+signal if signal else network
