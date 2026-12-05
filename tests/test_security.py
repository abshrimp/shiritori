import os, sys, pathlib, tempfile, sqlite3, unittest, json, threading, http.client
from email.message import Message
from unittest.mock import patch, MagicMock
sys.path.insert(0,str(pathlib.Path(__file__).resolve().parents[1]))
from app.server import Game
from legacy_http import BoundedServer, Handler
from app.security import Security
from test_game import SCHEMA, row

class SecurityTests(unittest.TestCase):
    def setUp(self):
        self.env=patch.dict(os.environ,{'TURNSTILE_SITE_KEY':'site','TURNSTILE_SECRET_KEY':'secret','TURNSTILE_HOSTNAME':'example.test','PUBLIC_ORIGIN':'https://example.test','TRUSTED_PROXY_CIDRS':'127.0.0.1/32','ALLOW_UNVERIFIED_VOTES':'0','IPV6_VOTE_PREFIX':'64'},clear=True);self.env.start();self.addCleanup(self.env.stop)
        self.sec=Security();self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup);root=pathlib.Path(self.tmp.name);lex=root/'lex.db';state=root/'state.db'
        from contextlib import closing
        with closing(sqlite3.connect(lex)) as db:db.executescript(SCHEMA);db.executemany('insert into words values(?,?,?,?,?,?,?,?,?,?)',[row('j:1','しし','しし'),row('j:2','しらし','しらし')]);db.commit()
        self.g=Game(lex,state,60000,60000,aligned=False);self.addCleanup(self.g.db.close)
        self.server=BoundedServer(('127.0.0.1',0),Handler);self.server.game=self.g;self.server.security=self.sec
        self.thread=threading.Thread(target=self.server.serve_forever,daemon=True);self.thread.start();self.addCleanup(self.close_server)
    def close_server(self):self.server.shutdown();self.server.server_close();self.thread.join()
    def req(self,path,ip='192.0.2.1',body=None,cookie=None,origin='https://example.test'):
        h={'CF-Connecting-IP':ip} if ip else {};h.update({'Origin':origin,'X-Shiritori':'1','Content-Type':'application/json'})
        if cookie:h['Cookie']=cookie
        c=http.client.HTTPConnection('127.0.0.1',self.server.server_port,timeout=5)
        c.request('POST' if body is not None else 'GET',path,json.dumps(body) if body is not None else None,h);r=c.getresponse();data=json.loads(r.read());out=(r.status,data,(r.getheader('Set-Cookie') or '').split(';')[0]);c.close();return out
    def test_proxy(self):
        h=Message();h['CF-Connecting-IP']='192.0.2.1';self.assertEqual(self.sec.address('127.0.0.1',h),'192.0.2.1');self.assertRaises(PermissionError,self.sec.address,'192.0.2.2',h)
        h['CF-Connecting-IP']='192.0.2.2';self.assertRaises(PermissionError,self.sec.address,'127.0.0.1',h)
        with patch.dict(os.environ,{'TRUSTED_PROXY_CIDRS':''}):self.assertEqual(Security().address('192.0.2.9',h),'192.0.2.9')
        self.assertEqual(self.sec.group('2001:db8::1'),self.sec.group('2001:db8::2'));self.assertEqual(self.sec.group('::ffff:192.0.2.1'),'192.0.2.1')
    def test_turnstile_validation(self):
        response=MagicMock();response.__enter__.return_value.read.return_value=json.dumps({'success':True,'hostname':'example.test','action':'vote'}).encode()
        with patch('app.security.urllib.request.urlopen',return_value=response):
            self.assertTrue(self.sec.verify('ok','192.0.2.1'));self.assertFalse(self.sec.verify('','192.0.2.1'))
            response.__enter__.return_value.read.return_value=b'{"success":true,"hostname":"example.test","action":"other"}';self.assertFalse(self.sec.verify('ok','192.0.2.1'))
            response.__enter__.return_value.read.return_value=b'{"success":true,"hostname":"evil.test","action":"vote"}';self.assertFalse(self.sec.verify('ok','192.0.2.1'))
        with patch('app.security.urllib.request.urlopen',side_effect=TimeoutError):self.assertFalse(self.sec.verify('ok','192.0.2.1'))
    def test_http_voting(self):
        st,initial,cookie=self.req('/api/state');self.assertEqual(st,200);self.assertEqual(initial['turnstileSiteKey'],'site');self.assertNotIn('secret',initial)
        body={'attempt':1,'id':'j:1','token':'ok'}
        with patch.object(self.sec,'verify',return_value=False):self.assertEqual(self.req('/api/vote',body=body,cookie=cookie)[0],403)
        with patch.object(self.sec,'verify',return_value=True):
            self.assertEqual(self.req('/api/vote',body=body,cookie=cookie,origin='https://evil.test')[0],403)
            self.assertEqual(self.req('/api/vote',body=body,cookie=cookie)[0],200)
            self.assertEqual(self.req('/api/vote',body=body)[0],400)
            st,data,_=self.req('/api/state');self.assertTrue(data['ipBlocked']);self.assertIsNone(data['voted'])
            self.assertEqual(self.req('/api/vote',ip='192.0.2.2',body=body,cookie=cookie)[0],400)
            self.assertEqual(self.req('/api/vote',ip='192.0.2.2',body=body)[0],400) # local token replay
            self.assertEqual(self.req('/api/vote',ip='192.0.2.2',body=dict(body,token='fresh'))[0],200)
        hashes=[r[0] for r in self.g.db.execute('select ip_hash from ip_votes')];self.assertEqual(len(hashes),2);self.assertTrue(all(len(h)==64 and '192.0.2.' not in h for h in hashes))
        self.g.db.execute('update state set deadline=0');self.g.advance();self.g.db.execute('update state set deadline=0');self.g.advance();self.assertEqual(self.g.db.execute('select count(*) from ip_votes').fetchone()[0],0)
    def test_concurrent_vote(self):
        from concurrent.futures import ThreadPoolExecutor
        def vote(i):
            try:self.g.vote(str(i),1,'j:1','192.0.2.5');return True
            except ValueError:return False
        with ThreadPoolExecutor(max_workers=12) as ex:self.assertEqual(sum(ex.map(vote,range(24))),1)
    def test_rate_limit(self):
        self.assertTrue(self.sec.allow(('test',),1,0));self.assertFalse(self.sec.allow(('test',),1,0))
    def test_fail_closed(self):
        with patch.dict(os.environ,{'TURNSTILE_SITE_KEY':'','TURNSTILE_SECRET_KEY':''}):self.assertRaises(RuntimeError,Security)

if __name__=='__main__':unittest.main()
