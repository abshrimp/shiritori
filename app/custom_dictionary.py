"""Persistent operator dictionary overlay, carried across immutable snapshots."""
import hashlib
import json
import os
import pathlib
import re
import shutil
import sqlite3
import tempfile
import time
import unicodedata
from contextlib import closing

from app.import_dictionary import norm, tail
from app.instance_lock import acquire
from app.release_activation import fsync_directory, table_exists

PREFIX = 'c:'
SCHEMA = (
    'CREATE TABLE IF NOT EXISTS custom_words(id TEXT PRIMARY KEY,word TEXT NOT NULL,reading TEXT NOT NULL,created_at INTEGER NOT NULL,UNIQUE(word,reading))',
    'CREATE TABLE IF NOT EXISTS custom_word_log(at INTEGER NOT NULL,action TEXT NOT NULL,word TEXT NOT NULL,reading TEXT NOT NULL)',
)


def normalize(word, reading):
    word = word.strip()
    reading = norm(reading)
    if not word or len(word)>512 or any(unicodedata.category(c) in ('Cc','Cf','Cs') for c in word):
        raise ValueError('Invalid spelling')
    if not re.fullmatch('[ぁ-ゖゝゞー]{1,512}',reading) or reading[0] in 'ーゝゞ' or not tail(reading) or tail(reading)=='ん':
        raise ValueError('Invalid reading or ends in ん')
    return word, reading


def identifier(word, reading):
    return PREFIX + hashlib.sha256(json.dumps([word,reading],ensure_ascii=False,separators=(',',':')).encode()).hexdigest()


def initialize(db):
    for sql in SCHEMA:
        db.execute(sql)


def base_match(db, word, reading):
    # Use the existing (initial,reading) index rather than scanning the lexicon.
    for ident,spelling,jmdict,nico,aliases in db.execute(
        "SELECT id,word,jmdict,nico,aliases FROM words WHERE initial=? AND reading=? AND id NOT LIKE 'c:%'",
        (reading[0],reading)):
        if spelling==word or (ident.startswith('n:') and nico==word) or (jmdict and word in json.loads(aliases)):
            return ident
    return None


def reconcile(db):
    """Retain registration even when an upstream exact match supersedes it."""
    if not table_exists(db,'main','custom_words'):
        return
    db.execute("DELETE FROM words WHERE id LIKE 'c:%' AND id NOT IN (SELECT id FROM custom_words)")
    for ident,word,reading in db.execute('SELECT id,word,reading FROM custom_words').fetchall():
        if base_match(db,word,reading):
            db.execute('DELETE FROM words WHERE id=?',(ident,))
        else:
            db.execute('INSERT OR IGNORE INTO words VALUES(?,?,?,?,?,?,?,?,?,?)',
                       (ident,word,reading,reading[0],tail(reading),ident,0,None,None,json.dumps([word],ensure_ascii=False)))


def inherit(db):
    """Copy the active registry from attached lex to a newly built dictionary."""
    if not table_exists(db,'lex','custom_words') and not table_exists(db,'main','custom_words'):
        return
    initialize(db)
    for table in ('custom_words','custom_word_log'):
        db.execute(f'DELETE FROM main.{table}')
        if table_exists(db,'lex',table):
            db.execute(f'INSERT INTO main.{table} SELECT * FROM lex.{table}')
    reconcile(db)


def list_words(dictionary):
    with closing(sqlite3.connect(pathlib.Path(dictionary).resolve().as_uri()+'?mode=ro',uri=True)) as db:
        if not table_exists(db,'main','custom_words'):
            return []
        return [dict(id=i,word=w,reading=r,created_at=t,active=bool(a)) for i,w,r,t,a in db.execute(
            'SELECT c.id,c.word,c.reading,c.created_at,EXISTS(SELECT 1 FROM words w WHERE w.id=c.id) FROM custom_words c ORDER BY c.reading,c.word')]


def stage(data, action, word, reading):
    if action not in ('add-word','remove-word'):
        raise ValueError('Unknown action')
    word, reading = normalize(word,reading)
    data = pathlib.Path(data).resolve()
    dictionary = data/'dictionary.sqlite3'
    pending = data/'dictionary.sqlite3.pending'
    lock = acquire(data/'dictionary.sqlite3.update.lock')
    try:
        if (data/'.restore-in-progress').exists() or pending.exists() or pending.is_symlink():
            raise RuntimeError('Resolve interrupted restore or pending dictionary before editing')
        reserve = int(os.getenv('MIN_FREE_MIB','256'))*1024**2
        if shutil.disk_usage(data).free < dictionary.stat().st_size*2+reserve:
            raise RuntimeError('Insufficient disk space to stage dictionary')
        ident=identifier(word,reading)
        with tempfile.TemporaryDirectory(prefix='.custom-',dir=data) as td:
            draft=pathlib.Path(td)/'dictionary.sqlite3'
            with closing(sqlite3.connect(dictionary.as_uri()+'?mode=ro',uri=True)) as old, closing(sqlite3.connect(draft)) as db:
                old.backup(db)
                db.execute('PRAGMA trusted_schema=OFF')
                with db:
                    initialize(db)
                    exists=db.execute('SELECT 1 FROM custom_words WHERE id=?',(ident,)).fetchone()
                    at=int(time.time()*1000)
                    if action=='add-word':
                        if exists or base_match(db,word,reading):
                            raise ValueError('Word and reading already registered')
                        db.execute('INSERT INTO custom_words VALUES(?,?,?,?)',(ident,word,reading,at))
                    else:
                        if not exists:
                            raise ValueError('Not a manually registered word; use block for upstream words')
                        db.execute('DELETE FROM custom_words WHERE id=?',(ident,))
                    reconcile(db)
                    db.execute('INSERT INTO custom_word_log VALUES(?,?,?,?)',(at,action,word,reading))
                    db.execute('DELETE FROM custom_word_log WHERE rowid IN (SELECT rowid FROM custom_word_log ORDER BY rowid DESC LIMIT -1 OFFSET 10000)')
                if db.execute('PRAGMA quick_check').fetchone()[0]!='ok':
                    raise ValueError('Invalid staged dictionary')
                if set(old.execute('SELECT DISTINCT initial FROM words'))-set(db.execute('SELECT DISTINCT initial FROM words')):
                    raise ValueError('Removing word would remove every candidate for a letter')
            draft.chmod(0o600)
            with draft.open('rb') as stream:
                os.fsync(stream.fileno())
            os.link(draft,pending)
            fsync_directory(data)
        return {'id':ident,'word':word,'reading':reading,'status':'staged; activates at a round boundary'}
    finally:
        os.close(lock)
