"""Track upstream IME changes independently of the playable dictionary."""
import csv
import gzip
import json
import os
import re
import shutil
import sqlite3
import tempfile
import unicodedata
from xml.etree import ElementTree as ET
from contextlib import closing
from io import TextIOWrapper
from pathlib import Path

from app.custom_dictionary import normalize, reconcile
from app.import_dictionary import ALT, tail
from app.instance_lock import acquire
from app.release_activation import fsync_directory, table_exists


DATABASE = 'nicoime-review.sqlite3'
BASELINE = 'nicoime-baseline.tsv.gz'
COLLECTION_LOCK = 'nicoime-collection.lock'
SINGLE_KANJI = re.compile(r'[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\U00020000-\U000323af]')
SCHEMA = '''
CREATE TABLE IF NOT EXISTS upstream (
    word TEXT NOT NULL, reading TEXT NOT NULL,
    present INTEGER NOT NULL CHECK(present IN (0,1)),
    PRIMARY KEY(word,reading)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS collection (
    singleton INTEGER PRIMARY KEY CHECK(singleton=1), day TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS review (
    id INTEGER PRIMARY KEY,
    change TEXT NOT NULL CHECK(change IN ('added','removed')),
    word TEXT NOT NULL, reading TEXT NOT NULL,
    decision TEXT NOT NULL DEFAULT 'pending' CHECK(decision IN ('pending','approved','rejected')),
    first_seen TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    decided_at TEXT,
    reason TEXT,
    UNIQUE(change,word,reading)
);
'''


def readonly(path):
    return sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True, timeout=15)


def last_collection(data):
    path = data / DATABASE
    if not path.is_file():
        return None
    with closing(readonly(path)) as db:
        columns = {column[1] for column in db.execute('PRAGMA table_info(collection)')}
        if not columns:
            return None
        day = 'day' if 'day' in columns else "''"
        row = db.execute(f'SELECT {day} FROM collection WHERE singleton=1').fetchone()
        return row[0] if row else None


def read_baseline(path):
    with gzip.open(path, 'rt', encoding='utf-8', newline='') as source:
        return {tuple(row) for row in csv.reader(source, delimiter='\t')}


def write_baseline(path, pairs):
    with path.open('xb') as raw, gzip.GzipFile(filename='', mode='wb', fileobj=raw, mtime=0) as compressed:
        with TextIOWrapper(compressed, encoding='utf-8', newline='') as stream:
            csv.writer(stream, delimiter='\t', lineterminator='\n').writerows(sorted(pairs))


def upgrade_review_schema(db):
    if 'present' not in {column[1] for column in db.execute('PRAGMA table_info(upstream)')}:
        db.execute('ALTER TABLE upstream ADD COLUMN present INTEGER NOT NULL DEFAULT 1 CHECK(present IN (0,1))')
        db.execute('INSERT OR IGNORE INTO upstream SELECT word,reading,0 FROM review')
    if 'day' not in {column[1] for column in db.execute('PRAGMA table_info(collection)')}:
        db.execute("ALTER TABLE collection ADD COLUMN day TEXT NOT NULL DEFAULT ''")
    if 'decided_at' not in {column[1] for column in db.execute('PRAGMA table_info(review)')}:
        db.execute('ALTER TABLE review ADD COLUMN decided_at TEXT')
    if 'reason' not in {column[1] for column in db.execute('PRAGMA table_info(review)')}:
        db.execute('ALTER TABLE review ADD COLUMN reason TEXT')


def collect(data, incoming, day, *, baseline=None, min_count=100000):
    """Commit the upstream snapshot and its review entries in one transaction."""
    if len(incoming) < min_count:
        raise ValueError('IME snapshot is unusually small')
    data = Path(data)
    path = data / DATABASE
    if not path.exists() and not (baseline or data / BASELINE).is_file():
        raise FileNotFoundError(f'Provide the pre-audit IME baseline at {data / BASELINE}')
    # Set private permissions even when the CLI is called directly.
    os.close(os.open(path, os.O_CREAT | os.O_WRONLY, 0o600))
    with closing(sqlite3.connect(path, timeout=15)) as db, db:
        db.executescript(SCHEMA)
        db.execute('BEGIN IMMEDIATE')
        upgrade_review_schema(db)
        if not db.execute('SELECT 1 FROM collection').fetchone():
            seed = read_baseline(baseline or data / BASELINE)
            if len(seed) < min_count or any(len(row) != 2 for row in seed):
                raise ValueError('Invalid IME baseline')
            db.executemany('INSERT INTO upstream VALUES(?,?,1)', seed)
        known = {(w, r): present for w, r, present in db.execute('SELECT * FROM upstream')}
        previous = {pair for pair, present in known.items() if present}
        added = incoming - known.keys()
        removed = previous - incoming
        returned = incoming - previous - added
        limit = max(10000, len(previous) // 10)
        if len(removed) > limit or len(added) + len(returned) > limit:
            raise ValueError('IME snapshot changed unusually much')
        for change, entries in (('added', added), ('removed', removed)):
            db.executemany('INSERT OR IGNORE INTO review(change,word,reading) VALUES(?,?,?)',
                           ((change, w, r) for w, r in sorted(entries)))
        db.executemany('INSERT INTO upstream VALUES(?,?,1)', added)
        db.executemany('UPDATE upstream SET present=0 WHERE word=? AND reading=?', removed)
        db.executemany('UPDATE upstream SET present=1 WHERE word=? AND reading=?', returned)
        db.execute('INSERT INTO collection VALUES(1,?) ON CONFLICT(singleton) DO UPDATE SET day=excluded.day', (day,))
    return {'new_for_review': len(added), 'removed': len(removed), 'returned': len(returned), 'snapshot': len(incoming)}


def list_reviews(data, decision):
    path = data / DATABASE
    if not path.is_file():
        return []
    with closing(readonly(path)) as db:
        if not table_exists(db, 'main', 'review'):
            return []
        db.row_factory = sqlite3.Row
        columns = {column[1] for column in db.execute('PRAGMA table_info(upstream)')}
        present = 'u.present' if 'present' in columns else 'u.word IS NOT NULL'
        return [dict(row) for row in db.execute(f'''SELECT r.*,{present} AS present FROM review r
            LEFT JOIN upstream u USING(word,reading) WHERE r.decision=? ORDER BY r.id''', (decision,))]


def approved_pairs(data):
    path = data / DATABASE
    if not path.is_file():
        return []
    with closing(readonly(path)) as db:
        if not table_exists(db, 'main', 'review'):
            return []
        return db.execute("SELECT word,reading FROM review WHERE change='added' AND decision='approved' ORDER BY id").fetchall()


def nico_id(word, reading):
    return 'n:' + json.dumps([word, reading], ensure_ascii=False, separators=(',', ':'))


def confirm_pairs(candidates, *, min_entries=100000):
    """Require independent lexical evidence for the exact spelling/reading.
    
    Only a JMdict noun sense whose spelling and reading restrictions match
    qualifies. Do not infer equivalence from a reading alone. Network or
    parsing errors abort the review transaction rather than rejecting words.
    """
    from app.priority_dictionary import BoundedReader, download
    from app.import_dictionary import norm
    wanted = set(candidates)
    if not wanted:
        return set()
    surfaces = {word for word, _ in wanted}
    confirmed = set()
    with tempfile.TemporaryDirectory(prefix='nico-evidence-') as directory:
        source = Path(directory) / 'JMdict.gz'
        download(source)
        with gzip.open(source, 'rb') as stream:
            events = iter(ET.iterparse(BoundedReader(stream), events=('start','end')))
            _, root = next(events)
            if root.tag != 'JMdict':
                raise ValueError('Invalid JMdict evidence')
            total = 0
            for event, entry in events:
                if event != 'end' or entry.tag != 'entry':
                    continue
                total += 1
                spellings = {k.findtext('keb') for k in entry.findall('k_ele')}
                for reading in entry.findall('r_ele'):
                    reb = reading.findtext('reb') or ''
                    rd = norm(reb)
                    restricted = {r.text for r in reading.findall('re_restr')}
                    allowed = set() if reading.find('re_nokanji') is not None else (restricted or spellings)
                    possible = (allowed | {reb}) & surfaces
                    if not possible:
                        continue
                    pos = set()
                    for sense in entry.findall('sense'):
                        pos = {p.text for p in sense.findall('pos')} or pos
                        if not pos & {'noun (common) (futsuumeishi)', 'proper noun'}:
                            continue
                        if any(p.text in ('obsolete term','archaic') for p in sense.findall('misc')):
                            continue
                        kr = {k.text for k in sense.findall('stagk')}
                        rr = {r.text for r in sense.findall('stagr')}
                        if rr and reb not in rr:
                            continue
                        for word in possible:
                            if (not kr or word in kr) and (word, rd) in wanted:
                                confirmed.add((word, rd))
                root.remove(entry)
            if total < min_entries:
                raise ValueError('JMdict evidence unusually small')
    return confirmed


def canonical_spelling(word):
    return unicodedata.normalize('NFKC', word).casefold()


def add_candidates(db, candidates, decisions=None, evidence=None):
    result = {'added': 0, 'already_covered': 0, 'invalid': 0}
    if not candidates:
        return result
    reserved_checks = [(table, column) for table, column in (
        ('merged_words', 'original_id'), ('merged_usage', 'old_key'),
        ('retired_words', 'id'), ('retired_words', 'usage'),
    ) if table_exists(db, 'main', table)]
    initials = {char for char, in db.execute('SELECT DISTINCT initial FROM words')}
    for word, reading in candidates:
        original = word, reading
        try:
            word, reading = normalize(word, reading)
            if decisions is not None and (word, reading) != original:
                raise ValueError('Noncanonical pair')
        except ValueError:
            result['invalid'] += 1
            if decisions is not None: decisions[original] = ('rejected', 'invalid_spelling_or_reading')
            continue
        last = tail(reading)
        if decisions is not None and SINGLE_KANJI.fullmatch(word):
            result['invalid'] += 1
            decisions[original] = ('rejected', 'standalone_kanji')
            continue
        if last != reading[0] and last not in initials and ALT.get(last) not in initials:
            result['invalid'] += 1
            if decisions is not None: decisions[original] = ('rejected', 'unplayable_next_letter')
            continue
        key = nico_id(word, reading)
        existing = db.execute('SELECT word,nico,aliases FROM words WHERE initial=? AND reading=?',
                              (reading[0], reading))
        if (any(canonical_spelling(word) in {canonical_spelling(value) for value in [label, nico, *json.loads(aliases)] if value is not None} for label, nico, aliases in existing)
                or db.execute('SELECT 1 FROM words WHERE id=?', (key,)).fetchone()
                or any(db.execute(f'SELECT 1 FROM {table} WHERE {column}=?', (key,)).fetchone()
                       for table, column in reserved_checks)):
            result['already_covered'] += 1
            if decisions is not None: decisions[original] = ('rejected', 'existing_or_reserved_word')
            continue
        if decisions is not None and original not in (evidence or set()):
            result['invalid'] += 1
            decisions[original] = ('rejected', 'no_independent_noun_evidence')
            continue
        db.execute('INSERT INTO words VALUES(?,?,?,?,?,?,?,?,?,?)',
                   (key, word, reading, reading[0], last, key, 0, word, None,
                    json.dumps([word], ensure_ascii=False)))
        initials.add(reading[0])
        result['added'] += 1
        if decisions is not None: decisions[original] = ('approved', 'passed_dictionary_checks_and_jmdict_evidence')
    return result


def add_approved(db, data):
    return add_candidates(db, approved_pairs(data))


def stage_approved(data):
    source = data / 'dictionary.sqlite3'
    pending = data / 'dictionary.sqlite3.pending'
    if not (data / DATABASE).is_file():
        return {'added': 0, 'reviewed': 0}
    lock = acquire(data / 'dictionary.sqlite3.update.lock')
    review_lock = None
    try:
        if (data / '.restore-in-progress').exists() or pending.exists() or pending.is_symlink():
            raise RuntimeError('Resolve interrupted restore or pending dictionary before editing')
        review_lock = acquire(data / COLLECTION_LOCK)
        pending_rows = list_reviews(data, 'pending')
        candidates = [(r['word'], r['reading']) for r in pending_rows if r['change'] == 'added' and r['present']]
        approvals = approved_pairs(data)
        evidence = confirm_pairs(candidates)
        with closing(readonly(source)) as old:
            if not pending_rows and not any(not old.execute('SELECT 1 FROM words WHERE id=?', (nico_id(*pair),)).fetchone() for pair in approvals):
                return {'added': 0, 'reviewed': 0}
        reserve = int(os.getenv('MIN_FREE_MIB', '256')) * 1024**2
        if shutil.disk_usage(data).free < source.stat().st_size * 2 + reserve:
            raise RuntimeError('Insufficient disk space to stage dictionary')
        with tempfile.TemporaryDirectory(prefix='.reviewed-', dir=data) as directory:
            draft = Path(directory) / 'dictionary.sqlite3'
            with closing(readonly(source)) as old, closing(sqlite3.connect(draft)) as db:
                old.backup(db)
                db.execute('PRAGMA trusted_schema=OFF')
                with db:
                    result = add_candidates(db, approvals)
                    decisions = {}
                    evaluated = add_candidates(db, sorted(candidates), decisions, evidence)
                    result['added'] += evaluated['added']
                    result['reviewed'] = len(pending_rows)
                    reconcile(db)
                if db.execute('PRAGMA quick_check').fetchone() != ('ok',):
                    raise ValueError('Invalid staged dictionary')
            with closing(sqlite3.connect(data / DATABASE, timeout=15)) as review, review:
                review.execute('BEGIN IMMEDIATE')
                upgrade_review_schema(review)
                for row in pending_rows:
                    if row['change'] == 'removed':
                        decision, reason = 'rejected', 'upstream_removal_recorded'
                    else:
                        decision, reason = decisions.get((row['word'], row['reading']), ('rejected', 'no_longer_upstream'))
                    review.execute('UPDATE review SET decision=?,reason=?,decided_at=CURRENT_TIMESTAMP WHERE id=?',
                                   (decision, reason, row['id']))
            if not result['added']:
                return result
            draft.chmod(0o600)
            with draft.open('rb') as stream:
                os.fsync(stream.fileno())
            os.link(draft, pending)
            fsync_directory(data)
        return result
    finally:
        if review_lock is not None: os.close(review_lock)
        os.close(lock)
