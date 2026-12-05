from contextlib import closing
import sqlite3, tempfile, pathlib, unittest
from unittest.mock import patch
from app.server import Game
from test_game import SCHEMA, row

class RoundArchive(unittest.TestCase):
    BASE=1800000000000
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        p=pathlib.Path(self.tmp.name);self.lex=p/'lex.db';self.state=p/'state.db'
        with closing(sqlite3.connect(self.lex)) as db, db:
            db.executescript(SCHEMA)
            db.executemany('INSERT INTO words VALUES(?,?,?,?,?,?,?,?,?,?)',[row(f'j:{i}',f'し{i}し','しし') for i in range(1,6)])
        self.t=self.BASE+5000;self.g=None;self.addCleanup(self.close)
        clock=patch('app.server.now',side_effect=lambda:self.t);clock.start();self.addCleanup(clock.stop)
        self.start()
    def close(self):
        if self.g:self.g.db.close();self.g=None
    def start(self,**kwargs):
        self.close();self.g=Game(self.lex,self.state,**kwargs)
    def at(self,ms):
        self.t=self.BASE+ms;self.g.advance()
    def results(self):return [dict(r) for r in self.g.db.execute('SELECT * FROM round_results ORDER BY attempt')]
    def candidates(self):return [dict(r) for r in self.g.db.execute('SELECT * FROM round_candidates ORDER BY attempt,rank')]
    def test_all_candidates_tie_privacy_and_restart(self):
        self.g.live_count=20
        for i,n in enumerate([3,3,2,1,1],1):
            for j in range(n):self.g.vote(f'private-{i}-{j}',1,f'j:{i}',ip=f'ip-{i}-{j}')
        self.at(30000);result=self.results()[0];candidates=self.candidates()
        self.assertEqual([r['votes'] for r in candidates],[3,3,2,1,1])
        self.assertEqual((result['total_votes'],result['candidate_count'],result['participants'],result['observed_participants'],result['top_tie_count'],result['status']),(10,5,20,20,2,'voted'))
        self.assertEqual(result['winner_id'],candidates[0]['word_id']);self.assertEqual([r['rank'] for r in candidates],list(range(1,6)))
        self.start();self.assertEqual(self.results(),[result]);self.assertEqual(self.candidates(),candidates)
        self.at(35000);self.assertEqual(self.results(),[result]);self.assertEqual(self.candidates(),candidates)
        for table in ('votes','ip_votes'):self.assertEqual(self.g.db.execute(f'SELECT count(*) FROM {table}').fetchone()[0],0)
        self.assertNotIn('private-',str(candidates)+str(result));self.assertNotIn('ip-',str(candidates)+str(result))
    def test_automatic_and_skips(self):
        self.at(30000);self.assertEqual(self.results()[0]['status'],'automatic');self.assertEqual(self.results()[0]['candidate_count'],0);self.assertEqual(self.candidates()[0]['votes'],0)
        self.at(35000);self.g.mark_impaired(2);self.at(60000);self.assertEqual(self.results()[1]['status'],'skipped_impaired');self.assertIsNone(self.results()[1]['winner_id']);self.assertEqual(len(self.candidates()),1)
        self.at(65000);self.g.db.execute("UPDATE state SET letter='あ'");self.at(90000);self.assertEqual(self.results()[2]['status'],'skipped_no_candidate');self.assertEqual(self.results()[2]['round'],2)
    def test_downtime_and_observed_unknown(self):
        self.g.vote('a',1,'j:1');self.t=self.BASE+92000;self.start(skip_unattended=True)
        r=self.results()[0];self.assertEqual(r['status'],'voted');self.assertEqual(r['impaired'],1);self.assertIsNone(r['observed_participants']);self.assertEqual(r['participants'],1)
        self.at(95000);self.at(120000);self.assertEqual(self.results()[1]['missed_slots_before'],2)
    def test_transaction_rollback_and_retry(self):
        self.g.vote('a',1,'j:1');self.g.db.execute("CREATE TRIGGER fail_archive BEFORE INSERT ON history BEGIN SELECT RAISE(ABORT,'test failure'); END")
        with self.assertRaises(sqlite3.IntegrityError):self.at(30000)
        self.assertEqual(self.results(),[]);self.assertEqual(self.candidates(),[]);self.assertEqual(self.g.s()['phase'],'vote')
        self.g.db.execute('DROP TRIGGER fail_archive');self.g.advance();self.assertEqual(len(self.results()),1);self.assertEqual(len(self.candidates()),1)
    def test_migration_does_not_invent_old_aggregates(self):
        self.at(30000);self.at(35000);self.g.db.executescript('DROP TABLE round_candidates; DROP TABLE round_results;');self.start()
        self.assertEqual(self.results(),[]);self.assertEqual(self.g.history('',0)['total'],1)
        self.at(60000);self.assertEqual(self.results()[0]['round'],2)
    def test_prelaunch_no_archive(self):
        self.close();self.state.unlink();self.start(start_at=self.BASE+35000);self.at(34999);self.assertEqual(self.results(),[]);self.at(35000);self.assertEqual(self.results(),[]);self.at(60000);self.assertEqual(len(self.results()),1)
