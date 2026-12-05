"""Stage a verified pinned GitHub Release without stopping the game."""
import json, os, pathlib, shutil, sqlite3, tempfile, uuid
from contextlib import closing

from app.instance_lock import acquire
from app.custom_dictionary import inherit
from app.import_dictionary import ALT
from app.nicoime_review import add_approved
from app.release_activation import table_exists, generation, fsync_directory
from tools.setup_dictionary import install, ensure_baseline, ROOT

MAPS = (
    ('merged_words', 'original_id', 'canonical_id', 'id'),
    ('merged_usage', 'old_key', 'canonical_key', 'usage'),
)


def prepare(db):
    """Validate mappings and prepare spelling migrations off the game thread."""
    audited = table_exists(db, 'main', 'audited_release')
    if table_exists(db, 'lex', 'audited_release') and not audited:
        raise ValueError('Cannot replace an audited dictionary with a legacy release')
    retired = table_exists(db, 'main', 'retired_words')
    if retired and db.execute('SELECT 1 FROM main.retired_words r JOIN main.words w USING(id) LIMIT 1').fetchone():
        raise ValueError('Retired word ID reused')
    for table, old, new, column in MAPS:
        if not table_exists(db, 'main', table):
            raise ValueError(f'Release lacks required ID mappings: {table}')
        if table_exists(db, 'lex', table) and db.execute(f'SELECT 1 FROM lex.{table} a LEFT JOIN main.{table} b ON a.{old}=b.{old} WHERE b.{old} IS NULL OR a.{new}<>b.{new} LIMIT 1').fetchone():
            raise ValueError(f'Release does not preserve existing mappings: {table}')
        if db.execute(f'SELECT 1 FROM main.{table} a JOIN main.{table} b ON a.{new}=b.{old} LIMIT 1').fetchone():
            raise ValueError(f'Noncanonical mapping: {table}')
        target = f'NOT EXISTS(SELECT 1 FROM main.words w WHERE w.{column}=m.{new})'
        if retired:
            target += f' AND NOT EXISTS(SELECT 1 FROM main.retired_words r WHERE r.{column}=m.{new})'
        if db.execute(f'SELECT 1 FROM main.{table} m WHERE ({target}) OR EXISTS(SELECT 1 FROM main.words w WHERE w.{column}=m.{old}) LIMIT 1').fetchone():
            raise ValueError(f'Missing target or retained merged key: {table}')
    initials = {char for char, in db.execute('SELECT DISTINCT initial FROM main.words')}
    required = {char for char, in db.execute('SELECT DISTINCT initial FROM lex.words')}
    if audited:
        # Legacy-only initials no playable word led to need no placeholder candidate.
        old_tails = {char for char, in db.execute('SELECT DISTINCT last FROM lex.words')}
        new_tails = {char for char, in db.execute('SELECT DISTINCT last FROM main.words')}
        required = (required & old_tails) | new_tails | {'し'}
        required = {char for char in required if ALT.get(char) not in initials}
    if required - initials:
        raise ValueError('Release removes all candidates for a letter')
    parent = generation(db, 'lex')[0]
    token = uuid.uuid4().hex
    db.execute('CREATE TABLE release_activation(singleton INTEGER PRIMARY KEY CHECK(singleton=1),generation TEXT NOT NULL,parent TEXT NOT NULL)')
    db.execute('INSERT INTO release_activation VALUES(1,?,?)',(token,parent))
    db.execute('CREATE TABLE release_spellings(old_word TEXT NOT NULL,new_word TEXT NOT NULL,PRIMARY KEY(old_word,new_word)) WITHOUT ROWID')
    db.execute("""INSERT OR IGNORE INTO release_spellings
        SELECT o.word,n.word FROM lex.words o
        LEFT JOIN main.merged_words m ON m.original_id=o.id
        JOIN main.words n ON n.id=coalesce(m.canonical_id,o.id)
        WHERE o.word<>n.word""")
    return token


def reload_release(data, archive=None, manifest=None):
    data = pathlib.Path(data).resolve()
    dictionary = data/'dictionary.sqlite3'
    pending = data/'dictionary.sqlite3.pending'
    manifest = manifest if manifest is not None else json.loads((ROOT/'deploy/dictionary-release.json').read_text())
    if not dictionary.is_file() or dictionary.is_symlink():
        raise FileNotFoundError(dictionary)
    lock = acquire(data/'dictionary.sqlite3.update.lock')
    try:
        if (data/'.restore-in-progress').exists() or pending.exists() or pending.is_symlink():
            raise RuntimeError('Resolve interrupted restore or pending dictionary before reloading')
        reserve = int(os.getenv('MIN_FREE_MIB','256')) * 1024**2
        if shutil.disk_usage(data).free < manifest['sqlite_size']*3 + manifest['compressed_size'] + reserve:
            raise RuntimeError('Insufficient disk space for release reload')
        with tempfile.TemporaryDirectory(prefix='.reload-', dir=data) as td:
            release = install(pathlib.Path(td)/'release.sqlite3', manifest, archive)
            ensure_baseline(data, manifest)
            with closing(sqlite3.connect(release)) as db:
                db.execute('PRAGMA trusted_schema=OFF')
                db.execute('ATTACH DATABASE ? AS lex',(dictionary.as_uri()+'?mode=ro',))
                with db:
                    inherit(db)
                    audited = table_exists(db, 'main', 'audited_release')
                    if audited:
                        add_approved(db, data)
                    else:
                        db.execute('DROP TABLE IF EXISTS main.auto_priority')
                    token = prepare(db)
                if db.execute('PRAGMA main.integrity_check').fetchone()[0] != 'ok':
                    raise ValueError('Invalid staged dictionary')
            with release.open('rb') as stream:
                os.fsync(stream.fileno())
            os.link(release,pending)
            fsync_directory(data)
        return {'tag':manifest['tag'],'entries':manifest['entries'],'generation':token,'status':'staged; activates at a round boundary'}
    finally:
        os.close(lock)
