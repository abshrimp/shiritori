"""Offline two-database restore with a durable rollback journal.
Stop every service and timer before use. A pending journal prevents game startup.
"""
import argparse, json, os, pathlib, sqlite3, tempfile, sys, shutil, gzip
from contextlib import closing, contextmanager
sys.path.insert(0,str(pathlib.Path(__file__).resolve().parents[1]))
from app.instance_lock import acquire
from app.nicoime_review import COLLECTION_LOCK, DATABASE as REVIEW_DATABASE
from app.release_activation import file_generation, state_generation
from tools.backup import copy_db

NAMES=('state.sqlite3','dictionary.sqlite3')
FILES=(*NAMES,'state.sqlite3-wal','state.sqlite3-shm','dictionary.sqlite3-wal','dictionary.sqlite3-shm','dictionary.sqlite3.pending','dictionary.sqlite3.previous','dictionary.sqlite3.nico-date')
REVIEW_FILES=(REVIEW_DATABASE, *(REVIEW_DATABASE+suffix for suffix in ('-journal','-wal','-shm')))
MARKER='.restore-in-progress'

def sync_dir(path):
    fd=os.open(path,os.O_RDONLY|os.O_DIRECTORY)
    try:os.fsync(fd)
    finally:os.close(fd)

def sync_file(path):
    with path.open('rb') as f:os.fsync(f.fileno())

@contextmanager
def locks(data):
    fds=[]
    try:
        for name in ('state.sqlite3.lock','dictionary.sqlite3.update.lock','backup-operation.lock',COLLECTION_LOCK):fds.append(acquire(data/name))
        yield
    finally:
        for fd in reversed(fds):os.close(fd)

def rollback(data):
    marker=data/MARKER
    info=json.loads(marker.read_text());name=info['old'];original=set(info['original'])
    files=FILES+REVIEW_FILES if info.get('include_review') else FILES
    if pathlib.Path(name).name!=name or not name.startswith('pre-restore-') or not original.issubset(files):raise ValueError('Invalid restore journal')
    old=data/name
    if not old.is_dir():raise RuntimeError('Restore rollback directory is missing')
    # Old file exists iff it was moved. Restore a copy so recovery is repeatable
    # if the machine stops while rolling back. Never delete the sole original.
    for n in files:
        if (old/n).exists():
            target=data/('.recover-'+n);shutil.copyfile(old/n,target);target.chmod(0o600);sync_file(target);target.replace(data/n)
        elif n not in original:(data/n).unlink(missing_ok=True)
        elif not (data/n).exists():raise RuntimeError('Missing original: '+n)
    sync_dir(data);marker.unlink();sync_dir(data);return old

def recover(data):
    data=pathlib.Path(data).resolve()
    with locks(data):return rollback(data)

def restore(source,data):
    source=pathlib.Path(source).resolve();data=pathlib.Path(data).resolve()
    with locks(data):
        if (data/MARKER).exists():raise RuntimeError('Run --recover first')
        include_review=(source/REVIEW_DATABASE).is_file()
        names=NAMES+(REVIEW_DATABASE,) if include_review else NAMES
        files=FILES+REVIEW_FILES if include_review else FILES
        with tempfile.TemporaryDirectory(prefix='.restore-',dir=data) as tmp:
            tmp=pathlib.Path(tmp)
            for n in names:
                original_source=source/n
                if n=='state.sqlite3' and not original_source.exists() and (source/(n+'.gz')).is_file():
                    expanded=tmp/'expanded.sqlite3';reserve=int(os.getenv('MIN_FREE_MIB','256'))*1024**2;limit=shutil.disk_usage(data).free-reserve;written=0
                    with gzip.open(source/(n+'.gz'),'rb') as src,expanded.open('wb') as dst:
                        while chunk:=src.read(1024*1024):
                            written+=len(chunk)
                            if written>limit:raise RuntimeError('Insufficient space for compressed restore')
                            dst.write(chunk)
                    with closing(sqlite3.connect(expanded.resolve().as_uri()+'?mode=ro',uri=True)) as db:
                        if db.execute('PRAGMA quick_check').fetchone()[0]!='ok':raise RuntimeError('Compressed backup integrity check failed')
                    expanded.replace(tmp/n)
                else:copy_db(original_source,tmp/n)
                (tmp/n).chmod(0o600);sync_file(tmp/n)
            with closing(sqlite3.connect(tmp/NAMES[0])) as db:
                if not db.execute('SELECT round,attempt FROM state LIMIT 1').fetchone():raise ValueError('Missing game state')
                if db.execute('PRAGMA user_version').fetchone()[0]>1:raise ValueError('Unsupported database version')
                if state_generation(db)!=file_generation(tmp/NAMES[1]):raise ValueError('Backup dictionary and state generations do not match')
            with closing(sqlite3.connect(tmp/NAMES[1])) as db:
                if not db.execute('SELECT id,reading FROM words LIMIT 1').fetchone():raise ValueError('Empty dictionary')
            old=pathlib.Path(tempfile.mkdtemp(prefix='pre-restore-',dir=data));sync_dir(data)
            original=[n for n in files if (data/n).exists()]
            draft=data/'.restore-journal.tmp';draft.write_text(json.dumps({'old':old.name,'original':original,'include_review':include_review}));sync_file(draft);draft.replace(data/MARKER);sync_dir(data)
            try:
                for n in original:
                    (data/n).rename(old/n);sync_dir(old);sync_dir(data)
                for n in names:(tmp/n).rename(data/n)
                sync_dir(data);(data/MARKER).unlink();sync_dir(data)
            except BaseException:
                if (data/MARKER).exists():rollback(data)
                raise
            return old
if __name__=='__main__':
    os.umask(0o077);p=argparse.ArgumentParser();p.add_argument('backup',type=pathlib.Path,nargs='?');p.add_argument('--data',default='data');p.add_argument('--recover',action='store_true');a=p.parse_args()
    if a.recover and not a.backup:print('Recovered:',recover(a.data))
    elif a.backup and not a.recover:print('Previous files:',restore(a.backup,a.data))
    else:p.error('Specify one backup directory or --recover')
