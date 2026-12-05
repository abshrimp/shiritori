"""Reload the pinned GitHub Release, migrating state and dictionary atomically offline."""
import json, os, pathlib, shutil, sqlite3, tempfile
from contextlib import closing, ExitStack

from app.instance_lock import acquire
from tools.setup_dictionary import install, ROOT

MAPS = (
    ('merged_words', 'original_id', 'canonical_id',
     'original_id TEXT PRIMARY KEY,canonical_id TEXT NOT NULL,original_row TEXT NOT NULL'),
    ('merged_usage', 'old_key', 'canonical_key',
     'old_key TEXT PRIMARY KEY,canonical_key TEXT NOT NULL'),
)
COLUMNS = 'id,word,reading,initial,last,usage,jmdict,nico,hint,aliases'


def exists(db, schema, table):
    return db.execute(f"SELECT 1 FROM {schema}.sqlite_master WHERE type='table' AND name=?", (table,)).fetchone() is not None


def migrate(db):
    """Caller holds an exclusive multi-database transaction (main=state, lex=live, rel=release)."""
    for table, old, new, schema in MAPS:
        db.execute(f'CREATE TABLE IF NOT EXISTS lex.{table}({schema})')
        if not exists(db, 'rel', table):
            raise ValueError(f'Release lacks required ID mappings: {table}')
        # Reject an older or incompatible release that would lose previously merged IDs.
        if db.execute(f'SELECT 1 FROM lex.{table} a LEFT JOIN rel.{table} b ON a.{old}=b.{old} WHERE b.{old} IS NULL OR a.{new}<>b.{new} LIMIT 1').fetchone():
            raise ValueError(f'Release does not preserve existing mappings: {table}')
        if db.execute(f'SELECT 1 FROM rel.{table} a JOIN rel.{table} b ON a.{new}=b.{old} LIMIT 1').fetchone():
            raise ValueError(f'Noncanonical mapping: {table}')
    for table, key, target, column in (
        ('merged_words','original_id','canonical_id','id'),
        ('merged_usage','old_key','canonical_key','usage'),
    ):
        if db.execute(f'SELECT 1 FROM rel.{table} m WHERE NOT EXISTS(SELECT 1 FROM rel.words w WHERE w.{column}=m.{target}) LIMIT 1').fetchone():
            raise ValueError(f'Missing canonical target: {table}')
    before = db.execute('SELECT coalesce(sum(n),0) FROM main.usage').fetchone()[0]
    # Keep historical rows and their original IDs intact; only migrate active references.
    db.execute('''INSERT INTO main.usage(key,n)
        SELECT m.canonical_key,sum(u.n) FROM main.usage u JOIN rel.merged_usage m ON u.key=m.old_key
        GROUP BY m.canonical_key ON CONFLICT(key) DO UPDATE SET n=n+excluded.n''')
    db.execute('DELETE FROM main.usage WHERE key IN (SELECT old_key FROM rel.merged_usage)')
    db.execute('''UPDATE main.votes SET word=(SELECT canonical_id FROM rel.merged_words WHERE original_id=votes.word)
        WHERE word IN (SELECT original_id FROM rel.merged_words)''')
    if db.execute('SELECT 1 FROM main.votes v WHERE NOT EXISTS(SELECT 1 FROM rel.words w WHERE w.id=v.word) LIMIT 1').fetchone():
        raise ValueError('Release would discard an active vote; finish the round before retrying')
    db.execute('''INSERT OR IGNORE INTO main.blocked_words
        SELECT m.canonical_id FROM main.blocked_words b JOIN rel.merged_words m ON b.id=m.original_id''')
    db.execute('''INSERT OR IGNORE INTO main.blocked_spellings
        SELECT n.word FROM main.blocked_spellings b JOIN lex.words o ON o.word=b.word
        LEFT JOIN rel.merged_words m ON m.original_id=o.id
        JOIN rel.words n ON n.id=coalesce(m.canonical_id,o.id)''')
    db.execute('DELETE FROM lex.words')
    db.execute(f'INSERT INTO lex.words({COLUMNS}) SELECT {COLUMNS} FROM rel.words')
    for table, _, _, _ in MAPS:
        db.execute(f'DELETE FROM lex.{table}')
        db.execute(f'INSERT INTO lex.{table} SELECT * FROM rel.{table}')
    # Priorities from the old release refer to old IDs. The worker rebuilds them.
    db.execute('DROP TABLE IF EXISTS lex.auto_priority')
    if db.execute('SELECT coalesce(sum(n),0) FROM main.usage').fetchone()[0] != before:
        raise ValueError('Usage total changed')
    for schema in ('main','lex'):
        if db.execute(f'PRAGMA {schema}.integrity_check').fetchone()[0] != 'ok':
            raise ValueError(f'{schema} integrity check failed')


def reload_release(data, archive=None, manifest=None):
    data = pathlib.Path(data).resolve()
    state, dictionary = data/'state.sqlite3', data/'dictionary.sqlite3'
    manifest = manifest if manifest is not None else json.loads((ROOT/'deploy/dictionary-release.json').read_text())
    with ExitStack() as stack:
        for file in (state, dictionary):
            if not file.is_file() or file.is_symlink():
                raise FileNotFoundError(file)
        for lock in ('state.sqlite3.lock','dictionary.sqlite3.update.lock'):
            stack.callback(os.close, acquire(data/lock))
        if (data/'.restore-in-progress').exists() or (data/'dictionary.sqlite3.pending').exists():
            raise RuntimeError('Resolve interrupted restore or pending dictionary before reloading')
        reserve = int(os.getenv('MIN_FREE_MIB','256')) * 1024**2
        required = (state.stat().st_size + dictionary.stat().st_size)*3 + manifest['sqlite_size']*2 + manifest['compressed_size'] + reserve
        if shutil.disk_usage(data).free < required:
            raise RuntimeError('Insufficient disk space for reload and backup')
        tmp = pathlib.Path(stack.enter_context(tempfile.TemporaryDirectory(prefix='.reload-', dir=data)))
        release = install(tmp/'release.sqlite3', manifest, archive)
        backup = pathlib.Path(tempfile.mkdtemp(prefix='before-release-reload-', dir=data))
        for file in (state,dictionary):
            with closing(sqlite3.connect(file.as_uri()+'?mode=ro',uri=True)) as src, closing(sqlite3.connect(backup/file.name)) as dest:
                src.backup(dest)
            (backup/file.name).chmod(0o600)
        print('Backup:', backup, flush=True)
        with closing(sqlite3.connect(state.as_uri()+'?mode=rw',uri=True,timeout=5)) as db:
            db.execute('PRAGMA trusted_schema=OFF')
            db.execute('ATTACH DATABASE ? AS lex',(dictionary.as_uri()+'?mode=rw',))
            db.execute('ATTACH DATABASE ? AS rel',(release.as_uri()+'?mode=ro&immutable=1',))
            # SQLite's super-journal makes the two writable databases atomic; WAL cannot do that.
            for schema in ('main','lex'):
                if db.execute(f'PRAGMA {schema}.journal_mode=DELETE').fetchone()[0].lower()!='delete':
                    raise RuntimeError('Stop all database writers before reloading')
                db.execute(f'PRAGMA {schema}.synchronous=FULL')
            db.execute('BEGIN EXCLUSIVE')
            try:
                migrate(db)
                if db.execute('SELECT count(*) FROM lex.words').fetchone()[0]!=manifest['entries']:
                    raise ValueError('Entry count mismatch')
                db.commit()
            except BaseException:
                db.rollback()
                raise
        # Do not expose an incompatible pre-migration dictionary as a one-file rollback.
        previous = data/'dictionary.sqlite3.previous'
        if previous.exists():
            previous.replace(backup/'dictionary.sqlite3.previous')
        # Re-run the daily Nico refresh against the new base, even if it ran today.
        (data/'dictionary.sqlite3.nico-date').unlink(missing_ok=True)
        return {'tag':manifest['tag'],'entries':manifest['entries'],'backup':str(backup)}
