import gzip, hashlib, pathlib, sqlite3, tempfile, unittest
from contextlib import closing
from unittest.mock import patch
from tools.reload_dictionary import reload_release
from app.instance_lock import acquire
import os

SCHEMA = """CREATE TABLE words(id TEXT PRIMARY KEY,word TEXT NOT NULL,reading TEXT NOT NULL,initial TEXT NOT NULL,last TEXT NOT NULL,usage TEXT NOT NULL,jmdict INTEGER NOT NULL,nico TEXT,hint TEXT,aliases TEXT NOT NULL);
CREATE INDEX prefix ON words(initial,reading);
CREATE INDEX usages ON words(usage);"""
STATE = """CREATE TABLE usage(key TEXT PRIMARY KEY,n INTEGER NOT NULL);
CREATE TABLE votes(attempt INTEGER,client TEXT,word TEXT,PRIMARY KEY(attempt,client));
CREATE TABLE blocked_words(id TEXT PRIMARY KEY);
CREATE TABLE blocked_spellings(word TEXT PRIMARY KEY);
CREATE TABLE history(round INTEGER PRIMARY KEY,word TEXT);
INSERT INTO usage VALUES('j:1',2),('j:2',3);
INSERT INTO votes VALUES(1,'a','j:2:しし');
INSERT INTO blocked_words VALUES('j:2:しし');
INSERT INTO blocked_spellings VALUES('獅子（lion）');
INSERT INTO history VALUES(1,'獅子（lion）');"""


class ReleaseReload(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.data=pathlib.Path(tmp.name)
        self.lex=self.data/'dictionary.sqlite3'
        self.state=self.data/'state.sqlite3'
        release=self.data/'release.sqlite3'
        with closing(sqlite3.connect(self.lex)) as db, db:
            db.executescript(SCHEMA)
            db.execute("INSERT INTO words VALUES('j:2:しし','獅子（lion）','しし','し','し','j:2',1,NULL,'lion','[]')")
        with closing(sqlite3.connect(self.state)) as db, db:
            db.executescript(STATE)
        with closing(sqlite3.connect(release)) as db, db:
            db.executescript(SCHEMA)
            db.executescript("""CREATE TABLE merged_words(original_id TEXT PRIMARY KEY,canonical_id TEXT NOT NULL,original_row TEXT NOT NULL);
            CREATE TABLE merged_usage(old_key TEXT PRIMARY KEY,canonical_key TEXT NOT NULL);
            INSERT INTO words VALUES('j:1:しし','獅子','しし','し','し','j:1',1,NULL,NULL,'[]');
            INSERT INTO merged_words VALUES('j:2:しし','j:1:しし','{}');
            INSERT INTO merged_usage VALUES('j:2','j:1');""")
        raw=release.read_bytes()
        self.archive=self.data/'release.gz'
        compressed=gzip.compress(raw)
        self.archive.write_bytes(compressed)
        self.manifest={'tag':'fixture','url':'https://example.invalid/release.gz','entries':1,
            'compressed_size':len(compressed),'compressed_sha256':hashlib.sha256(compressed).hexdigest(),
            'sqlite_size':len(raw),'sqlite_sha256':hashlib.sha256(raw).hexdigest()}
        self.addCleanup(patch.stopall)
        patch('tools.reload_dictionary.shutil.disk_usage',return_value=type('Disk',(),{'free':10**12})()).start()

    def rows(self, path, query):
        with closing(sqlite3.connect(path)) as db:
            return db.execute(query).fetchall()

    def reload(self):
        return reload_release(self.data,self.archive,self.manifest)

    def test_reload_and_repeat(self):
        (self.data/'dictionary.sqlite3.nico-date').write_text('today')
        result=self.reload()
        self.assertEqual(self.rows(self.lex,'SELECT word,hint FROM words'),[('獅子',None)])
        self.assertEqual(self.rows(self.state,'SELECT * FROM usage'),[('j:1',5)])
        self.assertEqual(self.rows(self.state,'SELECT word FROM votes'),[('j:1:しし',)])
        self.assertIn(('j:1:しし',),self.rows(self.state,'SELECT id FROM blocked_words'))
        self.assertIn(('獅子',),self.rows(self.state,'SELECT word FROM blocked_spellings'))
        self.assertEqual(self.rows(self.state,'SELECT word FROM history'),[('獅子（lion）',)])
        self.assertFalse((self.data/'dictionary.sqlite3.nico-date').exists())
        backup=pathlib.Path(result['backup'])
        self.assertEqual(self.rows(backup/'dictionary.sqlite3','SELECT word FROM words'),[('獅子（lion）',)])
        self.reload()
        self.assertEqual(self.rows(self.state,'SELECT * FROM usage'),[('j:1',5)])

    def test_bad_digest(self):
        self.manifest['compressed_sha256']='0'*64
        with self.assertRaises(ValueError):
            self.reload()
        self.assertEqual(self.rows(self.lex,'SELECT word FROM words'),[('獅子（lion）',)])
        self.assertEqual(self.rows(self.state,'SELECT sum(n) FROM usage'),[(5,)])

    def test_pending_and_lock(self):
        pending=self.data/'dictionary.sqlite3.pending'
        pending.write_bytes(b'pending')
        with self.assertRaises(RuntimeError):
            self.reload()
        self.assertEqual(pending.read_bytes(),b'pending')
        pending.unlink()
        fd=acquire(self.data/'state.sqlite3.lock')
        try:
            with self.assertRaises(RuntimeError):
                self.reload()
        finally:
            os.close(fd)

    def test_unmapped_vote_rolls_back(self):
        with closing(sqlite3.connect(self.state)) as db, db:
            db.execute("INSERT INTO votes VALUES(1,'b','missing')")
        with self.assertRaisesRegex(ValueError,'active vote'):
            self.reload()
        self.assertEqual(self.rows(self.state,'SELECT * FROM usage ORDER BY key'),[('j:1',2),('j:2',3)])
        self.assertEqual(self.rows(self.lex,'SELECT word FROM words'),[('獅子（lion）',)])
