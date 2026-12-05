"""Historical HTTP test fixture; never shipped in the runtime image."""
import hmac, json, os, re, threading, logging, secrets, urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from app.server import ROOT
from app.security import digest
class Handler(BaseHTTPRequestHandler):
    def setup(self):super().setup();self.connection.settimeout(10)
    def client(self):
        from http.cookies import SimpleCookie
        try:c=SimpleCookie(self.headers.get('Cookie',''));v=c['sid'].value
        except Exception:v=''
        g=self.server.game
        if re.fullmatch(r'[a-f0-9]{48}\.[a-f0-9]{64}',v):
            sid,mac=v.split('.')
            if hmac.compare_digest(mac,digest(g.secret,'sid',sid)):return sid
        sid=secrets.token_hex(24);self.new_cookie=sid+'.'+digest(g.secret,'sid',sid);return sid
    def send_data(self,status,data,ctype='application/json; charset=utf-8'):
        self.send_response(status);self.send_header('Content-Type',ctype);self.send_header('Content-Length',str(len(data)));self.send_header('Cache-Control','no-store');self.send_header('X-Content-Type-Options','nosniff');self.send_header('Referrer-Policy','strict-origin-when-cross-origin');self.send_header('X-Frame-Options','DENY');self.send_header('Content-Security-Policy',"default-src 'self'; script-src 'self' 'unsafe-inline' https://challenges.cloudflare.com; style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; font-src 'self' https://fonts.gstatic.com; frame-src https://challenges.cloudflare.com; connect-src 'self' https://challenges.cloudflare.com; img-src 'self' data:; object-src 'none'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'")
        if getattr(self,'new_cookie',None):self.send_header('Set-Cookie','sid='+self.new_cookie+'; Path=/; HttpOnly; SameSite=Strict; Max-Age=31536000'+('; Secure' if os.getenv('SECURE_COOKIE','1' if self.server.security.enabled else '0')=='1' else ''))
        self.end_headers();self.wfile.write(data)
    def reply(self,status,data):self.send_data(status,json.dumps(data,ensure_ascii=False).encode())
    def do_GET(self):self.handle_request(False)
    def do_POST(self):self.handle_request(True)
    def handle_request(self,post):
        try:
            url=urllib.parse.urlsplit(self.path);p=url.path;q=urllib.parse.parse_qs(url.query);get=lambda k,d='':q.get(k,[d])[0]
            sec=self.server.security
            if not post and p=='/api/health' and self.client_address[0] in ('127.0.0.1','::1'):return self.reply(200,{'ok':True})
            ip=sec.address(self.client_address[0],self.headers);group=sec.group(ip)
            if not sec.allow((group,'all'),120,20):return self.reply(429,{'error':'アクセスが多すぎます'})
            if not post and p=='/':return self.send_data(200,(ROOT/'static/index.html').read_bytes(),'text/html; charset=utf-8')
            if not p.startswith('/api/'):return self.reply(404,{'error':'not found'})
            if self.headers.get('Sec-Fetch-Site')=='cross-site':return self.reply(403,{'error':'forbidden'})
            client=self.client();g=self.server.game
            limits={'/api/state':(30,12),'/api/search':(15,3),'/api/history':(10,1),'/api/vote':(6,.5)}
            if p in limits and not sec.allow((group,p),*limits[p]):return self.reply(429,{'error':'操作が多すぎます。少し時間をおいてください'})
            if post:
                if p!='/api/vote' or self.headers.get('X-Shiritori')!='1' or self.headers.get('Content-Type','').split(';')[0]!='application/json':return self.reply(403,{'error':'forbidden'})
                if sec.origin and self.headers.get('Origin')!=sec.origin:return self.reply(403,{'error':'forbidden'})
                if self.headers.get('Transfer-Encoding'):return self.reply(400,{'error':'invalid body'})
                size=int(self.headers.get('Content-Length',0));
                if not 0<size<=8192:return self.reply(413,{'error':'invalid body'})
                b=json.loads(self.rfile.read(size));attempt=int(b['attempt']);word=str(b['id'])
                if len(word)>2048:return self.reply(400,{'error':'invalid word'})
                with g.lock:g.validate_vote(client,attempt,word,group)
                if not sec.verify(b.get('token'),ip):return self.reply(403,{'error':'認証に失敗しました。もう一度お試しください'})
                return self.reply(200,g.vote(client,attempt,word,group,b.get('token') if sec.enabled else None))
            if p=='/api/state':return self.reply(200,dict(g.state(client,group),turnstileSiteKey=sec.sitekey))
            if p=='/api/search':return self.reply(200,g.search(get('q')[:512],int(get('attempt','0'))))
            if p=='/api/history':return self.reply(200,g.history(get('q')[:512],max(0,min(100000,int(get('page','0'))))))
            if p=='/api/health':return self.reply(200,{'ok':True})
            return self.reply(404,{'error':'not found'})
        except PermissionError:self.reply(403,{'error':'forbidden'})
        except (ValueError,KeyError,TypeError) as e:self.reply(400,{'error':str(e)})
        except (BrokenPipeError,ConnectionResetError):pass
        except Exception:logging.exception('request failed');self.reply(500,{'error':'server error'})
    def log_message(self,*args):pass
class BoundedServer(ThreadingHTTPServer):
    daemon_threads=True
    request_queue_size=128
    slots=threading.BoundedSemaphore(64)
    def process_request(self,request,address):
        if not self.slots.acquire(blocking=False):self.shutdown_request(request);return
        try:super().process_request(request,address)
        except BaseException:self.slots.release();raise
    def process_request_thread(self,request,address):
        try:super().process_request_thread(request,address)
        finally:self.slots.release()

