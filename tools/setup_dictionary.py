"""Install the audited, pinned dictionary release without overwriting an existing DB."""
import argparse, gzip, hashlib, json, os, pathlib, shutil, sqlite3, sys, tempfile, urllib.request
from contextlib import closing
ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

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

def ensure_baseline(data, manifest, local=None):
    """Install the pinned pre-audit snapshot, never reset collected history."""
    from app.nicoime_review import BASELINE, COLLECTION_LOCK, last_collection, read_baseline
    from app.instance_lock import acquire
    from app.release_activation import fsync_directory

    meta = manifest.get('baseline')
    if meta is None:
        return
    data = pathlib.Path(data)
    data.mkdir(mode=0o700, parents=True, exist_ok=True)
    lock = acquire(data / COLLECTION_LOCK)
    try:
        if last_collection(data) is not None:
            return
        target = data / BASELINE
        if target.is_symlink():
            raise ValueError('Unexpected baseline symlink')
        with tempfile.TemporaryDirectory(prefix='.baseline-', dir=data) as directory:
            draft = pathlib.Path(directory) / BASELINE
            if target.exists():
                source = target.open('rb')
            elif local is not None:
                source = pathlib.Path(local).open('rb')
            else:
                request = urllib.request.Request(meta['url'], headers={'User-Agent':'ShiritoriSetup/1.0','Accept-Encoding':'identity'})
                source = urllib.request.urlopen(request, timeout=30)
            with source as src, draft.open('xb') as dst:
                copy_verified(src, dst, meta['size'], meta['sha256'])
            pairs = read_baseline(draft)
            if len(pairs) != meta['entries'] or any(len(row) != 2 for row in pairs):
                raise ValueError('Invalid pinned Nico IME baseline')
            if not target.exists():
                draft.chmod(0o600)
                os.link(draft, target)
                fsync_directory(data)
    finally:
        os.close(lock)


def install_kit(data, kit, *, stage_existing=False):
    from app.nicoime_review import BASELINE, last_collection, read_baseline
    from app.release_activation import fsync_directory

    manifest = json.loads((kit / 'dictionary-release.json').read_text())
    pinned = json.loads((ROOT/'deploy/dictionary-release.json').read_text())
    if manifest['tag'] == pinned['tag']:
        if any(manifest.get(key) != value for key, value in pinned.items() if key != 'baseline'):
            raise ValueError('Kit differs from pinned release')
        manifest = pinned
    asset = manifest['asset']
    if pathlib.Path(asset).name != asset or not asset.endswith('.sqlite3.gz'):
        raise ValueError('Invalid dictionary kit asset name')
    archive = kit / asset
    with archive.open('rb') as stream:
        if archive.stat().st_size != manifest['compressed_size'] or hashlib.file_digest(stream, 'sha256').hexdigest() != manifest['compressed_sha256']:
            raise ValueError('Invalid dictionary kit archive')
    data.mkdir(mode=0o700, parents=True, exist_ok=True)
    baseline = data / BASELINE
    if manifest.get('baseline'):
        ensure_baseline(data, manifest, kit / BASELINE)
    elif last_collection(data) is None:
        upstream = baseline if baseline.exists() else kit / BASELINE
        if len(read_baseline(upstream)) < 100000:
            raise ValueError('Invalid Nico IME baseline')
        if upstream != baseline:
            with tempfile.TemporaryDirectory(dir=data) as directory:
                draft = pathlib.Path(directory) / BASELINE
                with upstream.open('rb') as src, draft.open('xb') as dst:
                    shutil.copyfileobj(src, dst)
                    dst.flush()
                    os.fsync(dst.fileno())
                draft.chmod(0o600)
                os.link(draft, baseline)
                fsync_directory(data)
    target = data / 'dictionary.sqlite3'
    if stage_existing:
        from tools.reload_dictionary import reload_release
        return reload_release(data, archive, manifest)
    return str(install(target, manifest, archive))


if __name__=='__main__':
    os.umask(0o077)
    p=argparse.ArgumentParser();p.add_argument('--archive',type=pathlib.Path);p.add_argument('--data',type=pathlib.Path,default=ROOT/'data')
    p.add_argument('--manifest',type=pathlib.Path)
    p.add_argument('--kit',type=pathlib.Path);p.add_argument('--stage-existing',action='store_true');a=p.parse_args()
    if a.kit:
        if a.manifest or a.archive:p.error('--kit supplies both the manifest and archive')
        print(json.dumps(install_kit(a.data,a.kit,stage_existing=a.stage_existing),ensure_ascii=False))
    else:
        manifest=json.loads((a.manifest or ROOT/'deploy/dictionary-release.json').read_text())
        if a.stage_existing:
            from tools.reload_dictionary import reload_release
            print(json.dumps(reload_release(a.data, a.archive, manifest), ensure_ascii=False))
        else:
            ensure_baseline(a.data, manifest)
            print(install(a.data/'dictionary.sqlite3',manifest,a.archive))
