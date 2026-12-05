import os
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from app.nicoime_review import BASELINE, DATABASE, collect, last_collection, list_reviews, stage_approved, write_baseline
from app.server import Game
from app.update_dictionary import refresh
from test_game import SCHEMA, row
from tools.backup import backup
from tools.restore import restore


class NicoimeReview(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.data = Path(tmp.name)
        self.dictionary = self.data / 'dictionary.sqlite3'
        self.pending = self.data / 'dictionary.sqlite3.pending'
        self.baseline = {('獅子', 'しし'), ('未採用', 'しんし')}
        write_baseline(self.data / BASELINE, self.baseline)
        with closing(sqlite3.connect(self.dictionary)) as db, db:
            db.executescript(SCHEMA)
            db.execute('CREATE TABLE audited_release(tag TEXT PRIMARY KEY)')
            db.execute('INSERT INTO words VALUES(?,?,?,?,?,?,?,?,?,?)', row('j:1', '獅子', 'しし'))
        disk = patch.dict(os.environ, {'MIN_FREE_MIB': '0'})
        disk.start()
        self.addCleanup(disk.stop)
        evidence = patch('app.nicoime_review.confirm_pairs', side_effect=lambda pairs: {p for p in pairs if p == ('新語','しんし')})
        evidence.start()
        self.addCleanup(evidence.stop)

    def collect(self, incoming, day='2026-12-05'):
        return collect(self.data, incoming, day, min_count=1)

    def test_only_new_pairs_are_queued_and_rejections_survive_reappearance(self):
        self.assertEqual(self.collect(self.baseline)['new_for_review'], 0)
        new = ('𠮷', 'しんし')
        current = {('獅子', 'しし'), new}
        self.assertEqual(self.collect(current)['new_for_review'], 1)
        records = list_reviews(self.data, 'pending')
        added = next(item for item in records if item['change'] == 'added')
        self.assertEqual(added['word'], new[0])
        stage_approved(self.data)
        self.assertEqual(list_reviews(self.data, 'rejected')[0]['reason'], 'standalone_kanji')
        self.collect({('獅子', 'しし')})
        result = self.collect(self.baseline | {new}, day='2026-12-06')
        self.assertEqual((result['new_for_review'], result['returned']), (0, 2))
        self.assertEqual(last_collection(self.data), '2026-12-06')
        self.assertTrue(list_reviews(self.data, 'rejected')[0]['present'])
        self.assertFalse(self.pending.exists())

    def test_approved_snapshot_is_idempotent_and_upstream_removal_is_informational(self):
        incoming = self.baseline | {('新語', 'しんし'), ('獅子', 'しし')}
        self.collect(incoming)
        self.assertEqual(stage_approved(self.data)['added'], 1)
        self.pending.replace(self.dictionary)
        self.collect(self.baseline)
        self.assertEqual(stage_approved(self.data)['added'], 0)
        self.assertFalse(self.pending.exists())
        with closing(sqlite3.connect(self.dictionary)) as db:
            self.assertEqual(set(db.execute('SELECT word FROM words')), {('獅子',), ('新語',)})
        with self.assertRaisesRegex(ValueError, 'require Nico IME review'):
            refresh(self.dictionary, self.pending, incoming, min_count=1)

    def test_new_pairs_without_independent_evidence_are_rejected(self):
        self.collect(self.baseline | {('架空語', 'しんし')})
        self.assertEqual(stage_approved(self.data)['added'], 0)
        self.assertEqual(list_reviews(self.data, 'rejected')[0]['reason'], 'no_independent_noun_evidence')
        self.assertFalse(self.pending.exists())

    def test_evidence_failure_does_not_decide_or_publish(self):
        self.collect(self.baseline | {('新語', 'しんし')})
        with patch('app.nicoime_review.confirm_pairs', side_effect=OSError('offline')):
            with self.assertRaises(OSError):
                stage_approved(self.data)
        self.assertEqual(len(list_reviews(self.data, 'pending')), 1)
        self.assertFalse(self.pending.exists())

    def test_review_database_backed_up_and_restored(self):
        self.collect(self.baseline)
        with closing(Game(self.dictionary, self.data / 'state.sqlite3').db):
            saved = backup(self.data, self.data / 'backups')
        self.assertTrue((saved / DATABASE).is_file())
        self.collect(self.baseline | {('新語', 'しんし')})
        self.assertEqual(len(list_reviews(self.data, 'pending')), 1)
        restore(saved, self.data)
        self.assertEqual(list_reviews(self.data, 'pending'), [])


if __name__ == '__main__':
    unittest.main()
