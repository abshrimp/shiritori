from contextlib import closing
import argparse, gzip, hashlib, json, pathlib, sqlite3, tempfile, unittest
from unittest.mock import patch
from test_game import SCHEMA,row
from app.server import Game
from app.operations import control
from tools.admin import change
from tools.setup_dictionary import install
from tools.restore import restore
from tools.backup import backup

BASE=1800000000000
class Operations(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup);self.root=pathlib.Path(self.temp.name);self.lex=self.root/'dictionary.sqlite3';self.state=self.root/'state.sqlite3';self.t=BASE+5000
        with closing(sqlite3.connect(self.lex)) as db, db:db.executescript(SCHEMA);db.executemany('INSERT INTO words VALUES(?,?,?,?,?,?,?,?,?,?)',[row('j:1','しし','しし'),row('j:2','しらし','しらし')])
        self.clock=patch('app.server.now',side_effect=lambda:self.t);self.clock.start();self.addCleanup(self.clock.stop)
        self.g=Game(self.lex,self.state);self.addCleanup(self.close)
    def close(self):
        if self.g:self.g.db.close();self.g=None
    def admin(self,action,**kwargs):
        change(self.root,argparse.Namespace(action=action,**kwargs))
    def test_pause_and_resume_without_auto(self):
        self.admin('pause',message='test');self.g.advance();self.assertTrue(self.g.state('a')['maintenance'])
        with self.assertRaises(ValueError):self.g.vote('a',1,'j:1')
        self.assertFalse(self.g.search('しし',1)['options']);self.t=BASE+30000;self.g.advance();self.assertEqual(self.g.s()['phase'],'results');self.assertEqual(self.g.history('',0)['total'],0)
        self.t=BASE+35000;self.g.advance();self.assertEqual(self.g.s()['phase'],'paused');self.g.db.close();self.g=Game(self.lex,self.state);self.assertTrue(self.g.state('a')['maintenance'])
        self.g.db.execute('UPDATE operator_control SET resume_at=?,revision=revision+1',(BASE+65000,));self.t=BASE+64999;self.g.advance();self.assertEqual(self.g.s()['phase'],'paused')
        self.t=BASE+65000;self.g.advance();self.assertEqual(self.g.s()['phase'],'vote');self.assertEqual(self.g.s()['deadline'],BASE+90000);self.assertFalse(self.g.state('a')['maintenance'])
    def test_deployment_maintenance_is_distinct_from_manual_pause(self):
        db=self.g.db;at=BASE+35000
        db.execute('UPDATE operator_control SET paused=1,pause_at=?,message=?',(at,'existing announcement'))
        self.assertFalse(control(db,at-1)['deploymentMaintenance'])
        during=control(db,at)
        self.assertTrue(during['maintenance'])
        self.assertTrue(during['deploymentMaintenance'])
        self.assertEqual(during['announcement'],'existing announcement')
        db.execute('UPDATE operator_control SET pause_at=NULL,resume_at=?',(at+30000,))
        self.assertTrue(control(db,at)['maintenance'])
        self.assertFalse(control(db,at)['deploymentMaintenance'])
        self.assertFalse(control(db,at+30000)['maintenance'])
        self.admin('pause',message='manual maintenance')
        self.assertTrue(control(db,at)['maintenance'])
        self.assertFalse(control(db,at)['deploymentMaintenance'])

    def test_block_search_vote_auto(self):
        self.admin('block',id='j:1');self.g.advance();self.assertFalse(self.g.search('しし',1)['options']);self.assertFalse(self.g.search('しし',1,isolated=True,minimum=0)['options'])
        with self.assertRaises(ValueError):self.g.vote('a',1,'j:1')
        self.t=BASE+30000;self.g.advance();self.assertEqual(self.g.history('',0)['items'][0]['id'],'j:2')
    def test_pause_preserves_accepted_votes(self):
        self.g.vote('a',1,'j:1');self.admin('pause',message='test');self.t=BASE+30000;self.g.advance();self.assertEqual(self.g.history('',0)['items'][0]['votes'],1)
    def test_dictionary_seed_and_refuse_overwrite(self):
        archive=self.root/'seed.gz';raw=self.lex.read_bytes();archive.write_bytes(gzip.compress(raw));compressed=archive.read_bytes();sha=lambda b:hashlib.sha256(b).hexdigest()
        m={'url':'https://example.invalid/seed.gz','entries':2,'compressed_size':len(compressed),'compressed_sha256':sha(compressed),'sqlite_size':len(raw),'sqlite_sha256':sha(raw)}
        dest=self.root/'new'/'dictionary.sqlite3';install(dest,m,archive);self.assertEqual(dest.read_bytes(),raw)
        with self.assertRaises(FileExistsError):install(dest,m,archive)
        with self.assertRaises(ValueError):install(self.root/'bad.sqlite3',dict(m,compressed_sha256='0'*64),archive)
        self.assertFalse((self.root/'bad.sqlite3').exists())
    def test_restore_snapshot(self):
        self.g.vote('a',1,'j:1');b=backup(self.root,self.root/'backups');self.g.db.execute('DELETE FROM votes');self.close();old=restore(b,self.root)
        with closing(sqlite3.connect(self.state)) as db, db:self.assertEqual(db.execute('SELECT count(*) FROM votes').fetchone()[0],1)
        self.assertTrue((old/'state.sqlite3').exists())
