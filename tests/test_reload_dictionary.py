import gzip, hashlib, pathlib, sqlite3, tempfile, unittest
from contextlib import closing
from unittest.mock import patch
from tools.reload_dictionary import reload_release
from app.server import Game
from app.release_activation import generation, state_generation, synchronize
from app.instance_lock import acquire
import os

SCHEMA = """CREATE TABLE words(id TEXT PRIMARY KEY,word TEXT NOT NULL,reading TEXT NOT NULL,initial TEXT NOT NULL,last TEXT NOT NULL,usage TEXT NOT NULL,jmdict INTEGER NOT NULL,nico TEXT,hint TEXT,aliases TEXT NOT NULL);
CREATE INDEX prefix ON words(initial,reading);
CREATE INDEX usages ON words(usage);"""


class ReleaseReload(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.data=pathlib.Path(tmp.name)
        self.lex=self.data/'dictionary.sqlite3'
        self.state=self.data/'state.sqlite3'
        self.pending=self.data/'dictionary.sqlite3.pending'
        release=self.data/'release.sqlite3'
        with closing(sqlite3.connect(self.lex)) as db, db:
            db.executescript(SCHEMA)
            db.execute("INSERT INTO words VALUES('j:2:しし','獅子（lion）','しし','し','し','j:2',1,NULL,'lion','[]')")
            db.executescript("CREATE TABLE auto_priority(id TEXT PRIMARY KEY,weight INTEGER); INSERT INTO auto_priority VALUES('j:2:しし',30);")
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
        disk=patch('tools.reload_dictionary.shutil.disk_usage',return_value=type('Disk',(),{'free':10**12})())
        disk.start();self.addCleanup(disk.stop)
        self.t=1800000005000
        clock=patch('app.server.now',side_effect=lambda:self.t)
        clock.start();self.addCleanup(clock.stop)
        self.g=Game(self.lex,self.state)
        self.addCleanup(self.close)
        self.g.db.executemany('INSERT INTO usage VALUES(?,?)',[('j:1',2),('j:2',3)])
        self.g.db.execute('INSERT INTO votes VALUES(?,?,?)',(self.g.s()['attempt'],'voter','j:2:しし'))

    def close(self):
        if self.g:
            self.g.db.close()
            self.g=None

    def rows(self, path, query):
        with closing(sqlite3.connect(path)) as db:
            return db.execute(query).fetchall()

    def reload(self):
        return reload_release(self.data,self.archive,self.manifest)

    def test_running_game_activates_at_boundary(self):
        state_lock=acquire(self.data/'state.sqlite3.lock')
        try:
            (self.data/'dictionary.sqlite3.nico-date').write_text('today')
            result=self.reload()
            self.assertTrue(self.pending.exists())
            self.assertEqual(self.rows(self.lex,'SELECT word FROM words'),[('獅子（lion）',)])
            self.assertEqual(self.rows(self.state,'SELECT word FROM votes'),[('j:2:しし',)])
            self.t+=25000
            self.g.advance()
            self.assertEqual(self.g.s()['phase'],'results')
            self.assertTrue(self.pending.exists())
            self.g.db.execute("INSERT INTO blocked_words VALUES('j:2:しし')")
            self.g.db.execute("INSERT INTO blocked_spellings VALUES('獅子（lion）')")
            self.t+=5000
            self.g.advance()
            self.assertFalse(self.pending.exists())
            self.assertEqual(self.g.s()['phase'],'vote')
            self.assertEqual(self.rows(self.lex,'SELECT word,hint FROM words'),[('獅子',None)])
            self.assertEqual(self.rows(self.state,'SELECT * FROM usage'),[('j:1',6)])
            self.assertIn(('j:1:しし',),self.rows(self.state,'SELECT id FROM blocked_words'))
            self.assertIn(('獅子',),self.rows(self.state,'SELECT word FROM blocked_spellings'))
            self.assertEqual(self.rows(self.state,'SELECT word FROM history'),[('獅子（lion）',)])
            self.assertFalse((self.data/'dictionary.sqlite3.nico-date').exists())
            self.assertEqual(generation(self.g.db,'lex')[0],result['generation'])
            self.assertEqual(state_generation(self.g.db),result['generation'])
            self.assertEqual(self.rows(self.data/'dictionary.sqlite3.previous','SELECT word FROM words'),[('獅子（lion）',)])
            self.assertFalse(synchronize(self.g.db))
        finally:
            os.close(state_lock)

    def test_crash_after_rename_recovers_before_serving(self):
        result=self.reload()
        self.close()
        self.pending.replace(self.lex)
        self.g=Game(self.lex,self.state)
        self.assertEqual(self.rows(self.state,'SELECT * FROM usage'),[('j:1',5)])
        self.assertEqual(self.rows(self.state,'SELECT word FROM votes'),[('j:1:しし',)])
        self.assertEqual(state_generation(self.g.db),result['generation'])
        self.close()
        self.g=Game(self.lex,self.state)
        self.assertEqual(self.rows(self.state,'SELECT * FROM usage'),[('j:1',5)])

    def test_bad_digest(self):
        self.manifest['compressed_sha256']='0'*64
        with self.assertRaises(ValueError):
            self.reload()
        self.assertFalse(self.pending.exists())
        self.assertEqual(self.rows(self.lex,'SELECT word FROM words'),[('獅子（lion）',)])
        self.assertEqual(self.rows(self.state,'SELECT sum(n) FROM usage'),[(5,)])

    def test_pending_and_update_lock(self):
        self.pending.write_bytes(b'pending')
        with self.assertRaises(RuntimeError):
            self.reload()
        self.assertEqual(self.pending.read_bytes(),b'pending')
        self.pending.unlink()
        fd=acquire(self.data/'dictionary.sqlite3.update.lock')
        try:
            with self.assertRaises(RuntimeError):
                self.reload()
        finally:
            os.close(fd)

    def test_backup_lock_defers_activation(self):
        self.reload()
        self.g.db.execute('DELETE FROM votes')
        fd=acquire(self.data/'backup-operation.lock')
        try:
            self.g.apply_pending()
            self.assertTrue(self.pending.exists())
        finally:
            os.close(fd)
        self.g.apply_pending()
        self.assertFalse(self.pending.exists())

    def test_unmapped_vote_recovery_rolls_back_state(self):
        self.reload()
        self.g.db.execute("INSERT INTO votes VALUES(1,'b','missing')")
        self.close()
        self.pending.replace(self.lex)
        with closing(sqlite3.connect(self.state,isolation_level=None)) as db:
            db.execute('ATTACH DATABASE ? AS lex',(self.lex.as_uri()+'?mode=ro',))
            with self.assertRaisesRegex(ValueError,'active vote'):
                synchronize(db)
            self.assertEqual(state_generation(db),'')
        self.assertEqual(self.rows(self.state,'SELECT * FROM usage ORDER BY key'),[('j:1',2),('j:2',3)])

    def test_release_preserves_shared_usage_across_distinct_readings(self):
        # A full title and its abbreviation remain separately searchable, but
        # both inherit the usage of the canonical entry at activation.
        release = self.data / 'release.sqlite3'
        with closing(sqlite3.connect(release)) as db, db:
            db.executemany('INSERT INTO words VALUES(?,?,?,?,?,?,?,?,?,?)', [
                ('n:full', '獅子の像', 'ししのぞう', 'し', 'う', 'j:1', 0, None, None, '[]'),
                ('n:unused', '白', 'しろ', 'し', 'ろ', 'n:unused', 0, None, None, '[]'),
            ])
        raw = release.read_bytes()
        compressed = gzip.compress(raw)
        self.archive.write_bytes(compressed)
        self.manifest.update(entries=3, compressed_size=len(compressed),
                             compressed_sha256=hashlib.sha256(compressed).hexdigest(),
                             sqlite_size=len(raw), sqlite_sha256=hashlib.sha256(raw).hexdigest())
        self.reload()
        self.g.db.execute('DELETE FROM votes')
        self.g.apply_pending()
        self.assertFalse(self.pending.exists())
        attempt = self.g.s()['attempt']
        for reading, expected_id in [('しし', 'j:1:しし'), ('ししのぞう', 'n:full')]:
            options = self.g.search(reading, attempt)['options']
            self.assertEqual([(option['id'], option['used']) for option in options],
                             [(expected_id, True)])
        self.assertEqual(self.rows(self.state, 'SELECT n FROM usage WHERE key=\'j:1\''),
                         [(5,)])
        self.assertFalse(self.g.search('しろ', attempt)['options'][0]['used'])
