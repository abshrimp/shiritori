"""Build the audited dictionary against a verified game-format baseline."""
import argparse
import csv
import gzip
import hashlib
import json
import sqlite3
from collections import Counter, defaultdict
from pathlib import Path
from contextlib import closing
import re
import shutil
import tempfile
import unicodedata

from app.import_dictionary import tail
from app.nicoime_review import BASELINE, write_baseline
from app.priority_dictionary import TABLE as PRIORITY_TABLE
from app.update_dictionary import pairs
from tools.reload_dictionary import prepare
from tools.setup_dictionary import ROOT, install

READING = re.compile(r'[ぁ-ゖ][ぁ-ゖゝゞー]{0,511}')
COLS = 'id,word,reading,initial,last,usage,jmdict,nico,hint,aliases'

def js(value):
    return json.dumps(value,ensure_ascii=False,separators=(',',':'))

def seq_of(key):
    return int(key.split(':',2)[1]) if key.startswith('j:') else None

def nico_pair(key):
    if not key.startswith('n:'):
        return None
    name, reading = json.loads(key[2:])
    return name,reading

def native_readonly(path):
    return sqlite3.connect(Path(path).resolve().as_uri()+'?mode=ro', uri=True)

def words(db, schema='main'):
    return list(db.execute(f'SELECT {COLS} FROM {schema}.words'))

def permissible(surface, rd):
    return (bool(READING.fullmatch(rd)) and tail(rd) not in ('', 'ん') and 0<len(surface)<=512
            and not any(unicodedata.category(c) in ('Cc','Cs','Cf') for c in surface))

def audited_groups(path, audit):
    groups = {}
    with closing(native_readonly(path)) as db, audit.open(encoding='utf-8-sig', newline='') as f:
        for rd in csv.DictReader(f):
            if rd['判定'] != '表示統合':
                continue
            dst = rd['推奨する表示'], rd['読み']
            for s in rd['現行の表記'].split(' / '):
                if s != dst[0]:
                    groups[s,dst[1]] = dst
        groups.update({(s,r):(t,r) for s,r,t in db.execute('SELECT * FROM word_display_aliases')})
        groups.update({(s,r):(s,t) for s,r,t in db.execute('SELECT * FROM word_display_reading_corrections')})
        seqs = defaultdict(set)
        for surface, rd, seq in db.execute('SELECT surface,reading,entry_id FROM jmdict_entries'):
            target = groups.get((surface,rd),(surface,rd))
            seqs[target].add(seq)

        # The published title labels deliberately split these mixed source records.
        seqs['さなぎ','さなぎ'].add(1571990)
        seqs['ウマ','うま'] = {2749610}
        for surface, rd in (('蛹','さなぎ'),('かげろう','かげろう')):
            seqs[surface,rd].clear()

        labels = {(s,r):(p,n) for s,r,_,_,p,n in db.execute('SELECT * FROM word_display_labels')}
        results = {}
        for s,r,display,qualifier,priority in db.execute('SELECT surface,reading,display_surface,qualifier,priority FROM display_words'):
            if (s,r) in groups and not qualifier:
                continue
            if permissible(display,r):
                results[s,r] = (display,qualifier,seqs[s,r],priority)
        return results, groups, labels

def build(base, resolved, audit, nico_headers, out, tag):
    desired, groups, labels = audited_groups(resolved,audit)
    reverse_groups = defaultdict(list)
    for alias,dest in groups.items():
        reverse_groups[dest].append(alias)
    # Only use a Nico link for a title present in the article headers.
    nico_titles = set()
    for path in sorted(nico_headers.glob('header_*.csv')):
        with path.open(encoding='utf-8-sig',newline='') as f:
            for r in csv.DictReader(f,escapechar='\\',strict=True):
                if r['pg_category']=='a':
                    nico_titles.add(r['pg_view_title'])
    if not nico_titles:
        raise ValueError('No Nico article headers found')

    with closing(native_readonly(base)) as old, closing(sqlite3.connect(out)) as db:
        old.backup(db)
        db.execute('ATTACH DATABASE ? AS lex',(base.resolve().as_uri()+'?mode=ro',))
        protected_ids = {a[0] for a in db.execute('SELECT canonical_id FROM merged_words')}
        protected_usages = {a[0] for a in db.execute('SELECT canonical_key FROM merged_usage')}
        blocked_ids = {a[0] for a in db.execute('SELECT original_id FROM merged_words')}
        blocked_usages = {a[0] for a in db.execute('SELECT old_key FROM merged_usage')}
        oldrows = words(db,'lex')
        idx = defaultdict(list)
        oldids = set()
        for row in oldrows:
            key,s,r,*_ = row
            oldids.add(key)
            idx[s,r].append(row)
            if (pair:=nico_pair(key)) and pair!=(s,r):
                idx[pair].append(row)

        targets = defaultdict(set)
        for key, (_,_,seqs,_) in desired.items():
            for seq in seqs:
                targets[seq,key[1]].add(key)
        legacy_j = defaultdict(list)
        for row in oldrows:
            if (seq:=seq_of(row[0])) is not None:
                legacy_j[seq,row[2]].append(row)

        by_target = defaultdict(list)
        for pair, candidates in idx.items():
            target = groups.get(pair,pair)
            if target not in desired:
                continue
            for row in candidates:
                if seq_of(row[0]) in desired[target][2] or not row[6]:
                    by_target[target].append(row)

        feed_ids = set()
        mapped = {}
        stats = Counter()
        db.execute('DELETE FROM words')
        db.execute('DROP TABLE IF EXISTS auto_priority')
        db.execute(PRIORITY_TABLE)
        weights = []
        for pair, (display, label, seqs, priority) in sorted(desired.items(), key=lambda a: (not bool(by_target[a[0]]),a[0])):
            s,r = pair
            exact = {row[0]:row for row in by_target[pair] if row[0] not in feed_ids}
            for seq in seqs:
                # Only reuse a different spelling by sequence if the sequence has one target.
                if len(targets[seq,r])==1:
                    for row in legacy_j[seq,r]:
                        if row[0] not in feed_ids:
                            exact.setdefault(row[0],row)
            matching_j = [row for row in exact.values() if row[6]]
            candidates = matching_j if matching_j else ([] if seqs else list(exact.values()))
            existing = max(candidates,key=lambda row:(row[0] in protected_ids,row[1]==s,row[2]==r,row[0]),default=None)
            if existing:
                ident,usage = existing[0],existing[5]
                stats['reused_ids'] += 1
            else:
                seq = min(seqs) if seqs else None
                ident = f'j:{seq}:{r}' if seq else 'n:'+js([s,r])
                if ident in oldids or ident in blocked_ids or ident in feed_ids or ident in blocked_usages:
                    suffix = hashlib.sha256(js(pair).encode()).hexdigest()[:16]
                    ident = f'j:{seq}:{r}:{suffix}' if seq else 'o:'+suffix
                usage = f'j:{seq}' if seq else ident
                if usage in blocked_usages:
                    usage = ident
                stats['new_ids'] += 1
            feed_ids.add(ident)
            aliases = {s}
            aliases.update(a for a,ar in reverse_groups.get(pair,()) if r==ar)
            if existing and existing[6] and not label:
                aliases.update(json.loads(existing[9]))
            if label:
                # A lower-priority qualified title can coexist with a general JMdict spelling.
                nico = s if labels.get(pair,('',''))[1] and s in nico_titles else None
            elif (s,r) in (('カゲロウ','かげろう'),('さなぎ','さなぎ')):
                nico = s if s in nico_titles else None
            else:
                prior = existing[7] if existing else None
                nico = prior if prior in aliases and prior in nico_titles else (s if s in nico_titles else None)
            alias_list = [s,*sorted(aliases-{s})]
            db.execute('INSERT INTO words VALUES(?,?,?,?,?,?,?,?,?,?)',
                       (ident,display,r,r[0],tail(r),usage,int(bool(seqs)),nico,None,js(alias_list)))
            if priority:
                weights.append((ident,priority))
            for row in exact.values():
                if row[0] not in protected_ids:
                    mapped.setdefault(row[0],(ident,usage))

        db.executemany('INSERT INTO auto_priority VALUES(?,?)',weights)
        used = {r[0] for r in db.execute('SELECT DISTINCT usage FROM words')}
        db.execute('CREATE TABLE IF NOT EXISTS retired_words(id TEXT PRIMARY KEY,usage TEXT NOT NULL) WITHOUT ROWID')
        db.execute('CREATE INDEX IF NOT EXISTS retired_usage ON retired_words(usage)')
        # Reserve old merge targets for the historical maps without offering them in the game.
        for row in sorted(oldrows,key=lambda row:(row[0] not in protected_ids,row[0])):
            key, _, _, _, _, usage, *_ = row
            if key not in feed_ids and (key in protected_ids or (usage in protected_usages and usage not in used)):
                db.execute('INSERT OR IGNORE INTO retired_words VALUES(?,?)',(key,usage))
                used.add(usage)
        retired = {key for key, in db.execute('SELECT id FROM retired_words')}
        stats['retired_merge_targets'] = len(retired)

        old_by_usage = defaultdict(set)
        for row in oldrows:
            ident, usage = row[0],row[5]
            old_by_usage[usage].add(ident)
            if ident in mapped and ident not in feed_ids and ident not in retired:
                dst,_=mapped[ident]
                db.execute('INSERT INTO merged_words VALUES(?,?,?)',(ident,dst,js(dict(zip(COLS.split(','),row)))))
                stats['new_id_mappings']+=1
        for usage, ids in old_by_usage.items():
            if usage in used or not ids <= mapped.keys():
                continue
            destinations = {mapped[key][1] for key in ids}
            if len(destinations)==1 and usage not in blocked_usages:
                db.execute('INSERT INTO merged_usage VALUES(?,?)',(usage,next(iter(destinations))))
                stats['new_usage_mappings']+=1

        db.execute('CREATE TABLE IF NOT EXISTS audited_release(tag TEXT PRIMARY KEY)')
        db.execute('DELETE FROM audited_release')
        db.execute('INSERT INTO audited_release VALUES(?)',(tag,))
        stats['words'],stats['jmdict_entries'] = db.execute('SELECT count(*),sum(jmdict) FROM words').fetchone()
        stats['weighted'] = len(weights)
        prepare(db)  # Check real release compatibility, then omit transient activation metadata.
        db.execute('DROP TABLE release_activation')
        db.execute('DROP TABLE release_spellings')
        db.commit()
        db.execute('DETACH DATABASE lex')
        if db.execute('PRAGMA integrity_check').fetchone()!=('ok',):
            raise ValueError('Invalid generated dictionary')
        if db.execute('SELECT 1 FROM words GROUP BY word,reading HAVING count(*)>1 LIMIT 1').fetchone():
            raise ValueError('Duplicate display in generated dictionary')
        db.execute('VACUUM')
        return dict(stats)

def file_hash(path):
    with path.open('rb') as f:
        return hashlib.file_digest(f,'sha256').hexdigest()

def run():
    p=argparse.ArgumentParser(description=__doc__)
    for name in ('base','resolved','audit','nico_headers','msime','output'):
        p.add_argument(name,type=Path)
    p.add_argument('--tag',required=True)
    p.add_argument('--base-manifest',type=Path,default=ROOT/'deploy/dictionary-release-legacy.json')
    a=p.parse_args()
    if not re.fullmatch(r'dictionary-[A-Za-z0-9-]+',a.tag):
        p.error('Invalid dictionary release tag')
    manifest=json.loads(a.base_manifest.read_text())
    if manifest['tag']==a.tag:
        p.error('Use a new dictionary release tag')
    incoming=pairs(a.msime.read_bytes())
    if len(incoming)<100000:
        raise ValueError('IME baseline is unusually small')
    a.output.parent.mkdir(parents=True,exist_ok=True)
    if a.output.exists():
        p.error('Output directory already exists')
    asset=a.tag+'.sqlite3.gz'
    with tempfile.TemporaryDirectory(dir=a.output.parent) as t:
        work=Path(t)
        base=install(work/'base.sqlite3',manifest,a.base)
        database=work/'release.sqlite3'
        counters=build(base,a.resolved,a.audit,a.nico_headers,database,a.tag)
        output=work/'output'
        output.mkdir()
        archive=output/asset
        with database.open('rb') as r, archive.open('xb') as out, gzip.GzipFile(filename='',mode='wb',fileobj=out,mtime=0) as gz:
            shutil.copyfileobj(r,gz)
        sha=file_hash(archive)
        (output/(asset+'.sha256')).write_text(f'{sha}  {asset}\n')
        manifest={'tag':a.tag,'asset':asset,'url':f'https://github.com/abshrimp/shiritori/releases/download/{a.tag}/{asset}',
                  'compressed_size':archive.stat().st_size,'compressed_sha256':sha,'sqlite_size':database.stat().st_size,
                  'sqlite_sha256':file_hash(database),'entries':counters['words'],'jmdict_entries':counters['jmdict_entries']}
        write_baseline(output/BASELINE,incoming)
        baseline = output/BASELINE
        manifest['baseline'] = {'asset':BASELINE,'url':f'https://github.com/abshrimp/shiritori/releases/download/{a.tag}/{BASELINE}',
                                'size':baseline.stat().st_size,'sha256':file_hash(baseline),'entries':len(incoming)}
        (output/'dictionary-release.json').write_text(json.dumps(manifest,indent=2)+'\n')
        counters['ime_baseline']=len(incoming)
        (output/'build-summary.json').write_text(json.dumps(counters,indent=2)+'\n')
        output.rename(a.output)
    print(json.dumps(counters,indent=2))

if __name__=='__main__':
    run()
