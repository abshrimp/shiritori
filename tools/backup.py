"""Consistent SQLite online backup of state + immutable dictionary, without copying WAL files.
Run locally or via docker compose exec. Backups contain the private cookie/IP HMAC key.
"""
import argparse, os, pathlib, sqlite3, tempfile, datetime, shutil, sys
sys.path.insert(0,str(pathlib.Path(__file__).resolve().parents[1]))
from app.instance_lock import acquire
from app.nicoime_review import DATABASE as REVIEW_DATABASE
from app.release_activation import file_generation, state_generation
from contextlib import closing

def required_bytes(data):
    names=('state.sqlite3','dictionary.sqlite3')
    if (data/REVIEW_DATABASE).is_file():
        names+= (REVIEW_DATABASE,)
    return sum((data/name).stat().st_size for name in names)

def copy_db(source,destination):
    with closing(sqlite3.connect(source.resolve().as_uri()+'?mode=ro',uri=True,timeout=5)) as src, closing(sqlite3.connect(destination)) as dst:
        src.backup(dst,pages=256,sleep=.025)
        if dst.execute('PRAGMA quick_check').fetchone()[0]!='ok':raise RuntimeError('Backup integrity check failed')

def _backup(data,output):
    data,output=pathlib.Path(data),pathlib.Path(output);output.mkdir(mode=0o700,parents=True,exist_ok=True)
    tag=datetime.datetime.now(datetime.timezone.utc).strftime('%Y%m%dT%H%M%S.%fZ');tmp=pathlib.Path(tempfile.mkdtemp(prefix='.backup-',dir=output))
    try:
        lex=data/'dictionary.sqlite3'
        for _ in range(3):
            before=lex.stat()
            copy_db(data/'state.sqlite3',tmp/'state.sqlite3');copy_db(lex,tmp/'dictionary.sqlite3')
            after=lex.stat()
            if (before.st_dev,before.st_ino,before.st_mtime_ns)==(after.st_dev,after.st_ino,after.st_mtime_ns):break
        else:raise RuntimeError('Dictionary rotated during backup; retry later')
        with closing(sqlite3.connect((tmp/'state.sqlite3').as_uri()+'?mode=ro',uri=True)) as db:
            if state_generation(db)!=file_generation(tmp/'dictionary.sqlite3'):
                raise RuntimeError('Dictionary activation in progress; retry backup later')
        if (data/REVIEW_DATABASE).is_file():
            copy_db(data/REVIEW_DATABASE,tmp/REVIEW_DATABASE)
        for p in tmp.iterdir():
            p.chmod(0o600)
            with p.open('rb') as f:os.fsync(f.fileno())
        for directory in (tmp,):
            fd=os.open(directory,os.O_DIRECTORY)
            try:os.fsync(fd)
            finally:os.close(fd)
        tmp.rename(output/tag)
        fd=os.open(output,os.O_DIRECTORY)
        try:os.fsync(fd)
        finally:os.close(fd)
        return output/tag
    finally:
        if tmp.exists():shutil.rmtree(tmp)
def backup(data,output):
    data=pathlib.Path(data);fd=acquire(data/'backup-operation.lock')
    try:
        if (data/'.restore-in-progress').exists():raise RuntimeError('Interrupted restore')
        required=required_bytes(data)+int(os.getenv('MIN_FREE_MIB','256'))*1024**2
        if shutil.disk_usage(data).free<required:raise RuntimeError('Insufficient space for verified backup')
        return _backup(data,output)
    finally:os.close(fd)
if __name__=='__main__':
    os.umask(0o077)
    p=argparse.ArgumentParser();p.add_argument('--data',default='data');p.add_argument('--output',default='data/backups');a=p.parse_args();print(backup(a.data,a.output))
