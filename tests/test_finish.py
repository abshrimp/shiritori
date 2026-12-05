import argparse, gzip, json, os, pathlib, sqlite3, tempfile, time, unittest
from contextlib import closing
from unittest.mock import patch
from app.server import Game
from app.security import Security
from app.operations import trim_operator_log
from tools.backup import backup
from tools.maintenance import compress_state
from tools.restore import restore
from tools.monitor import check, save, notify, read
from tools.deployment import drain, release
from tools.retention import prune
from test_game import SCHEMA,row

class Finish(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory();self.addCleanup(temp.cleanup);self.root=pathlib.Path(temp.name)
        self.lex=self.root/'dictionary.sqlite3';self.state=self.root/'state.sqlite3'
        with closing(sqlite3.connect(self.lex)) as db,db:
            db.executescript(SCHEMA);db.executemany('INSERT INTO words VALUES(?,?,?,?,?,?,?,?,?,?)',[row('j:1','しし','しし'),row('j:2','しらし','しらし')])
        self.g=Game(self.lex,self.state);self.addCleanup(self.close)
    def close(self):
        if self.g:self.g.db.close();self.g=None
    def test_compressed_restore(self):
        b=backup(self.root,self.root/'backups');raw=(b/'state.sqlite3').read_bytes();compress_state(b)
        self.assertFalse((b/'state.sqlite3').exists());self.assertEqual(gzip.decompress((b/'state.sqlite3.gz').read_bytes()),raw)
        self.close();restore(b,self.root)
        with closing(sqlite3.connect(self.state)) as db:self.assertEqual(db.execute('PRAGMA quick_check').fetchone()[0],'ok')
    def test_corrupt_compressed_restore_preserves_live(self):
        b=backup(self.root,self.root/'backups');compress_state(b);(b/'state.sqlite3.gz').write_bytes(b'bad');self.close()
        before=self.state.read_bytes()
        with self.assertRaises((OSError,ValueError)):restore(b,self.root)
        self.assertEqual(self.state.read_bytes(),before)
    def test_graceful_scheduled_pause(self):
        t=1800000005000
        with patch('app.server.now',return_value=t):
            self.g.db.execute("UPDATE state SET phase='vote',attempt=1,round=1,deadline=?,letter='し',result=NULL",(t+25000,))
            self.g.db.execute('UPDATE operator_control SET paused=1,pause_at=?',(t+30000,))
            self.assertFalse(self.g.state('a')['maintenance']);self.g.vote('a',1,'j:1')
        with patch('app.server.now',return_value=t+25000):
            self.g.advance();self.assertEqual(self.g.s()['phase'],'results');self.assertEqual(self.g.history('',0)['items'][0]['votes'],1)
        with patch('app.server.now',return_value=t+30000):
            self.g.advance();self.assertEqual(self.g.s()['phase'],'paused');self.assertEqual(self.g.db.execute('SELECT count(*) FROM votes').fetchone()[0],0)
    def test_drain_waiting_and_release(self):
        self.g.db.execute("UPDATE state SET phase='waiting',deadline=?",(int(time.time()*1000)+3600000,))
        drain(self.root,1);self.assertTrue(self.g.state('a')['maintenance']);release(self.root)
        self.assertFalse((self.root/'deployment-drain.json').exists());resume=self.g.db.execute('SELECT resume_at FROM operator_control').fetchone()[0];self.assertEqual(resume%30000,5000)
    def test_existing_pause_preserved(self):
        self.g.db.execute("UPDATE state SET phase='paused',deadline=?",(2**53-1,));self.g.db.execute("UPDATE operator_control SET paused=1,message='operator'")
        drain(self.root,1);release(self.root)
        self.assertEqual(tuple(self.g.db.execute('SELECT paused,resume_at,message FROM operator_control').fetchone()),(1,None,'operator'))
    def test_auth_bypass_rejected_public(self):
        with patch.dict(os.environ,{'ALLOW_UNVERIFIED_VOTES':'1','PUBLIC_ORIGIN':'https://shirito.li'},clear=True):
            with self.assertRaisesRegex(RuntimeError,'local development'):Security()
    def test_retention_protects_active_rollback(self):
        root=self.root/'backups'/'before-update';root.mkdir(parents=True)
        for day in range(1,5):
            d=root/f'2026120{day}T000000.000000Z';d.mkdir();(d/'state.sqlite3').touch();(d/'dictionary.sqlite3').touch()
        oldest=root/'20261201T000000.000000Z';(self.root/'last-deployment').write_text('0'*40+'\n'+str(oldest)+'\n')
        removed=prune(self.root,2,2);self.assertEqual(len(removed),1);self.assertTrue(oldest.exists())
    def test_log_retention(self):
        self.g.db.executemany('INSERT INTO operator_log VALUES(?,?,?)',[(i,'test','') for i in range(10)])
        trim_operator_log(self.g.db,100,maximum=3);self.assertEqual(self.g.db.execute('SELECT count(*) FROM operator_log').fetchone()[0],3)
    def test_host_thresholds_and_http_5xx(self):
        t=time.time();save(self.root/'health'/'game.json',{'time':t,'instance':'x','disk_ok':True,'counters':{'http_5xx':11}})
        prev={'game':{'time':t-60,'instance':'x','counters':{}},'host':{'boot_id':'boot','cpu_total':100,'cpu_idle':50,'oom_kill':0,'disk_used':1}}
        sample={'boot_id':'boot','cpu_total':200,'cpu_idle':55,'oom_kill':1,'memory_pct':99,'disk_pct':99,'disk_used':3*1024**3}
        with patch.dict(os.environ,{'AUTO_BACKUP':'0','NICO_AUTO_UPDATE':'0','MONITOR_OFFSITE_ENABLED':'0'},clear=True):issues,_=check(self.root,prev,None,sample)
        for item in ('http_5xx increased','host CPU high','host memory high','host disk high','host disk growth high','host OOM kill detected'):self.assertIn(item,issues)
    def test_maintenance_suppression_bounded(self):
        save(self.root/'deployment-status.json',{'until':time.time()+10});
        with patch.dict(os.environ,{'AUTO_BACKUP':'0','NICO_AUTO_UPDATE':'0'},clear=True):
            self.assertNotIn('game heartbeat missing/stale',check(self.root,{},None,{})[0]);save(self.root/'deployment-status.json',{'until':time.time()-1});self.assertIn('game heartbeat missing/stale',check(self.root,{},None,{})[0])
    def test_discord_payload_no_mentions(self):
        with patch('tools.monitor.urllib.request.build_opener') as opener:
            self.assertTrue(notify('https://discord.com/api/webhooks/123/test','test','message',123));req=opener.return_value.open.call_args.args[0];payload=json.loads(req.data);self.assertEqual(payload['allowed_mentions'],{'parse':[]});self.assertEqual(payload['embeds'][0]['description'],'message')
        self.assertFalse(notify('https://example.com/api/webhooks/123/test','test','message',123))
    def test_production_mode_rejects_empty_origin_bypass(self):
        with patch.dict(os.environ,{'ALLOW_UNVERIFIED_VOTES':'1','DEPLOYMENT_MODE':'production'},clear=True):
            with self.assertRaisesRegex(RuntimeError,'Production authentication'):Security()
    def test_public_doctor_cache_detection(self):
        from tools.doctor import run
        origin='https://shirito.li'
        def fetch(url):
            path=url.removeprefix(origin);headers={'Cache-Control':'no-store'};body=b'';status=404 if path=='/api/health' else 200
            if path=='/':body=f'<link rel="canonical" href="{origin}/">'.encode()
            elif path=='/api/state':body=b'{"admissionRequired":true}';headers['CF-Cache-Status']='HIT'
            elif path=='/healthz':body=b'{"ok":true}'
            elif path=='/ogp.png':body=b'\x89PNG\r\n\x1a\n'
            elif path=='/sitemap.xml':body=origin.encode()+b'/'
            return status,headers,body
        report=run(origin,fetch);self.assertFalse(report['/api/state']['ok']);self.assertTrue(all(v['ok'] for k,v in report.items() if k!='/api/state'))
    def test_rotate_key(self):
        self.g.db.execute("UPDATE state SET phase='paused',deadline=?",(2**53-1,));self.g.db.execute('UPDATE operator_control SET paused=1');old=self.g.secret;self.close()
        from tools.admin import main
        with patch('sys.argv',['admin','--data',str(self.root),'rotate-key','--confirm','ROTATE-KEY']):main()
        self.g=Game(self.lex,self.state);self.assertNotEqual(self.g.secret,old)
