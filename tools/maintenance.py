"""Separate low-priority maintenance processes. No Turnstile secret or GA config needed."""
import datetime, logging, os, pathlib, re, shutil, sys, time, hashlib, gzip, tempfile
from contextlib import closing
sys.path.insert(0,str(pathlib.Path(__file__).resolve().parents[1]))
from app.instance_lock import acquire
from tools.backup import backup
from app.update_dictionary import scheduler, JST
from app.health import write_status

def keep_backups(directory, keep, max_days=0):
    pattern=r'\d{8}T\d{6}\.\d{6}Z'
    managed=sorted((p for p in directory.iterdir() if re.fullmatch(pattern,p.name) and p.is_dir() and not p.is_symlink() and ((p/'state.sqlite3').is_file() or (p/'state.sqlite3.gz').is_file()) and (p/'dictionary.sqlite3').is_file()),reverse=True)
    now=datetime.datetime.now(datetime.timezone.utc)
    for i,p in enumerate(managed):
        created=datetime.datetime.strptime(p.name,'%Y%m%dT%H%M%S.%fZ').replace(tzinfo=datetime.timezone.utc)
        if i>=keep or (i>0 and max_days>0 and (now-created).total_seconds()>max_days*86400):shutil.rmtree(p)

def compress_state(snapshot):
    raw=snapshot/'state.sqlite3';dest=snapshot/'state.sqlite3.gz';tmp=snapshot/'.state.sqlite3.gz.tmp'
    try:
        with raw.open('rb') as src, tmp.open('wb') as out:
            with gzip.GzipFile(fileobj=out,mode='wb',compresslevel=3,mtime=0) as gz:shutil.copyfileobj(src,gz,1024*1024)
            out.flush();os.fsync(out.fileno())
        with raw.open('rb') as f:expected=hashlib.file_digest(f,'sha256').digest()
        with gzip.open(tmp,'rb') as f:actual=hashlib.file_digest(f,'sha256').digest()
        if actual!=expected:raise RuntimeError('Compressed backup verification failed')
        tmp.chmod(0o600);tmp.replace(dest)
        fd=os.open(snapshot,os.O_DIRECTORY)
        try:os.fsync(fd);raw.unlink();os.fsync(fd)
        finally:os.close(fd)
    finally:tmp.unlink(missing_ok=True)


def backup_once(data, output, keep, reserve):
    required=sum((data/x).stat().st_size for x in ('state.sqlite3','dictionary.sqlite3'))+reserve
    if shutil.disk_usage(data).free<required:raise RuntimeError('Insufficient free disk space for backup; previous backups preserved')
    result=backup(data,output)
    # Dictionary is immutable in each snapshot. Deduplicate byte-identical copies
    # within this filesystem after both have passed the snapshot integrity check.
    current=result/'dictionary.sqlite3'
    previous=sorted((p for p in output.iterdir() if p!=result and re.fullmatch(r'\d{8}T\d{6}\.\d{6}Z',p.name) and not p.is_symlink() and (p/'dictionary.sqlite3').is_file()),reverse=True)
    if previous:
        other=previous[0]/'dictionary.sqlite3'
        if current.stat().st_size==other.stat().st_size:
            def sha(path):
                with path.open('rb') as f:return hashlib.file_digest(f,'sha256').digest()
            if sha(current)==sha(other):
                link=result/'.dictionary-link'
                try:os.link(other,link);link.replace(current)
                except OSError:link.unlink(missing_ok=True)
    if os.getenv("BACKUP_COMPRESS","1")=="1":compress_state(result)
    keep_backups(output,keep,int(os.getenv("BACKUP_KEEP_DAYS","0")));return result

def backup_loop(data):
    output=data/'backups'/'automatic';output.mkdir(mode=0o700,parents=True,exist_ok=True)
    lock=acquire(output/'.maintenance.lock');stamp=output/'.date';keep=int(os.getenv('BACKUP_KEEP','7'));reserve=int(os.getenv('MIN_FREE_MIB','256'))*1024**2
    if not 1<=keep<=90:raise RuntimeError('BACKUP_KEEP must be 1..90')
    try:
        while True:
            try:
                t=datetime.datetime.now(JST);day=t.date().isoformat();wal=data/'state.sqlite3-wal'
                free=shutil.disk_usage(data).free;logging.info('storage free_bytes=%d wal_bytes=%d',free,wal.stat().st_size if wal.exists() else 0)
                if os.getenv('AUTO_BACKUP','1')=='1' and t.hour>=4 and (not stamp.exists() or stamp.read_text().strip()!=day):
                    result=backup_once(data,output,keep,reserve);tmp=stamp.with_suffix('.tmp');tmp.write_text(day);tmp.replace(stamp);logging.info('verified daily backup: %s',result.name);write_status(data,'backup',{'ok':True})
            except Exception:
                logging.exception('maintenance failed; retrying')
                try:write_status(data,'backup',{'ok':False})
                except OSError:pass
            time.sleep(300)
    finally:os.close(lock)

if __name__=='__main__':
    logging.basicConfig(level=logging.INFO);os.umask(0o077);os.nice(10);data=pathlib.Path('data').resolve()
    if sys.argv[1]=='dictionary':
        if os.getenv('NICO_AUTO_UPDATE','1')=='1':scheduler(data/'dictionary.sqlite3')
        else:
            while True:time.sleep(3600)
    elif sys.argv[1]=='backup':backup_loop(data)
    else:raise SystemExit('unknown mode')
