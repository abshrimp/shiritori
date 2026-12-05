"""Regression tests for the audited one-kanji standalone policy."""
import pathlib, sqlite3, tempfile, unittest
from contextlib import closing
from app.update_dictionary import refresh
from test_game import SCHEMA, row


class DictionaryQuality(unittest.TestCase):
    def test_kanji_policy_preserves_lexical_words_and_links(self):
        with tempfile.TemporaryDirectory() as td:
            src=pathlib.Path(td)/'dictionary.sqlite3'
            dest=src.with_suffix('.pending')
            with closing(sqlite3.connect(src)) as db, db:
                db.executescript(SCHEMA)
                db.executemany('INSERT INTO words VALUES(?,?,?,?,?,?,?,?,?,?)',[
                    row('j:1','京','きょう'),
                    row('j:2','猫','ねこ'),
                    row('n:["劦","きょう"]','劦','きょう',0,'劦'),
                ])
                db.execute('CREATE TABLE single_kanji_allowlist(word TEXT,reading TEXT,PRIMARY KEY(word,reading))')
                db.execute("INSERT INTO single_kanji_allowlist VALUES('百','ひゃく')")
            incoming={('京','きょう'),('猫','ねこ'),('劦','きょう'),('珙','きょう'),
                      ('百','ひゃく'),('百','ひゃくまる'),('京都','きょうと')}
            refresh(src,dest,incoming,min_count=1)
            with closing(sqlite3.connect(dest)) as db:
                self.assertEqual(set(db.execute('SELECT word,reading,nico FROM words')),{
                    ('京','きょう','京'),('猫','ねこ','猫'),('百','ひゃく','百'),('京都','きょうと','京都')})
                self.assertEqual(db.execute('SELECT * FROM single_kanji_allowlist').fetchall(),[('百','ひゃく')])
            dest.replace(src)
            result=refresh(src,dest,incoming,min_count=1)
            self.assertEqual(result['added'],0)
            self.assertEqual(result['removed'],0)

    def test_legacy_dictionary_without_policy(self):
        with tempfile.TemporaryDirectory() as td:
            src=pathlib.Path(td)/'dictionary.sqlite3'
            dest=src.with_suffix('.pending')
            with closing(sqlite3.connect(src)) as db, db:
                db.executescript(SCHEMA)
                db.execute('INSERT INTO words VALUES(?,?,?,?,?,?,?,?,?,?)',row('j:1','京','きょう'))
            refresh(src,dest,{('劦','きょう')},min_count=1)
            with closing(sqlite3.connect(dest)) as db:
                self.assertEqual(db.execute("SELECT count(*) FROM words WHERE word='劦'").fetchone()[0],1)
