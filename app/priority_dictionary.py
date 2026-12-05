"""Add JMdict priority metadata without modifying audited word IDs or readings."""
import argparse, collections, gzip, json, os, pathlib, shutil, sqlite3, tempfile, time
import urllib.request
from urllib.parse import urlsplit
from contextlib import closing
from xml.etree import ElementTree as ET
from app.instance_lock import acquire

URL='https://www.edrdg.org/pub/Nihongo/JMdict_b.gz'
TABLE='CREATE TABLE auto_priority(id TEXT PRIMARY KEY,weight INTEGER NOT NULL CHECK(weight IN (10,30,60,100))) WITHOUT ROWID'
MAX_COMPRESSED=40*1024*1024
MAX_EXPANDED=250*1024*1024

def priority(tags):
    tags=set(tags)
    nf=[int(t[2:]) for t in tags if len(t)==4 and t.startswith('nf') and t[2:].isascii() and t[2:].isdigit() and 1<=int(t[2:])<=48]
    if nf and min(nf)<=5:return 100
    if nf and min(nf)<=10:return 60
    if tags & {'news1','ichi1','spec1','spec2','gai1'}:return 30
    if nf or tags & {'news2','ichi2','gai2'}:return 10
    return 1

def has_priority(db,schema='main'):
    if schema not in ('main','lex'):raise ValueError('invalid schema')
    return db.execute(f"SELECT 1 FROM {schema}.sqlite_master WHERE type='table' AND name='auto_priority'").fetchone() is not None

class Redirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,req,fp,code,msg,headers,newurl):
        u=urlsplit(newurl)
        if u.scheme!='https' or u.hostname not in ('www.edrdg.org','edrdg.org') or u.port not in (None,443) or u.username or u.password:raise ValueError('unexpected JMdict redirect')
        return super().redirect_request(req,fp,code,msg,headers,newurl)

def download(dest):
    req=urllib.request.Request(URL,headers={'User-Agent':'ShiritoriDictionaryUpdater/1.0'})
    with urllib.request.build_opener(Redirect()).open(req,timeout=20) as res, open(dest,'wb') as f:
        deadline=time.monotonic()+120;size=0
        while True:
            if time.monotonic()>deadline:raise TimeoutError('JMdict download timeout')
            block=res.read(65536)
            if not block:break
            size+=len(block)
            if size>MAX_COMPRESSED:raise ValueError('JMdict archive too large')
            f.write(block)

class BoundedReader:
    def __init__(self,stream):self.stream=stream;self.size=0
    def read(self,n):
        data=self.stream.read(n);self.size+=len(data)
        if self.size>MAX_EXPANDED:raise ValueError('JMdict expanded data too large')
        return data

def add_priority(db,source,*,min_matches=None):
    """Run in a transaction on a private dictionary copy; match sequence, reading and spelling."""
    from app.import_dictionary import norm
    words=collections.defaultdict(list)
    for id,usage,word,reading,aliases in db.execute("SELECT id,usage,word,reading,aliases FROM words WHERE jmdict=1"):
        # Merged homographs can share a usage key; the source sequence stays in the ID.
        parts=id.split(':',2)[:2]
        if len(parts)==2 and parts[0]=='j' and parts[1].isascii() and parts[1].isdigit():
            words[parts[1]].append((id,word,reading,set(json.loads(aliases))|{word}))
    entries=sum(map(len,words.values()))
    weights={};matched=set()
    with gzip.open(source,'rb') as stream:
        events=iter(ET.iterparse(BoundedReader(stream),events=('start','end')))
        _,root=next(events)
        if root.tag!='JMdict':raise ValueError('invalid JMdict root')
        for event,entry in events:
            if event!='end' or entry.tag!='entry':continue
            seq=entry.findtext('ent_seq')
            if seq in words:
                spellings={k.findtext('keb'):{e.text for e in k.findall('ke_pri') if e.text} for k in entry.findall('k_ele')}
                for reading in entry.findall('r_ele'):
                    reb=reading.findtext('reb') or ''
                    restrictions={e.text for e in reading.findall('re_restr')}
                    allowed=set() if reading.find('re_nokanji') is not None else (restrictions or set(spellings))
                    re_tags={e.text for e in reading.findall('re_pri') if e.text}
                    for id,word,r,aliases in words[seq]:
                        if norm(reb)!=r:continue
                        forms=allowed & aliases
                        if not forms and reb not in aliases and r not in aliases:continue
                        matched.add(id)
                        tags=set(re_tags)
                        for form in forms:tags.update(t for t in spellings.get(form,()) if t)
                        weights[id]=max(weights.get(id,1),priority(tags))
            root.remove(entry)
    weighted=[(id,w) for id,w in weights.items() if w>1]
    threshold=min(1000,max(1,entries//10)) if min_matches is None else min_matches
    if len(matched)<threshold or len(weighted)<threshold:
        raise ValueError(f'JMdict priority coverage too low: {len(matched)} matched, {len(weighted)} weighted of {entries}')
    db.execute('DROP TABLE IF EXISTS auto_priority')
    db.execute(TABLE)
    db.executemany('INSERT INTO auto_priority VALUES(?,?)',weighted)
    return {'matched':len(matched),'weighted':len(weighted),'entries':entries}

def stage(dictionary,source=None):
    """Use the existing round-boundary dictionary replacement protocol."""
    dictionary=pathlib.Path(dictionary).resolve()
    pending=dictionary.with_name(dictionary.name+'.pending')
    tmp=dictionary.with_name(dictionary.name+'.priority-building')
    lock=acquire(dictionary.with_name(dictionary.name+'.update.lock'))
    try:
        if (dictionary.parent/'.restore-in-progress').exists():raise RuntimeError('Interrupted restore')
        if pending.exists():raise RuntimeError('Dictionary already staged')
        if shutil.disk_usage(dictionary.parent).free<dictionary.stat().st_size*2+MAX_COMPRESSED+int(os.getenv('MIN_FREE_MIB','256'))*1024**2:raise RuntimeError('Insufficient disk space for priority refresh')
        tmp.unlink(missing_ok=True)
        with tempfile.TemporaryDirectory(prefix='.jmdict-',dir=dictionary.parent) as td:
            if source is None:
                source=pathlib.Path(td)/'JMdict_b.gz';download(source)
            with closing(sqlite3.connect(dictionary.as_uri()+'?mode=ro',uri=True)) as old,closing(sqlite3.connect(tmp)) as db:
                old.backup(db)
                with db:report=add_priority(db,source)
                if db.execute('PRAGMA quick_check').fetchone()[0]!='ok':raise ValueError('invalid staged dictionary')
            tmp.replace(pending)
        return report
    finally:
        tmp.unlink(missing_ok=True);os.close(lock)

if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('dictionary',type=pathlib.Path);p.add_argument('--jmdict',type=pathlib.Path);a=p.parse_args()
    print(json.dumps(stage(a.dictionary,a.jmdict),ensure_ascii=False))
