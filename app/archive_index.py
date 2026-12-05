"""Bounded indexed history pagination. Exact substring filtering after n-gram matching."""
import sqlite3,time,re
from contextlib import closing
from app.import_dictionary import norm

def tokens(text):
    return {'g'+text[i:i+n].encode('utf-8').hex() for n in (1,2,3) for i in range(len(text)-n+1)}

def index_history(db,round_,word,reading):
    db.execute('INSERT INTO history_fts(rowid,grams) VALUES(?,?)',(round_,' '.join(sorted(tokens(word)|tokens(reading)))))
    db.execute('UPDATE archive_meta SET n=n+1 WHERE singleton=1')

def initialize_archive(db):
    db.execute('BEGIN IMMEDIATE')
    try:
        db.execute('CREATE TABLE IF NOT EXISTS archive_meta(singleton INTEGER PRIMARY KEY,n INTEGER NOT NULL)')
        db.execute("CREATE VIRTUAL TABLE IF NOT EXISTS history_fts USING fts5(grams,content='',detail=none)")
        meta=db.execute('SELECT n FROM archive_meta WHERE singleton=1').fetchone()
        total=db.execute('SELECT count(*) FROM history').fetchone()[0]
        if meta is None or meta[0]!=total:
            db.execute('DROP TABLE history_fts');db.execute("CREATE VIRTUAL TABLE history_fts USING fts5(grams,content='',detail=none)")
            db.execute('INSERT OR REPLACE INTO archive_meta VALUES(1,0)')
            for r in db.execute('SELECT round,word,reading FROM history'):index_history(db,*r)
        db.execute('COMMIT')
    except BaseException:
        db.execute('ROLLBACK');raise

def match_expr(q):
    n=min(3,len(q));parts=sorted({'g'+q[i:i+n].encode('utf-8').hex() for i in range(len(q)-n+1)})
    return ' AND '.join('"'+t+'"' for t in parts[:24])

def history_cursor(path,q,before):
    q=q.strip();before=before or 2**63-1
    with closing(sqlite3.connect(path.as_uri()+'?mode=ro',uri=True,timeout=.15)) as db:
        db.row_factory=sqlite3.Row;db.execute('PRAGMA query_only=ON');db.execute('PRAGMA trusted_schema=OFF')
        end=time.monotonic()+.10;db.set_progress_handler(lambda:int(time.monotonic()>=end),1000)
        try:
            db.execute('BEGIN');total=None
            if re.fullmatch(r'#?[0-9]{1,16}',q):
                rows=db.execute('SELECT * FROM history WHERE round=? AND round<?',(int(q.lstrip('#')),before)).fetchall();total=len(rows)
            elif q:
                reading=norm(q);expr=match_expr(q)
                if reading and reading!=q:expr='('+expr+') OR ('+match_expr(reading)+')'
                # Limit candidate inspection even when the grams match many false positives.
                # Cursor advances across inspected candidates, not only returned matches.
                candidates=db.execute('SELECT rowid FROM history_fts WHERE history_fts MATCH ? AND rowid<? ORDER BY rowid DESC LIMIT 1025',(expr,before)).fetchall()
                rows=[];last=None
                for c in candidates[:1024]:
                    last=c[0];r=db.execute('SELECT * FROM history WHERE round=?',(last,)).fetchone()
                    if r and (q in r['word'] or (reading and reading in r['reading'])):rows.append(r)
                    if len(rows)==100:break
                more=bool(last is not None and (len(rows)==100 or len(candidates)>1024))
                return {'items':[dict(r) for r in rows],'total':None,'next':last if more else None}
            else:
                total=db.execute('SELECT n FROM archive_meta WHERE singleton=1').fetchone()[0];rows=db.execute('SELECT * FROM history WHERE round<? ORDER BY round DESC LIMIT 101',(before,)).fetchall()
            return {'items':[dict(r) for r in rows[:100]],'total':total,'next':rows[99]['round'] if len(rows)>100 else None}
        except sqlite3.OperationalError as e:
            if getattr(e,'sqlite_errorcode',None) in (sqlite3.SQLITE_INTERRUPT,sqlite3.SQLITE_BUSY,sqlite3.SQLITE_LOCKED):
                from app.server import QueryBudgetExceeded
                raise QueryBudgetExceeded() from None
            raise
