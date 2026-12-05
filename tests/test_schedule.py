from contextlib import closing
import json, pathlib, sqlite3, tempfile, unittest
from unittest.mock import patch
from datetime import datetime, timezone, timedelta
from test_game import SCHEMA,row
from app.server import Game

class FixedSchedule(unittest.TestCase):
    # The base is an exact minute; use real epoch milliseconds.
    BASE=1800000000000
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.lex=pathlib.Path(self.tmp.name)/'lex.db';self.state=pathlib.Path(self.tmp.name)/'state.db'
        with closing(sqlite3.connect(self.lex)) as db, db:
            db.executescript(SCHEMA);db.executemany('insert into words values(?,?,?,?,?,?,?,?,?,?)',[row('j:1','しし','しし'),row('j:2','しらし','しらし')])
        self.t=self.BASE+5000
        self.clock=patch('app.server.now',side_effect=lambda:self.t);self.clock.start();self.addCleanup(self.clock.stop)
        self.g=None;self.addCleanup(self.close)
    def close(self):
        if self.g is not None:self.g.db.close();self.g=None
    def start(self):
        self.close();self.g=Game(self.lex,self.state);return self.g
    def at(self,ms):
        self.t=self.BASE+ms;self.g.advance();return self.g.s()
    def test_fixed_boundaries_no_drift(self):
        self.start();self.assertEqual(self.g.s()['deadline'],self.BASE+30000)
        for i in range(1,101):
            b=i*30000
            self.assertEqual(self.at(b-1)['phase'],'vote')
            # At deadline no more votes accepted, regardless of scheduler.
            self.assertEqual(self.at(b+137)['phase'],'results')
            self.assertEqual(self.g.s()['deadline'],self.BASE+b+5000)
            self.assertEqual(json.loads(self.g.s()['result'])['started'],self.BASE+b)
            r=self.g.history('',0)['items'][0];self.assertEqual(r['at'],self.BASE+b)
            jst=datetime.fromtimestamp(r['at']/1000,timezone(timedelta(hours=9)))
            self.assertIn(jst.second,(0,30));self.assertEqual(jst.microsecond,0)
            with self.assertRaises(ValueError):self.g.vote('late',self.g.s()['attempt'],'j:1')
            self.assertEqual(self.at(b+4999)['phase'],'results')
            self.assertEqual(self.at(b+5000+97)['phase'],'vote')
            self.assertEqual(self.g.s()['deadline'],self.BASE+b+30000)
        self.assertEqual(self.g.history('',0)['total'],100)
    def test_exact_cutoff_and_open(self):
        self.start();self.at(29999);self.g.vote('a',1,'j:1');self.t=self.BASE+30000
        with self.assertRaises(ValueError):self.g.vote('b',1,'j:2')
        self.assertEqual(self.g.s()['phase'],'results');self.assertEqual(self.g.history('',0)['items'][0]['votes'],1)
        self.assertEqual(self.at(34999)['phase'],'results');self.assertEqual(self.at(35000)['phase'],'vote')
        self.g.vote('b',2,'j:2')
    def test_initial_opening_no_fake_history(self):
        self.t=self.BASE+2000;self.start();self.assertTrue(json.loads(self.g.s()['result'])['waiting'])
        self.assertEqual(self.g.history('',0)['total'],0)
        with self.assertRaises(ValueError):self.g.vote('a',1,'j:1')
        self.assertEqual(self.at(5000)['phase'],'vote');self.assertEqual(self.g.s()['round'],1)
    def test_restart_during_opening(self):
        self.start();self.g.vote('a',1,'j:1');self.t=self.BASE+31000;self.start()
        self.assertEqual(self.g.s()['phase'],'results');self.assertEqual(self.g.history('',0)['items'][0]['at'],self.BASE+30000)
        self.assertEqual(self.at(35000)['phase'],'vote');self.assertEqual(self.g.s()['round'],2)
    def test_restart_after_missed_slots(self):
        self.start();self.g.vote('a',1,'j:1');self.t=self.BASE+92000;self.start()
        self.assertTrue(json.loads(self.g.s()['result'])['waiting']);self.assertEqual(self.g.s()['deadline'],self.BASE+95000)
        self.assertEqual(self.g.history('',0)['total'],1);self.assertEqual(self.g.history('',0)['items'][0]['at'],self.BASE+30000)
        self.assertEqual(self.at(95000)['phase'],'vote');self.assertEqual(self.g.s()['round'],2)
        self.assertEqual(self.g.s()['deadline'],self.BASE+120000)
    def test_restart_in_voting_window(self):
        self.start();self.t=self.BASE+100000;self.start();self.assertEqual(self.g.s()['phase'],'vote');self.assertEqual(self.g.s()['deadline'],self.BASE+120000);self.assertEqual(self.g.history('',0)['total'],1)
    def test_migration_preserves_existing_history(self):
        self.g=Game(self.lex,self.state,aligned=False);self.at(30137);old=self.g.history('',0)['items'][0]['at'];self.assertEqual(old,self.BASE+30137)
        self.t=self.BASE+36000;self.start();self.assertEqual(self.g.s()['phase'],'vote');self.assertEqual(self.g.s()['deadline'],self.BASE+60000)
        self.at(60012);items=self.g.history('',0)['items'];self.assertEqual([r['at'] for r in items],[self.BASE+60000,old])
