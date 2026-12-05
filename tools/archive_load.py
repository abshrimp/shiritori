"""Disposable synthetic history scaling test. Never writes to production state."""
import argparse, pathlib, sys, tempfile, sqlite3, time, json
sys.path.insert(0,str(pathlib.Path(__file__).resolve().parents[1]))
from app.archive_index import index_history,history_cursor,initialize_archive

def main(n):
    with tempfile.TemporaryDirectory() as tmp:
        path=pathlib.Path(tmp)/'history.db';db=sqlite3.connect(path,isolation_level=None)
        db.execute('CREATE TABLE history(round INTEGER PRIMARY KEY,word TEXT,reading TEXT,id TEXT,usage TEXT,nico TEXT,hint TEXT,at INTEGER,votes INTEGER,automatic INTEGER)');initialize_archive(db)
        t=time.perf_counter();db.execute('BEGIN')
        for i in range(1,n+1):
            word,reading=(('水色','みずいろ'),('しりとり','しりとり'),('青空','あおぞら'),('言葉','ことば'))[i%4]
            # Synthetic round suffix adds distinct text without altering common substring.
            word+=str(i%10000);db.execute('INSERT INTO history VALUES(?,?,?,?,?,?,?,?,?,?)',(i,word,reading,str(i),'x',None,None,i*30000,1,0));index_history(db,i,word,reading)
            if i%10000==0:db.execute('COMMIT');db.execute('BEGIN')
        db.execute('COMMIT');db.close();build=time.perf_counter()-t
        results={}
        for q in ('','色','水色','みずいろ','ミズイロ','青空','存在しない',f'#{n}'):
            start=time.perf_counter();r=history_cursor(path,q,0);ms=round((time.perf_counter()-start)*1000,2)
            results[q or '(all)']={'returned':len(r['items']),'ms':ms,'has_more':r['next'] is not None}
        print(json.dumps({'rows':n,'size_bytes':path.stat().st_size,'build_seconds':round(build,2),'queries':results},ensure_ascii=False))
if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('rows',type=int,nargs='?',default=100000);a=p.parse_args();assert 1<=a.rows<=10000000;main(a.rows)
