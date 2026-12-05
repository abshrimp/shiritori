import argparse, json, os, pathlib, sqlite3, tempfile, time, unittest
from contextlib import closing
from unittest.mock import patch
from app.server import Game
from app.update_dictionary import refresh
from tools.admin import change
from tools.backup import backup
from tools.restore import restore, recover, MARKER
from tools.monitor import check
from test_game import SCHEMA,row
import test_realtime

BASE=1800000000000
class FinalOperations(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory();self.addCleanup(tmp.cleanup);self.data=pathlib.Path(tmp.name)
        self.lex=self.data/'dictionary.sqlite3';self.state=self.data/'state.sqlite3';self.t=BASE+5000
        with closing(sqlite3.connect(self.lex)) as db,db:
            db.executescript(SCHEMA);db.executemany('INSERT INTO words VALUES(?,?,?,?,?,?,?,?,?,?)',[row('j:1','獅子','しし'),row('j:2','しらし','しらし')])
        clock=patch('app.server.now',side_effect=lambda:self.t);clock.start();self.addCleanup(clock.stop)
        self.g=Game(self.lex,self.state);self.addCleanup(self.close)
    def close(self):
        if self.g:self.g.db.close();self.g=None
    def test_paused_token_expiry(self):
        self.g.db.execute("UPDATE state SET phase='paused',deadline=?",(2**53-1,));self.g.db.execute('UPDATE operator_control SET paused=1');self.g.db.execute('INSERT INTO used_tokens VALUES(?,?)',('token',self.t+1000));self.t+=6000;self.g.advance()
        self.assertEqual(self.g.db.execute('SELECT count(*) FROM used_tokens').fetchone()[0],0)
    def test_exact_spelling_reading_blocks(self):
        change(self.data,argparse.Namespace(action='block-word',value='獅子'));self.g.advance();self.assertFalse(self.g.search('しし',1)['options'])
        with self.assertRaises(ValueError):self.g.vote('a',1,'j:1')
        change(self.data,argparse.Namespace(action='unblock-word',value='獅子'));change(self.data,argparse.Namespace(action='block-reading',value='シシ'));self.g.advance()
        self.assertFalse(self.g.search('しし',1,isolated=True,minimum=0)['options']);self.t=BASE+30000;self.g.advance();self.assertEqual(self.g.history('',0)['items'][0]['id'],'j:2')
    def test_pending_dictionary_not_overwritten(self):
        pending=self.lex.with_name(self.lex.name+'.pending');pending.write_bytes(b'existing')
        with self.assertRaisesRegex(RuntimeError,'already staged'):refresh(self.lex,pending,{('test','しし')},min_count=1)
        self.assertEqual(pending.read_bytes(),b'existing')
    def test_restore_interruption_recover(self):
        self.g.vote('a',1,'j:1');self.close();old=self.data/'pre-restore-test';old.mkdir();(self.data/MARKER).write_text(json.dumps({'old':old.name,'original':['state.sqlite3','dictionary.sqlite3']}));self.state.rename(old/self.state.name);self.state.write_bytes(b'partial')
        with self.assertRaisesRegex(RuntimeError,'Interrupted restore'):Game(self.lex,self.state)
        recover(self.data);self.assertFalse((self.data/MARKER).exists());self.g=Game(self.lex,self.state);self.assertEqual(self.g.db.execute('SELECT count(*) FROM votes').fetchone()[0],1)
    def test_future_schema_rejected(self):
        self.g.db.execute('PRAGMA user_version=999');self.close()
        with self.assertRaisesRegex(RuntimeError,'newer'):Game(self.lex,self.state)
    def test_monitor_missing_jobs(self):
        with patch.dict(os.environ,{'AUTO_BACKUP':'1','NICO_AUTO_UPDATE':'1'}):
            issues,_=check(self.data,{'first_seen':time.time()-30*3600},None)
        self.assertIn('backup never completed',issues);self.assertIn('dictionary never completed',issues)
    def test_wall_clock_backward_no_duplicate(self):
        self.g.vote('a',1,'j:1');self.t=BASE+30000;self.g.advance();self.t=BASE+1000;self.g.advance();self.assertEqual(self.g.db.execute('SELECT count(*) FROM round_results').fetchone()[0],1)
        self.t=BASE+35000;self.g.advance();self.assertEqual(self.g.s()['attempt'],2)
    def test_purge_aggregate_and_history(self):
        self.g.vote('a',1,'j:1');self.t=BASE+30000;self.g.advance();self.t=BASE+35000;self.g.advance();self.close()
        from tools.admin import main
        with patch('sys.argv',['admin','--data',str(self.data),'purge','1','--confirm','ROUND-1']):main()
        with closing(sqlite3.connect(self.state)) as db:
            self.assertEqual(db.execute('SELECT word FROM history').fetchone()[0],'非表示');self.assertEqual(db.execute('SELECT word FROM round_candidates').fetchone()[0],'非表示');self.assertEqual(db.execute('SELECT total_votes FROM round_results').fetchone()[0],1)

class PublicHealth(unittest.IsolatedAsyncioTestCase):
    asyncSetUp=test_realtime.Realtime.asyncSetUp
    asyncTearDown=test_realtime.Realtime.asyncTearDown
    session=test_realtime.Realtime.session
    async def test_public_health_minimal_and_stalled(self):
        s=self.session('192.0.2.20')
        async with s.get(self.server.make_url('/healthz')) as r:self.assertEqual(r.status,200);self.assertEqual(await r.json(),{'ok':True});self.assertEqual(r.headers['Cache-Control'],'no-store');self.assertNotIn('Set-Cookie',r.headers)
        self.app.hub.disk_ok=False;self.app.hub.last_disk_check=time.monotonic()
        async with s.get(self.server.make_url('/healthz')) as r:self.assertEqual(r.status,503);self.assertEqual(await r.json(),{'ok':False})
    async def test_cutoff_during_verification(self):
        h=self.app.hub;s=self.session('192.0.2.21')
        async def delayed(*args,**kwargs):
            await h.run(lambda:self.game.db.execute('UPDATE state SET deadline=0'),priority=True);return True
        with patch.object(h,'verify',side_effect=delayed):
            async with s.post(self.server.make_url('/api/vote'),headers={'X-Shiritori':'1'},json={'attempt':1,'id':'j:1'}) as r:self.assertEqual(r.status,400)
        self.assertEqual(self.game.db.execute('SELECT count(*) FROM votes').fetchone()[0],0)
