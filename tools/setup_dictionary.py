"""Install the audited, pinned dictionary release without overwriting an existing DB."""
import argparse, gzip, hashlib, json, os, pathlib, sqlite3, tempfile, urllib.request
from contextlib import closing
ROOT = pathlib.Path(__file__).resolve().parents[1]

def verify_database(path, manifest):
    with closing(sqlite3.connect(path.resolve().as_uri()+'?mode=ro&immutable=1', uri=True)) as db:
        db.execute('PRAGMA trusted_schema=OFF')
        if db.execute('PRAGMA integrity_check').fetchone()[0] != 'ok':
            raise ValueError('SQLite integrity check failed')
        if db.execute('SELECT count(*) FROM words').fetchone()[0] != manifest['entries']:
            raise ValueError('Unexpected entry count')
        db.execute('SELECT id,word,reading,initial,last,usage,jmdict,nico,hint,aliases FROM words LIMIT 1').fetchone()

def copy_verified(source, dest, size, digest):
    h=hashlib.sha256(); total=0
    while block:=source.read(1024*1024):
        total+=len(block)
        if total>size: raise ValueError('File exceeds pinned size')
        h.update(block);dest.write(block)
    if total!=size or h.hexdigest()!=digest:raise ValueError('Pinned size or SHA-256 mismatch')
    dest.flush();os.fsync(dest.fileno())

def install(target, manifest, local=None):
    target=pathlib.Path(target);target.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
    if target.exists() or target.is_symlink():raise FileExistsError(f'{target} exists; refusing to overwrite')
    with tempfile.TemporaryDirectory(prefix='.dictionary-',dir=target.parent) as tmp:
        tmp=pathlib.Path(tmp);archive=tmp/'release.gz';db=tmp/'dictionary.sqlite3'
        request=urllib.request.Request(manifest['url'],headers={'User-Agent':'ShiritoriSetup/1.0','Accept-Encoding':'identity'})
        with (open(local,'rb') if local else urllib.request.urlopen(request,timeout=30)) as src, archive.open('wb') as out:
            copy_verified(src,out,manifest['compressed_size'],manifest['compressed_sha256'])
        with gzip.open(archive,'rb') as src, db.open('wb') as out:
            copy_verified(src,out,manifest['sqlite_size'],manifest['sqlite_sha256'])
        verify_database(db,manifest);db.chmod(0o600)
        os.link(db,target) # atomically publish, never replace existing DB
    return target

if __name__=='__main__':
    os.umask(0o077)
    p=argparse.ArgumentParser();p.add_argument('--archive',type=pathlib.Path);p.add_argument('--data',type=pathlib.Path,default=ROOT/'data')
    p.add_argument('--manifest',type=pathlib.Path,default=ROOT/'deploy/dictionary-release.json');a=p.parse_args()
    manifest=json.loads(a.manifest.read_text())
    print(install(a.data/'dictionary.sqlite3',manifest,a.archive))
