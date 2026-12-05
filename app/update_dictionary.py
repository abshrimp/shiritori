"""Download and collect Nico IME changes for review."""
import argparse, collections, datetime, json, logging, pathlib, shutil, sqlite3, tempfile, time, urllib.request, zipfile, io, re
from app.import_dictionary import norm, tail
from app.custom_dictionary import reconcile, table_exists
from app.priority_dictionary import has_priority,stage as stage_priority
from contextlib import closing
from app.instance_lock import acquire
import os
from urllib.parse import urlsplit
from app.health import write_status
from app.nicoime_review import BASELINE, COLLECTION_LOCK, collect, last_collection, stage_approved
URL='https://tkido.com/nicoime/nicoime.zip'
JST=datetime.timezone(datetime.timedelta(hours=9))
MAX_ZIP=80*1024*1024; MAX_TEXT=100*1024*1024

# Release-specific, audited exceptions keep independent lexical items such as 百.
# Enable only after a dictionary containing the audited policy has been installed.
SINGLE_KANJI=re.compile(r'[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\U00020000-\U000323af]')

def single_kanji_allowlist(db):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='single_kanji_allowlist'").fetchone():
        return None
    return set(tuple(r) for r in db.execute('SELECT word,reading FROM single_kanji_allowlist'))

def eligible_standalone(pair, allowlist):
    return allowlist is None or not SINGLE_KANJI.fullmatch(pair[0]) or pair in allowlist


def pairs(data):
    for enc in ('utf-16','utf-8-sig','cp932'):
        try: text=data.decode(enc); break
        except UnicodeError: continue
    else: raise ValueError('unknown dictionary encoding')
    if '!Microsoft IME Dictionary Tool' not in text[:200]:raise ValueError('invalid MS-IME dictionary header')
    out=set()
    for line in text.splitlines():
        if not line or line.startswith('!'):continue
        p=line.split('\t')
        if len(p)<3:continue
        r,w=norm(p[0]),p[1];last=tail(r)
        if r and w and len(r)<=512 and len(w)<=512 and not any(ord(c)<32 or ord(c)==127 for c in w) and last and last!='ん' and all('ぁ'<=c<='ゖ' or c in 'ゝゞー' for c in r):out.add((w,r))
    return out

class SameHostRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,req,fp,code,msg,headers,newurl):
        u=urlsplit(newurl)
        if u.scheme!='https' or u.hostname!='tkido.com' or u.port not in (None,443) or u.username or u.password:raise ValueError('unexpected redirect')
        return super().redirect_request(req,fp,code,msg,headers,newurl)

def download():
    req=urllib.request.Request(URL,headers={'User-Agent':'ShiritoriDictionaryUpdater/1.0'})
    with urllib.request.build_opener(SameHostRedirect()).open(req,timeout=20) as res:
        deadline=time.monotonic()+120;data=bytearray()
        while True:
            if time.monotonic()>deadline:raise TimeoutError('dictionary download timeout')
            block=res.read(65536)
            if not block:break
            data.extend(block)
            if len(data)>MAX_ZIP:raise ValueError('archive too large')
    if len(data)>MAX_ZIP:raise ValueError('archive too large')
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        names=[i for i in z.infolist() if pathlib.PurePosixPath(i.filename).name.lower()=='nicoime_msime.txt']
        if len(names)!=1 or names[0].file_size>MAX_TEXT:raise ValueError('invalid dictionary archive')
        with z.open(names[0]) as member:
            raw=member.read(MAX_TEXT+1)
            if len(raw)>MAX_TEXT:raise ValueError('expanded dictionary too large')
        return pairs(raw)

def refresh(source,dest,incoming,min_count=100000):
    """Legacy snapshot conversion for unaudited dictionaries."""
    if len(incoming)<min_count:raise ValueError('dictionary unusually small; keeping existing database')
    source,dest=pathlib.Path(source).resolve(),pathlib.Path(dest).resolve()
    lock=acquire(source.with_name(source.name+'.update.lock'))
    tmp=dest.with_name(dest.name+'.building')
    try:
        if (source.parent/'.restore-in-progress').exists():raise RuntimeError('Interrupted restore')
        if dest.exists():raise RuntimeError('Dictionary already staged')
        tmp.unlink(missing_ok=True)
        with closing(sqlite3.connect(source.as_uri()+'?mode=ro',uri=True)) as old, closing(sqlite3.connect(tmp)) as db:
            if table_exists(old,'main','audited_release'):
                raise ValueError('Audited dictionaries require Nico IME review')
            old.backup(db);db.row_factory=sqlite3.Row
            jrows=db.execute("SELECT * FROM words WHERE jmdict=1 OR id LIKE 'o:%'").fetchall()
            nrows=db.execute("SELECT * FROM words WHERE id LIKE 'n:%'").fetchall()
            prev={(r['nico'],r['reading']):r for r in nrows}
            matches=collections.defaultdict(list)
            for r in jrows:
                if not r['jmdict']:continue
                for a in set(json.loads(r['aliases'])):matches[a,r['reading']].append(r['id'])
            # Match exact (original spelling, reading) only when a single JMdict ID owns it.
            exact={(r['word'],r['reading']):r['id'] for r in jrows if r['jmdict']}
            allowlist=single_kanji_allowlist(db)
            custom={(r[0],r[1]):r[2] for r in db.execute("SELECT word,reading,id FROM words WHERE id LIKE 'c:%'")}
            matched=collections.defaultdict(set);standalone=set()
            for pair in incoming:
                ids=matches.get(pair,[])
                if exact.get(pair) in ids:ids=[exact[pair]]
                if len(ids)==1:matched[ids[0]].add(pair[0])
                elif pair in custom:continue
                elif eligible_standalone(pair,allowlist):standalone.add(pair)
            for r in jrows:
                if not r['jmdict']:continue
                titles=matched.get(r['id'],set());aliases=json.loads(r['aliases'])
                article=r['nico'] if r['nico'] in titles else next((a for a in aliases if a in titles),None)
                if article!=r['nico']:db.execute('UPDATE words SET nico=? WHERE id=?',(article,r['id']))
            removed=set(prev)-standalone
            if len(prev)>=100000 and len(removed)>max(10000,len(prev)//10):raise ValueError('unexpected mass deletion; existing dictionary retained')
            db.executemany('DELETE FROM words WHERE id=?',((prev[p]['id'],) for p in removed))
            # Existing audited JMdict names and IDs never change. Only new standalone labels may be disambiguated.
            used={(r['word'],r['reading']) for r in jrows};used.update((r['word'],r['reading']) for p,r in prev.items() if p in standalone)
            adds=[]
            for w,r in sorted(standalone-set(prev)):
                label=w
                if (label,r) in used:
                    label=w+'（ニコニコ大百科）';n=2
                    while (label,r) in used:label=f'{w}（ニコニコ大百科 {n}）';n+=1
                used.add((label,r));key='n:'+json.dumps([w,r],ensure_ascii=False,separators=(',',':'))
                adds.append((key,label,r,r[0],tail(r),key,0,w,None,json.dumps([w],ensure_ascii=False)))
            db.executemany('INSERT INTO words VALUES(?,?,?,?,?,?,?,?,?,?)',adds)
            reconcile(db)
            # Link exact Nico articles without creating a duplicate manual candidate.
            if table_exists(db,'main','custom_words'):
                for w,r,i in db.execute("SELECT word,reading,id FROM words WHERE id LIKE 'c:%'").fetchall():
                    db.execute('UPDATE words SET nico=? WHERE id=?',(w if (w,r) in incoming else None,i))
            db.commit()
            if {r[0] for r in old.execute('SELECT DISTINCT initial FROM words')}-{r[0] for r in db.execute('SELECT DISTINCT initial FROM words')}:raise ValueError('update removes all candidates for a letter')
            if db.execute('PRAGMA quick_check').fetchone()[0]!='ok':raise ValueError('invalid resulting database')
        tmp.replace(dest)
        return {'added':len(adds),'removed':len(removed),'nico_links':len(matched),'unchanged':len(standalone & set(prev))}
    finally:
        tmp.unlink(missing_ok=True);os.close(lock)

def collect_snapshot(data, *, baseline=None, local=None, scheduled=False):
    lock = acquire(data / COLLECTION_LOCK)
    try:
        if (data / '.restore-in-progress').exists():
            raise RuntimeError('Interrupted restore')
        with closing(sqlite3.connect((data/'dictionary.sqlite3').resolve().as_uri()+'?mode=ro',uri=True)) as db:
            if not table_exists(db,'main','audited_release'):
                raise RuntimeError('Install the audited dictionary before collecting IME changes')
        day = datetime.datetime.now(JST).date().isoformat()
        last = last_collection(data)
        if scheduled and last == day:
            return None
        baseline = baseline or data / BASELINE
        if last is None and not baseline.is_file():
            raise FileNotFoundError(f'Provide the pre-audit IME baseline at {baseline}')
        if shutil.disk_usage(data).free < int(os.getenv('MIN_FREE_MIB','256')) * 1024**2:
            raise RuntimeError('Insufficient disk space for Nico IME review')
        return collect(data, pairs(local.read_bytes()) if local else download(), day, baseline=baseline)
    finally:
        os.close(lock)


def scheduler(dictionary):
    dictionary=pathlib.Path(dictionary);pending=dictionary.with_name(dictionary.name+'.pending')
    priority_retry=0
    while True:
        t=datetime.datetime.now(JST)
        try:
            with closing(sqlite3.connect(dictionary.resolve().as_uri()+'?mode=ro',uri=True)) as db:
                audited=table_exists(db,'main','audited_release')
        except sqlite3.Error:
            logging.exception('Cannot inspect active dictionary; will retry')
            time.sleep(60)
            continue
        if not audited:
            time.sleep(60)
            continue
        if not pending.exists() and time.monotonic()>=priority_retry:
            priority_retry=time.monotonic()+3600
            try:
                with closing(sqlite3.connect(dictionary.resolve().as_uri()+'?mode=ro',uri=True)) as db:
                    needed=not has_priority(db)
                if needed:logging.info('JMdict priorities staged: %s',stage_priority(dictionary))
            except Exception:
                logging.exception('JMdict priority refresh failed; keeping existing dictionary')
        try:
            if t.hour>=5:
                result=collect_snapshot(dictionary.parent,scheduled=True)
                if result is not None:
                    logging.info('Nico IME changes collected: %s',result)
                    write_status(dictionary.parent,'dictionary',{'ok':True})
                if not pending.exists():
                    staged = stage_approved(dictionary.parent)
                    if staged['reviewed'] or staged['added']:
                        logging.info('Nico IME changes evaluated: %s', staged)
        except Exception:
            logging.exception('Nico IME collection failed; will retry')
            try:write_status(dictionary.parent,'dictionary',{'ok':False})
            except OSError:pass
        time.sleep(60 if t.hour<5 else 300)

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('dictionary');p.add_argument('--local-msime',type=pathlib.Path);p.add_argument('--baseline',type=pathlib.Path);p.add_argument('--schedule',action='store_true');a=p.parse_args();src=pathlib.Path(a.dictionary).resolve()
    if a.schedule:
        logging.basicConfig(level=logging.INFO);os.nice(10);scheduler(src)
    else:print(collect_snapshot(src.parent,baseline=a.baseline,local=a.local_msime))
