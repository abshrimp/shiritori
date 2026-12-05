import gzip
import hashlib
import io
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app.nicoime_review import BASELINE, confirm_pairs, write_baseline
from tools.setup_dictionary import ensure_baseline


class AuditedSetup(unittest.TestCase):
    def test_remote_baseline_is_pinned_and_existing_baseline_is_verified(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            source = root / 'source.gz'
            write_baseline(source, {('獅子', 'しし'), ('新語', 'しんご')})
            content = source.read_bytes()
            data = root / 'data'
            manifest = {'baseline': {
                'url': 'https://example.invalid/baseline.gz',
                'size': len(content), 'sha256': hashlib.sha256(content).hexdigest(),
                'entries': 2,
            }}
            with patch('urllib.request.urlopen', return_value=io.BytesIO(content)) as download:
                ensure_baseline(data, manifest)
                self.assertEqual((data / BASELINE).read_bytes(), content)
                download.assert_called_once()
            with patch('urllib.request.urlopen', side_effect=AssertionError('unexpected download')):
                ensure_baseline(data, manifest)
                (data / BASELINE).write_bytes(b'corrupt')
                with self.assertRaises(ValueError):
                    ensure_baseline(data, manifest)

    def test_bad_remote_baseline_is_not_published(self):
        with tempfile.TemporaryDirectory() as td:
            data = Path(td)
            manifest = {'baseline': {'url': 'https://example.invalid/baseline.gz',
                                      'size': 3, 'sha256': '0' * 64, 'entries': 1}}
            with patch('urllib.request.urlopen', return_value=io.BytesIO(b'bad')):
                with self.assertRaises(ValueError):
                    ensure_baseline(data, manifest)
            self.assertFalse((data / BASELINE).exists())

    def test_lexical_evidence_respects_spelling_reading_and_sense_restrictions(self):
        xml = """<?xml version="1.0"?>
        <!DOCTYPE JMdict [<!ENTITY n "noun (common) (futsuumeishi)">]>
        <JMdict>
        <entry><k_ele><keb>新語</keb></k_ele><k_ele><keb>新しい語</keb></k_ele>
        <r_ele><reb>しんご</reb><re_restr>新語</re_restr></r_ele>
        <sense><pos>&n;</pos><stagk>新語</stagk><stagr>しんご</stagr></sense></entry>
        <entry><k_ele><keb>走る</keb></k_ele><r_ele><reb>はしる</reb></r_ele>
        <sense><pos>Godan verb with 'ru' ending</pos></sense></entry>
        <entry><k_ele><keb>古語</keb></k_ele><r_ele><reb>こご</reb></r_ele>
        <sense><pos>&n;</pos><misc>archaic</misc></sense></entry>
        </JMdict>"""
        candidates = {('新語','しんご'), ('新語','しんこ'), ('新しい語','しんご'),
                      ('走る','はしる'), ('古語','こご'), ('未登録','みとうろく')}
        with patch('app.priority_dictionary.download',
                   side_effect=lambda path: path.write_bytes(gzip.compress(xml.encode()))):
            self.assertEqual(confirm_pairs(candidates, min_entries=1), {('新語','しんご')})
            with self.assertRaises(ValueError):
                confirm_pairs(candidates)
