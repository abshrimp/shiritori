from contextlib import closing
import tempfile, pathlib, sqlite3, unittest, json, sys
from unittest.mock import patch
sys.path.insert(0,str(pathlib.Path(__file__).resolve().parents[1]))
from app.server import Game
from app.update_dictionary import refresh

SCHEMA='CREATE TABLE words(id TEXT PRIMARY KEY,word TEXT NOT NULL,reading TEXT NOT NULL,initial TEXT NOT NULL,last TEXT NOT NULL,usage TEXT NOT NULL,jmdict INTEGER NOT NULL,nico TEXT,hint TEXT,aliases TEXT NOT NULL);CREATE INDEX prefix ON words(initial,reading);CREATE INDEX usages ON words(usage);'
def row(id,word,reading,j=1,nico=None,hint=None,aliases=None):
    return (id,word,reading,reading[0],reading[-1],id,j,nico,hint,json.dumps(aliases or [word],ensure_ascii=False))
class TestGame(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(); self.root=pathlib.Path(self.tmp.name); self.lex=self.root/'lex.db';self.state=self.root/'state.db'
        self.rows=[row('j:1','しし','しし',nico='獅子',aliases=['獅子','しし']),row('j:2','しらし','しらし',hint='test'),row('n:["しお","しお"]','しお','しお',0,'しお'),row('j:3','図','ず'),row('j:4','づし','づし')]
        with closing(sqlite3.connect(self.lex)) as db, db:db.executescript(SCHEMA);db.executemany('insert into words values(?,?,?,?,?,?,?,?,?,?)',self.rows)
        self.g=Game(self.lex,self.state,aligned=False)
    def tearDown(self):self.g.db.close();self.tmp.cleanup()
    def close_phase(self):
        self.g.db.execute('update state set deadline=0');self.g.advance()
    def test_vote_tie_persistence(self):
        s=self.g.state('a');self.assertEqual(s['cycle'],1)
        self.g.vote('a',1,'j:1');self.g.vote('b',1,'j:2')
        with self.assertRaises(ValueError):self.g.vote('a',1,'j:2')
        self.close_phase();r=self.g.state('a');self.assertEqual(r['phase'],'results');self.assertEqual(r['result']['total'],2);self.assertEqual(r['personal']['n'],1);self.assertIn(r['result']['ranks'][0]['w']['id'],['j:1','j:2'])
        self.g.db.close();self.g=Game(self.lex,self.state,aligned=False);self.assertEqual(self.g.state('a')['result'],r['result']);self.close_phase();self.assertEqual(self.g.state('a')['round'],2)
    def test_auto_cycle(self):
        self.g.db.execute("insert into usage values('j:1',1),('j:2',1)");self.g.pool_cache.clear();s=self.g.state('a');self.assertEqual(s['cycle'],1)
        self.assertTrue(self.g.search('しし',1)['options'][0]['used']);self.g.db.execute("insert into usage values('n:[\"しお\",\"しお\"]',1)");self.g.pool_cache.clear();self.assertEqual(self.g.state('a')['cycle'],2);self.assertFalse(self.g.search('しし',1)['options'][0]['used']);self.close_phase();r=self.g.state('a')['result'];self.assertTrue(r['auto']);self.assertIn(r['ranks'][0]['w']['id'],['j:1','j:2']);self.assertEqual(r['total'],0)
    def test_alternate_and_search(self):
        self.g.db.execute("update state set letter='づ'");self.assertEqual(self.g.search('ず',1)['options'][0]['id'],'j:3');self.assertEqual(self.g.search('づし',1)['options'][0]['id'],'j:4')
        self.g.db.execute("update state set letter='し'");self.assertEqual(self.g.search('ら',1)['options'][0]['id'],'j:2');self.assertEqual(self.g.search('し',1)['options'][0]['id'],'j:1');self.assertEqual(self.g.search('あ',1)['options'],[])
    def test_empty_search(self):
        for isolated in (False,True):
            kwargs={'isolated':isolated,'minimum':0}
            self.g.db.execute("update state set letter='し'")
            self.g.pool_cache.clear()
            for q in ('',' 　'):
                self.assertEqual(self.g.search(q,1,**kwargs),{'options':[],'message':'候補が複数あります。もう少し入力してください'})
            self.g.db.execute("update state set letter='づ'")
            self.g.pool_cache.clear()
            for q in ('',' 　'):
                self.assertEqual([w['id'] for w in self.g.search(q,1,**kwargs)['options']],['j:3'])
            self.assertEqual(self.g.search('',2,**kwargs)['message'],'ラウンドが変わりました')
            self.assertEqual(self.g.search('abc',1,**kwargs)['options'],[])
    def test_update(self):
        pending=self.lex.with_name(self.lex.name+'.pending');incoming={('獅子','しし'),('しんし','しんし')};report=refresh(self.lex,pending,incoming,min_count=1);self.assertEqual(report['added'],1);self.assertEqual(report['removed'],1)
        self.g.vote('a',1,'n:["しお","しお"]');self.close_phase();self.assertEqual(self.g.state('a')['result']['ranks'][0]['w']['word'],'しお');self.assertTrue(pending.exists());self.close_phase();self.assertFalse(pending.exists());self.assertIsNone(self.g.db.execute("select * from lex.words where jmdict=0 and word='しお'").fetchone());self.assertEqual(self.g.db.execute("select word,hint from lex.words where id='j:2'").fetchone()[:],('しらし','test'));self.assertEqual(self.g.history('',0)['items'][0]['word'],'しお')
if __name__=='__main__': unittest.main()
