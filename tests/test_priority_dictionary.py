import gzip, pathlib, shutil, sqlite3, tempfile, unittest
from contextlib import closing
from unittest.mock import patch, call
from app.priority_dictionary import add_priority, has_priority, priority, TABLE
from app.server import Game
from app.update_dictionary import refresh
from test_game import SCHEMA,row

class Priority(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.root=pathlib.Path(self.tmp.name);self.lex=self.root/'dictionary.sqlite3'
        self.state=self.root/'state.sqlite3'
        self.rows=[row('j:1','獅子','しし'),row('j:2','しらし','しらし'),row('n:["しお","しお"]','しお','しお',0,'しお')]
        with closing(sqlite3.connect(self.lex)) as db,db:
            db.executescript(SCHEMA);db.executemany('INSERT INTO words VALUES(?,?,?,?,?,?,?,?,?,?)',self.rows)
        self.g=None
    def tearDown(self):
        if self.g:self.g.db.close()
        self.tmp.cleanup()
    def source(self):
        path=self.root/'JMdict.gz'
        xml='''<?xml version="1.0" encoding="UTF-8"?>
        <JMdict><entry><ent_seq>1</ent_seq>
        <k_ele><keb>獅子</keb><ke_pri>nf03</ke_pri></k_ele>
        <r_ele><reb>しし</reb><re_pri>ichi1</re_pri></r_ele>
        <r_ele><reb>しらし</reb><re_pri>nf01</re_pri></r_ele>
        </entry><entry><ent_seq>2</ent_seq>
        <r_ele><reb>しらし</reb><re_pri>nf48</re_pri></r_ele>
        </entry></JMdict>'''
        with gzip.open(path,'wb') as f:f.write(xml.encode())
        return path
    def enrich(self,target=None):
        with closing(sqlite3.connect(target or self.lex)) as db,db:
            report=add_priority(db,self.source())
            self.assertEqual(report,{'matched':2,'weighted':2,'entries':2})
            self.assertEqual(dict(db.execute('SELECT id,weight FROM auto_priority')),{'j:1':100,'j:2':10})
    def start(self):
        self.g=Game(self.lex,self.state,aligned=False)
    def choose(self,ticket=0,index=0):
        s=self.g.s();base,chars,minimum=self.g.pool(s)
        with patch('app.server.secrets.randbelow',side_effect=[ticket,index]) as draw:
            result=self.g.auto_word(base,chars,minimum)
        return result,draw
    def close_phase(self):
        self.g.db.execute('UPDATE state SET deadline=0');self.g.advance()
    def add_homophones(self):
        with closing(sqlite3.connect(self.lex)) as db,db:
            db.executemany('INSERT INTO words VALUES(?,?,?,?,?,?,?,?,?,?)',[
                row('j:3','四肢','しし'),row('j:4','死屍','しし'),
                row('j:5','志士','しし'),row('n:rare','しし','しし',0,'しし')])
    def search_ids(self,query,isolated=False):
        options=self.g.search(query,1,isolated=isolated,minimum=0)['options']
        return [r['id'] for r in options]
    def test_search_priority_order(self):
        self.add_homophones()
        with closing(sqlite3.connect(self.lex)) as db,db:
            db.execute(TABLE)
            db.executemany('INSERT INTO auto_priority VALUES(?,?)',[
                ('j:1',100),('j:3',60),('j:4',10)])
        self.start()
        expected=['j:1','j:3','j:4','j:5','n:rare']
        for isolated in (False,True):
            self.assertEqual(self.search_ids('しし',isolated),expected)
            self.assertEqual(self.search_ids('し',isolated),expected)
            self.assertEqual(self.search_ids('ら',isolated),['j:2'])
            self.assertEqual(self.search_ids('あ',isolated),[])
        self.g.db.execute("INSERT INTO usage VALUES('j:1',1)")
        self.g.pool_cache.clear()
        options=self.g.search('しし',1)['options']
        self.assertEqual([r['id'] for r in options],expected)
        self.assertTrue(options[0]['used'])
        self.assertFalse(options[1]['used'])
        self.g.db.execute("INSERT INTO blocked_words VALUES('j:1')")
        self.g.pool_cache.clear()
        for isolated in (False,True):
            self.assertEqual(self.search_ids('しし',isolated),expected[1:])
    def test_search_priority_without_metadata(self):
        self.add_homophones();self.start()
        expected=['j:3','j:5','j:4','j:1','n:rare']
        for isolated in (False,True):
            self.assertEqual(self.search_ids('しし',isolated),expected)
    def test_weight_levels(self):
        for tags,expected in [(['nf01'],100),(['nf05'],100),(['nf06'],60),(['nf10'],60),(['nf11','ichi1'],30),(['spec2'],30),(['nf48'],10),(['news2'],10),([],1),(['nf99'],1)]:
            self.assertEqual(priority(tags),expected)
    def test_exact_weighted_draw_and_cycle(self):
        self.enrich();self.start()
        for ticket,expected in [(0,'j:1'),(9_999,'j:1'),(10_000,'j:2'),(10_009,'j:2')]:
            result,draw=self.choose(ticket);self.assertEqual(result['id'],expected);self.assertEqual(draw.call_args_list,[call(10_010),call(1)])
        # Exhaust JMdict in this cycle before moving to Nico.
        self.g.db.execute("INSERT INTO usage VALUES('j:1',1),('j:2',1)")
        self.g.pool_cache.clear()
        result,draw=self.choose();self.assertEqual(result['jmdict'],0);draw.assert_not_called()
        self.assertEqual(self.g.state('a')['cycle'],1)
        self.close_phase()
        self.assertEqual(self.g.state('a')['result']['ranks'][0]['w']['id'],self.rows[2][0])
        self.assertTrue(self.g.state('a')['result']['auto'])
        # All eligible entries now have usage=1. Same current letter permits cycle 2.
        self.g.pool_cache.clear()
        self.assertEqual(self.g.state('a')['cycle'],2)
        result,draw=self.choose();self.assertEqual(result['id'],'j:1');self.assertEqual(draw.call_args_list,[call(10_010),call(1)])
    def test_many_rare_words_do_not_outweigh_common_tier(self):
        self.enrich()
        with closing(sqlite3.connect(self.lex)) as db,db:
            db.executemany('INSERT INTO words VALUES(?,?,?,?,?,?,?,?,?,?)',[row(f'j:{i}',f'し{i}し','しし') for i in range(3,1003)])
        self.start()
        result,draw=self.choose(9_999)
        self.assertEqual(result['id'],'j:1')
        self.assertEqual(draw.call_args_list,[call(10_011),call(1)])
        result,draw=self.choose(10_010,999)
        self.assertEqual(result['id'],'j:999')
        self.assertEqual(draw.call_args_list,[call(10_011),call(1000)])
    def test_old_schema_then_boundary_activation_and_nico_refresh(self):
        self.start()
        result,draw=self.choose();self.assertEqual(result['jmdict'],1);draw.assert_not_called()
        pending=self.lex.with_name(self.lex.name+'.pending')
        shutil.copyfile(self.lex,pending);self.enrich(pending)
        self.assertFalse(has_priority(self.g.db,'lex'))
        self.g.apply_pending()
        self.assertTrue(has_priority(self.g.db,'lex'))
        result,draw=self.choose(10_000);self.assertEqual(result['id'],'j:2');self.assertEqual(draw.call_args_list,[call(10_010),call(1)])
        refresh(self.lex,pending,{('しお','しお'),('しんし','しんし')},min_count=1)
        with closing(sqlite3.connect(pending)) as db:
            self.assertEqual(dict(db.execute('SELECT id,weight FROM auto_priority')),{'j:1':100,'j:2':10})
            self.assertEqual(db.execute('SELECT count(*) FROM words WHERE jmdict=0').fetchone()[0],2)
    def test_human_vote_and_blocked_word_take_precedence(self):
        self.enrich();self.start()
        self.g.db.execute("INSERT INTO blocked_words VALUES('j:1')")
        self.g.pool_cache.clear()
        result,draw=self.choose();self.assertEqual(result['id'],'j:2');self.assertEqual(draw.call_args_list,[call(10),call(1)])
        self.g.vote('a',1,self.rows[2][0]);self.close_phase()
        result=self.g.state('a')['result']
        self.assertFalse(result['auto']);self.assertEqual(result['ranks'][0]['w']['id'],self.rows[2][0])
