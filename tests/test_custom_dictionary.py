"""Manual dictionary registration persists across staged dictionary replacement."""
import gzip
import hashlib
import os
import pathlib
import sqlite3
import tempfile
import unittest
from contextlib import closing
from unittest.mock import patch

from app.custom_dictionary import stage, list_words, identifier
from app.instance_lock import acquire
from app.server import Game
from app.update_dictionary import refresh
from tools.reload_dictionary import reload_release
from test_game import SCHEMA, row


class CustomDictionary(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.data=pathlib.Path(tmp.name)
        self.lex=self.data/'dictionary.sqlite3'
        self.pending=self.data/'dictionary.sqlite3.pending'
        self.state=self.data/'state.sqlite3'
        with closing(sqlite3.connect(self.lex)) as db, db:
            db.executescript(SCHEMA)
            db.executemany('INSERT INTO words VALUES(?,?,?,?,?,?,?,?,?,?)',[
                row('j:1','獅子','しし',aliases=['獅子','しし']),
                row('j:2','駒','こま'),
            ])
        env=patch.dict(os.environ,{'MIN_FREE_MIB':'0'})
        env.start()
        self.addCleanup(env.stop)

    def edit(self, action='add-word', word='白猫', reading='シロネコ'):
        return stage(self.data,action,word,reading)

    def activate(self):
        self.pending.replace(self.lex)

    def test_stage_validate_remove_and_readd(self):
        for word,reading in [('獅子','しし'),('しし','シシ'),('新幹線','しんかんせん'),('単語','abc'),('','しろねこ')]:
            with self.assertRaises(ValueError):
                self.edit(word=word,reading=reading)
            self.assertFalse(self.pending.exists())
        with self.assertRaises(ValueError):
            self.edit('remove-word','獅子','しし')
        result=self.edit()
        self.assertEqual(result['reading'],'しろねこ')
        self.assertEqual(result['id'],identifier('白猫','しろねこ'))
        self.assertEqual(list_words(self.lex),[])
        self.assertEqual(len(list_words(self.pending)),1)
        with self.assertRaises(RuntimeError):
            self.edit()
        self.activate()
        self.assertTrue(list_words(self.lex)[0]['active'])
        with self.assertRaises(ValueError):
            self.edit()
        self.edit('remove-word')
        self.activate()
        self.assertEqual(list_words(self.lex),[])
        self.assertEqual(self.edit()['id'],result['id'])

    def test_daily_update_keeps_manual_id_and_links_article(self):
        ident=self.edit()['id']
        self.activate()
        incoming={('獅子','しし'),('白猫','しろねこ')}
        refresh(self.lex,self.pending,incoming,min_count=1)
        self.activate()
        with closing(sqlite3.connect(self.lex)) as db:
            self.assertEqual(db.execute("SELECT id,jmdict,nico FROM words WHERE word='白猫'").fetchall(),[(ident,0,'白猫')])
        refresh(self.lex,self.pending,{('獅子','しし')},min_count=1)
        self.activate()
        with closing(sqlite3.connect(self.lex)) as db:
            self.assertEqual(db.execute("SELECT id,nico FROM words WHERE word='白猫'").fetchall(),[(ident,None)])
            self.assertEqual(db.execute('SELECT action FROM custom_word_log').fetchall(),[('add-word',)])

    def release(self, collision=False):
        path=self.data/'release.sqlite3'
        path.unlink(missing_ok=True)
        with closing(sqlite3.connect(path)) as db, db:
            db.executescript(SCHEMA)
            db.executescript('CREATE TABLE merged_words(original_id TEXT PRIMARY KEY,canonical_id TEXT NOT NULL);CREATE TABLE merged_usage(old_key TEXT PRIMARY KEY,canonical_key TEXT NOT NULL);')
            db.executemany('INSERT INTO words VALUES(?,?,?,?,?,?,?,?,?,?)',[
                row('j:1','獅子','しし'),row('j:2','駒','こま')])
            if collision:
                db.execute('INSERT INTO words VALUES(?,?,?,?,?,?,?,?,?,?)',row('j:3','白猫','しろねこ'))
        raw=path.read_bytes()
        compressed=gzip.compress(raw)
        archive=self.data/'release.gz'
        archive.write_bytes(compressed)
        manifest={'tag':'fixture','url':'https://example.invalid/release.gz','entries':3 if collision else 2,
                  'compressed_size':len(compressed),'compressed_sha256':hashlib.sha256(compressed).hexdigest(),
                  'sqlite_size':len(raw),'sqlite_sha256':hashlib.sha256(raw).hexdigest()}
        return reload_release(self.data,archive,manifest)

    def test_release_preserves_registration_and_avoids_duplicates(self):
        ident=self.edit()['id']
        self.activate()
        self.release()
        self.activate()
        self.assertEqual(list_words(self.lex)[0]['id'],ident)
        self.assertTrue(list_words(self.lex)[0]['active'])
        self.release(collision=True)
        self.activate()
        self.assertFalse(list_words(self.lex)[0]['active'])
        with closing(sqlite3.connect(self.lex)) as db:
            self.assertEqual(db.execute("SELECT id FROM words WHERE word='白猫'").fetchall(),[('j:3',)])
        self.release()
        self.activate()
        self.assertTrue(list_words(self.lex)[0]['active'])
        self.edit('remove-word')
        self.activate()
        self.release()
        self.activate()
        self.assertEqual(list_words(self.lex),[])

    def test_running_game_round_boundary_and_usage(self):
        with patch('app.server.now',return_value=1800000005000):
            game=Game(self.lex,self.state,aligned=False)
        self.addCleanup(game.db.close)
        lock=acquire(self.data/'state.sqlite3.lock')
        self.addCleanup(os.close,lock)
        ident=self.edit()['id']
        with patch('app.server.now',return_value=1800000005001):
            self.assertEqual(game.search('しろねこ',1)['options'],[])
        with patch('app.server.now',return_value=1800000030000):
            game.advance()
            self.assertTrue(self.pending.exists())
        with patch('app.server.now',return_value=1800000035000):
            game.advance()
            self.assertFalse(self.pending.exists())
            self.assertEqual(game.search('しろねこ',2)['options'][0]['id'],ident)
            game.vote('voter',2,ident)
        self.edit('remove-word')
        with patch('app.server.now',return_value=1800000060000):
            game.advance()
            self.assertEqual(game.db.execute('SELECT id FROM history ORDER BY round DESC LIMIT 1').fetchone()[0],ident)
            self.assertTrue(self.pending.exists())
        with patch('app.server.now',return_value=1800000065000):
            game.advance()
            self.assertFalse(self.pending.exists())
            self.assertEqual(game.db.execute('SELECT n FROM usage WHERE key=?',(ident,)).fetchone()[0],1)
            self.assertIsNone(game.db.execute('SELECT 1 FROM lex.words WHERE id=?',(ident,)).fetchone())
