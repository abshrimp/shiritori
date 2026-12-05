"""Prune only managed, completed snapshots; never a restore journal or rollback target."""
import argparse, os, pathlib, re, shutil, sys
sys.path.insert(0,str(pathlib.Path(__file__).resolve().parents[1]))
from app.instance_lock import acquire

TAG=re.compile(r'\d{8}T\d{6}\.\d{6}Z')

def setting(name,default):
    if name in os.environ:return os.environ[name]
    try:
        for line in reversed(pathlib.Path('.env').read_text().splitlines()):
            if line.startswith(name+'='):return line.split('=',1)[1].strip().strip('"\'')
    except OSError:pass
    return str(default)


def prune(data,update_keep=3,restore_keep=3):
    fd=acquire(data/'backup-operation.lock')
    try:return _prune(data,update_keep,restore_keep)
    finally:os.close(fd)


def _prune(data,update_keep,restore_keep):
    if min(update_keep,restore_keep)<1:raise ValueError('Keep at least one snapshot')
    if (data/'.restore-in-progress').exists():raise RuntimeError('Interrupted restore; no pruning performed')
    protected=set()
    try:
        lines=(data/'last-deployment').read_text().splitlines()
        if len(lines)==2:protected.add(pathlib.Path(lines[1]).resolve())
    except OSError:pass
    removed=[]
    for name in ('before-update','before-reset'):
        root=data/'backups'/name
        if not root.is_dir():continue
        paths=sorted((p for p in root.iterdir() if TAG.fullmatch(p.name) and p.is_dir() and not p.is_symlink() and (p/'state.sqlite3').is_file() and (p/'dictionary.sqlite3').is_file()),reverse=True)
        for p in paths[update_keep:]:
            if p.resolve() not in protected:shutil.rmtree(p);removed.append(str(p))
    paths=sorted((p for p in data.glob('pre-restore-*') if re.fullmatch(r'pre-restore-[a-z0-9_]{8}',p.name) and p.is_dir() and not p.is_symlink() and (p/'state.sqlite3').is_file() and (p/'dictionary.sqlite3').is_file()),key=lambda p:p.stat().st_mtime,reverse=True)
    for p in paths[restore_keep:]:shutil.rmtree(p);removed.append(str(p))
    return removed

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--data',type=pathlib.Path,default=pathlib.Path('data'));p.add_argument('--get',choices=['UPDATE_GRACEFUL','UPDATE_MAX_WAIT_SECONDS']);a=p.parse_args()
    if a.get:
        value=int(setting(a.get,1 if a.get=='UPDATE_GRACEFUL' else 60))
        if a.get=='UPDATE_GRACEFUL' and value not in (0,1) or a.get=='UPDATE_MAX_WAIT_SECONDS' and not 5<=value<=300:raise ValueError('Invalid '+a.get)
        print(value)
    else:
        for path in prune(a.data,int(setting('UPDATE_BACKUP_KEEP',3)),int(setting('RESTORE_BACKUP_KEEP',3))):print('Removed:',path)
