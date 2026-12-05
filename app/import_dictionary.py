"""Import the audited dictionary from the existing prototype HTML, without executing JS."""
import argparse, json, sqlite3, pathlib, unicodedata
SMALL=str.maketrans('ゃゅょっぁぃぅぇぉゎゕゖ','やゆよつあいうえおわかけ')
ALT={'ゐ':'い','ゑ':'え','づ':'ず','ぢ':'じ','を':'お'}

def tail(s):
    reading = s.rstrip('ー')
    last = reading[-1:]
    if last in ('ゝ', 'ゞ'):
        previous = reading.rstrip('ゝゞ')[-1:]
        if not previous or not 'ぁ' <= previous <= 'ゖ':
            return ''
        kana = unicodedata.normalize('NFD', previous)[0]
        last = unicodedata.normalize('NFC', kana + '\u3099') if last == 'ゞ' else kana
        if len(last) != 1:
            return ''
    return last.translate(SMALL)
def norm(s):
    return ''.join(chr(ord(c)-96) if 'ァ'<=c<='ヶ' else c for c in unicodedata.normalize('NFKC',s)).strip()
def build(source,dest):
    data=pathlib.Path(source).read_text(); decoder=json.JSONDecoder()
    words=decoder.raw_decode(data.split('let words=',1)[1])[0]; meta=decoder.raw_decode(data.split('const dictionaryMeta=',1)[1])[0]
    if sum(len(w)>2 for w in words)!=len(meta) or not all(len(w)>2 for w in words[:len(meta)]): raise ValueError('dictionary length mismatch')
    dest=pathlib.Path(dest); dest.parent.mkdir(parents=True,exist_ok=True); tmp=dest.with_suffix('.tmp'); tmp.unlink(missing_ok=True)
    with sqlite3.connect(tmp) as db:
        db.executescript('CREATE TABLE words(id TEXT PRIMARY KEY,word TEXT NOT NULL,reading TEXT NOT NULL,initial TEXT NOT NULL,last TEXT NOT NULL,usage TEXT NOT NULL,jmdict INTEGER NOT NULL,nico TEXT,hint TEXT,aliases TEXT NOT NULL);')
        def rows():
            for i,w in enumerate(words):
                word,reading,*keys=w; reading=norm(reading); last=tail(reading)
                if not reading or not last or last=='ん': continue
                key=keys[0] if keys else 'n:'+json.dumps([word,reading],ensure_ascii=False,separators=(',',':'))
                aliases,nico,hint=(((meta[i] if i<len(meta) else None) or [])+[None]*3)[:3]
                jm=bool(keys and key.startswith('j:')); usage=':'.join(key.split(':')[:2]) if jm else key
                yield (key,word,reading,reading[0],last,usage,int(jm),nico if keys else word,hint,json.dumps(aliases or [word],ensure_ascii=False))
        db.executemany('INSERT INTO words VALUES(?,?,?,?,?,?,?,?,?,?)',rows()); db.executescript('CREATE INDEX prefix ON words(initial,reading); CREATE INDEX usages ON words(usage);'); print(db.execute('SELECT count(*) FROM words').fetchone()[0], 'playable entries')
    tmp.replace(dest)
if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('source');p.add_argument('dest');a=p.parse_args();build(a.source,a.dest)
