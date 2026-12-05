"""Generation markers for crash-recoverable, forward-only release activation."""
import os
from contextlib import closing
import sqlite3


def table_exists(db, schema, table):
    if schema not in ('main', 'lex', 'rel', 'candidate'):
        raise ValueError('Invalid schema')
    return db.execute(f"SELECT 1 FROM {schema}.sqlite_master WHERE type='table' AND name=?", (table,)).fetchone() is not None


def generation(db, schema='main'):
    if not table_exists(db, schema, 'release_activation'):
        return '', ''
    row = db.execute(f'SELECT generation,parent FROM {schema}.release_activation WHERE singleton=1').fetchone()
    if row is None:
        raise ValueError('Missing dictionary generation')
    return tuple(row)


def state_generation(db):
    if not table_exists(db, 'main', 'dictionary_activation'):
        return ''
    row = db.execute('SELECT generation FROM dictionary_activation WHERE singleton=1').fetchone()
    return row[0] if row else ''


def file_generation(path):
    with closing(sqlite3.connect(path.resolve().as_uri()+'?mode=ro', uri=True)) as db:
        return generation(db)[0]


def fsync_directory(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def synchronize(db):
    """Recover or activate lex's generation using one durable state transaction.

    The dictionary rename is made durable first. After a process crash, Game
    calls this before serving requests. State changes and their generation
    marker commit together in the state database (including in WAL mode).
    """
    current, parent = generation(db, 'lex')
    previous = state_generation(db)
    if current == previous:
        return False
    if not current or parent != previous:
        raise RuntimeError('Dictionary/state generation mismatch; restore a matching backup pair')
    db.execute('BEGIN IMMEDIATE')
    try:
        before = db.execute('SELECT coalesce(sum(n),0) FROM main.usage').fetchone()[0]
        db.execute("""INSERT INTO main.usage(key,n)
            SELECT m.canonical_key,sum(u.n) FROM main.usage u JOIN lex.merged_usage m ON u.key=m.old_key
            GROUP BY m.canonical_key ON CONFLICT(key) DO UPDATE SET n=n+excluded.n""")
        db.execute('DELETE FROM main.usage WHERE key IN (SELECT old_key FROM lex.merged_usage)')
        db.execute("""UPDATE main.votes SET word=(SELECT canonical_id FROM lex.merged_words WHERE original_id=votes.word)
            WHERE word IN (SELECT original_id FROM lex.merged_words)""")
        if db.execute('SELECT 1 FROM main.votes v WHERE NOT EXISTS(SELECT 1 FROM lex.words w WHERE w.id=v.word) LIMIT 1').fetchone():
            raise ValueError('Release would discard an active vote')
        db.execute("""INSERT OR IGNORE INTO main.blocked_words
            SELECT m.canonical_id FROM main.blocked_words b JOIN lex.merged_words m ON b.id=m.original_id""")
        db.execute('DELETE FROM main.blocked_words WHERE id IN (SELECT original_id FROM lex.merged_words)')
        db.execute("""INSERT OR IGNORE INTO main.blocked_spellings
            SELECT m.new_word FROM main.blocked_spellings b JOIN lex.release_spellings m ON b.word=m.old_word""")
        if db.execute('SELECT coalesce(sum(n),0) FROM main.usage').fetchone()[0] != before:
            raise ValueError('Usage total changed')
        db.execute('CREATE TABLE IF NOT EXISTS dictionary_activation(singleton INTEGER PRIMARY KEY CHECK(singleton=1),generation TEXT NOT NULL)')
        db.execute('INSERT INTO dictionary_activation VALUES(1,?) ON CONFLICT(singleton) DO UPDATE SET generation=excluded.generation', (current,))
        db.commit()
    except BaseException:
        if db.in_transaction:
            db.rollback()
        raise
    return True
