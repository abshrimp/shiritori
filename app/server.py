import os, sqlite3, time, threading, secrets, json, re, pathlib, logging, urllib.parse, sys
from app.import_dictionary import ALT, norm
from app.priority_dictionary import has_priority
from app.release_activation import generation, state_generation, synchronize, fsync_directory
from app.security import Security, digest
import hmac
from contextlib import closing
from datetime import datetime, timezone, timedelta
from app.archive_index import initialize_archive, index_history, history_cursor
from app.round_archive import initialize_round_archive, archive_round
from app.operations import initialize as initialize_operations, control, ELIGIBLE, migrate, trim_operator_log
ROOT=pathlib.Path(__file__).resolve().parents[1]
def now(): return int(time.time()*1000)
ROUND_MS=30000
OPENING_MS=5000

def parse_start_at(value):
    """ISO 8601, seconds required; a missing offset means Japan time."""
    if not value or not value.strip():return None
    value=value.strip()
    if not re.fullmatch(r'\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:(?:05|35)(?:Z|[+-](?:[01]\d|2[0-3]):[0-5]\d)?',value):
        raise ValueError('GAME_START_AT must be YYYY-MM-DDTHH:MM:05 or :35, with optional UTC offset (default JST)')
    dt=datetime.fromisoformat(value.replace('Z','+00:00'))
    if dt.tzinfo is None:dt=dt.replace(tzinfo=timezone(timedelta(hours=9)))
    t=int(dt.timestamp())*1000
    if t%ROUND_MS!=OPENING_MS:raise ValueError('GAME_START_AT must align to :05 or :35 UTC/JST')
    return t

def boundary(t):
    return t//ROUND_MS*ROUND_MS

def waiting_result(letter,t):
    return json.dumps({'ranks':[],'total':0,'participants':0,'auto':False,'next':letter,'started':boundary(t),'waiting':True},ensure_ascii=False)
class QueryBudgetExceeded(Exception):pass

def pack(r):
    if r is None:return None
    return {k:r[k] for k in ('id','word','reading','nico','hint','usage')}
class Game:
    def __init__(self, dictionary, state, vote_ms=25000, result_ms=5000, initial='し', *, aligned=True, skip_unattended=False, start_at=None, seed_shiritori=False):
        if aligned and (vote_ms,result_ms)!=(25000,5000):raise ValueError('Fixed schedule requires 25s voting and 5s results')
        if start_at is not None and (not aligned or type(start_at) is not int or start_at%ROUND_MS!=OPENING_MS):raise ValueError("Invalid aligned game start")
        self.aligned=aligned;self.seed_shiritori=seed_shiritori;self.state_path=pathlib.Path(state).resolve()
        if (self.state_path.parent/".restore-in-progress").exists():raise RuntimeError("Interrupted restore: run tools/restore.py --recover before startup")
        self.lock=threading.RLock();self.dictionary=pathlib.Path(dictionary).resolve();self.pool_cache={};self.live_count=None;self.vote_ms=vote_ms;self.result_ms=result_ms;self.online={};self.rate={}
        if not pathlib.Path(dictionary).is_file():raise RuntimeError('Import dictionary first')
        pathlib.Path(state).parent.mkdir(parents=True,exist_ok=True)
        self.db=sqlite3.connect(state,check_same_thread=False,isolation_level=None);self.db.row_factory=sqlite3.Row
        self.db.execute('PRAGMA journal_mode=WAL');self.db.execute('PRAGMA busy_timeout=1000');self.db.execute('PRAGMA synchronous=FULL');self.db.execute('PRAGMA trusted_schema=OFF')
        self.db.execute('ATTACH DATABASE ? AS lex',(pathlib.Path(dictionary).resolve().as_uri()+'?mode=ro',))
        self.db.executescript('''CREATE TABLE IF NOT EXISTS state(singleton INTEGER PRIMARY KEY CHECK(singleton=1),round INTEGER,attempt INTEGER,letter TEXT,phase TEXT,deadline INTEGER,result TEXT);
        CREATE TABLE IF NOT EXISTS votes(attempt INTEGER,client TEXT,word TEXT,PRIMARY KEY(attempt,client));
        CREATE TABLE IF NOT EXISTS history(round INTEGER PRIMARY KEY,word TEXT,reading TEXT,id TEXT,usage TEXT,nico TEXT,hint TEXT,at INTEGER, votes INTEGER,automatic INTEGER);
        CREATE TABLE IF NOT EXISTS usage(key TEXT PRIMARY KEY,n INTEGER NOT NULL);
        CREATE TABLE IF NOT EXISTS security_settings(key TEXT PRIMARY KEY,value TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS ip_votes(attempt INTEGER,ip_hash TEXT,PRIMARY KEY(attempt,ip_hash));
        CREATE TABLE IF NOT EXISTS used_tokens(token_hash TEXT PRIMARY KEY,expires INTEGER);
        CREATE INDEX IF NOT EXISTS token_expiry ON used_tokens(expires);
        CREATE INDEX IF NOT EXISTS vote_word ON votes(attempt,word);
        CREATE TABLE IF NOT EXISTS impaired_attempts(attempt INTEGER PRIMARY KEY);''')
        if self.db.execute("PRAGMA user_version").fetchone()[0]>1:
            self.db.close();raise RuntimeError("Database schema newer than this application")
        initialize_archive(self.db)
        initialize_round_archive(self.db)
        initialize_operations(self.db)
        migrate(self.db)
        # Recover a release rename that survived a crash before the state transaction.
        synchronize(self.db)
        self.last_cleanup=0
        self.db.execute("PRAGMA secure_delete=ON")
        self.control_revision=-1
        t=now()
        self.db.execute('BEGIN IMMEDIATE')
        try:
            if start_at is not None and t<start_at:
                created=self.db.execute('INSERT OR IGNORE INTO state VALUES(1,1,1,?,?,?,NULL)',(initial,'waiting',start_at))
            elif self.aligned and t<boundary(t)+OPENING_MS:
                created=self.db.execute('INSERT OR IGNORE INTO state VALUES(1,1,1,?,?,?,?)',(initial,'results',boundary(t)+OPENING_MS,waiting_result(initial,t)))
            else:
                created=self.db.execute('INSERT OR IGNORE INTO state VALUES(1,1,1,?,?,?,NULL)',(initial,'vote',boundary(t)+ROUND_MS if self.aligned else t+vote_ms))
            if created.rowcount and self.seed_shiritori and self.s()['phase']!='waiting':
                self.seed_start_word(t)
            self.db.execute('COMMIT')
        except BaseException:
            self.db.execute('ROLLBACK');raise
        # Only a never-launched game can be rescheduled. An empty setting preserves
        # a persisted waiting deadline; once launched, a restart never rewinds it.
        if start_at is not None and self.s()['phase']=='waiting':
            self.db.execute('UPDATE state SET deadline=? WHERE singleton=1',(start_at,))
        if self.aligned:
            # Migrate an in-flight round from the old relative schedule, without rewriting history.
            s=self.s()
            if s['phase']=='vote' and s['deadline']%ROUND_MS:
                if t<boundary(t)+OPENING_MS:
                    deadline=min(((s['deadline']+ROUND_MS-1)//ROUND_MS)*ROUND_MS,boundary(t))
                else:
                    deadline=min(((s['deadline']+ROUND_MS-1)//ROUND_MS)*ROUND_MS,boundary(t)+ROUND_MS)
                self.db.execute('UPDATE state SET deadline=? WHERE singleton=1',(deadline,))
            elif s['phase']=='results' and s['deadline']%ROUND_MS!=OPENING_MS:
                self.db.execute('UPDATE state SET deadline=? WHERE singleton=1',(boundary(t)+OPENING_MS,))
        self.db.execute("INSERT OR IGNORE INTO security_settings VALUES('secret',?)",(secrets.token_hex(32),))
        self.secret=bytes.fromhex(self.db.execute("SELECT value FROM security_settings WHERE key='secret'").fetchone()[0])
        # Preserve persisted real votes; do not invent a winner for a missed zero-vote round after downtime.
        if skip_unattended:
            previous=self.s()
            if previous['phase']=='vote' and now()>=previous['deadline']:self.mark_impaired(previous['attempt'])
        self.recovering=True
        try:self.advance()
        finally:self.recovering=False
    def seed_start_word(self,t):
        """Add the fixed first word without inventing a vote or completed tally."""
        word='しりとり'
        row=self.db.execute('SELECT id,usage,nico,hint FROM lex.words WHERE reading=? ORDER BY (word=?) DESC,jmdict DESC,id LIMIT 1',(word,word)).fetchone()
        key,usage,nico,hint=tuple(row) if row else ('seed:shiritori','seed:shiritori',None,None)
        self.db.execute('INSERT INTO history VALUES(?,?,?,?,?,?,?,?,?,?)',(1,word,word,key,usage,nico,hint,t,0,1))
        index_history(self.db,1,word,word)
        self.db.execute('INSERT INTO usage VALUES(?,1) ON CONFLICT(key) DO UPDATE SET n=max(n,1)',(usage,))
        self.db.execute('INSERT INTO usage SELECT DISTINCT usage,1 FROM lex.words WHERE reading=? ON CONFLICT(key) DO UPDATE SET n=max(n,1)',(word,))
        state=self.s()
        result=waiting_result('り',t) if state['phase']=='results' else None
        self.db.execute('UPDATE state SET round=2,attempt=2,letter=?,result=? WHERE singleton=1',('り',result))
        self.pool_cache.clear()
    def s(self): return self.db.execute('SELECT * FROM state').fetchone()
    def pool(self,s):
        chars=[s['letter']]+([ALT[s['letter']]] if s['letter'] in ALT else [])
        clause='w.initial IN ('+','.join('?'*len(chars))+')'
        base=' FROM lex.words w LEFT JOIN usage u ON u.key=w.usage WHERE '+clause+ELIGIBLE
        key=(s['attempt'],s['letter'])
        if key not in self.pool_cache:self.pool_cache[key]=self.db.execute('SELECT min(coalesce(u.n,0))'+base,chars).fetchone()[0]
        minimum=self.pool_cache[key]
        return base,chars,minimum
    def auto_word(self,base,chars,minimum):
        args=(*chars,minimum)
        eligible=base+' AND coalesce(u.n,0)=?'
        if has_priority(self.db,'lex'):
            weighted=eligible.replace(' WHERE ',' LEFT JOIN lex.auto_priority p ON p.id=w.id WHERE ',1)
            candidates=self.db.execute('SELECT w.id,coalesce(p.weight,1)'+weighted+' AND w.jmdict=1 ORDER BY w.id',args).fetchall()
            if candidates:
                # Weight each nonempty priority tier, not every word. A large
                # number of rare words must not outweigh a small common tier.
                tiers={}
                for id,priority in candidates:tiers.setdefault(priority,[]).append(id)
                tier_weights={100:10_000,60:1_000,30:100,10:10,1:1}
                ticket=secrets.randbelow(sum(tier_weights[p] for p in tiers))
                for priority in sorted(tiers,reverse=True):
                    weight=tier_weights[priority]
                    if ticket<weight:
                        ids=tiers[priority]
                        id=ids[secrets.randbelow(len(ids))]
                        return self.db.execute('SELECT w.*,0 AS n FROM lex.words w WHERE w.id=?',(id,)).fetchone()
                    ticket-=weight
        # Older dictionary releases, or no eligible JMdict word: preserve the original behavior.
        return self.db.execute('SELECT w.*,0 AS n'+eligible+' ORDER BY w.jmdict DESC,random() LIMIT 1',args).fetchone()
    def presence(self,t):
        if self.live_count is not None:return self.live_count
        self.online={k:v for k,v in self.online.items() if t-v<15000};return len(self.online)
    def advance(self):
        with self.lock:
            s=self.s(); t=now();ctl=control(self.db,t)
            if t-self.last_cleanup>=5000 or t<self.last_cleanup:
                self.db.execute('DELETE FROM used_tokens WHERE expires<=?',(t,));self.last_cleanup=t
                if not getattr(self,'last_log_cleanup',0) or t-self.last_log_cleanup>=86400000:
                    trim_operator_log(self.db,t);self.last_log_cleanup=t
            if self.control_revision!=ctl['revision']:
                self.pool_cache.clear();self.control_revision=ctl['revision']
            if s['phase']=='paused':
                if ctl['maintenance']:return
                # Resume aligned to the next open window; no fictitious rounds.
                if self.aligned and t<boundary(t)+OPENING_MS:
                    self.db.execute("UPDATE state SET phase='results',deadline=?,result=? WHERE singleton=1",(boundary(t)+OPENING_MS,waiting_result(s['letter'],t)))
                else:self.db.execute("UPDATE state SET phase='vote',deadline=? WHERE singleton=1",(boundary(t)+ROUND_MS if self.aligned else t+self.vote_ms,))
                return
            if ctl['maintenance'] and s['phase']=='waiting':return
            if t<s['deadline']:return
            self.db.execute('BEGIN IMMEDIATE')
            try:
                ctl=control(self.db,t)
                if ctl['maintenance'] and s['phase']=='waiting':
                    self.db.execute('ROLLBACK');return
                if s['phase']=='waiting':
                    # Starting after the scheduled instant never manufactures historical rounds.
                    if t<boundary(t)+OPENING_MS:
                        phase='results';deadline=boundary(t)+OPENING_MS;result=waiting_result(s['letter'],t)
                    else:
                        phase='vote';deadline=boundary(t)+ROUND_MS;result=None
                    self.db.execute('UPDATE state SET phase=?,deadline=?,result=? WHERE singleton=1',(phase,deadline,result))
                    if self.seed_shiritori and s['round']==1 and s['attempt']==1:
                        self.seed_start_word(t)
                elif s['phase']=='vote':
                    opened=s['deadline'] if self.aligned else t
                    rows=self.db.execute('SELECT w.*,count(*) AS n FROM votes v JOIN lex.words w ON v.word=w.id WHERE attempt=?'+ELIGIBLE+' GROUP BY w.id ORDER BY n DESC',(s['attempt'],)).fetchall()
                    # Uniform random permutation within each tie group.
                    rows=list(rows);secrets.SystemRandom().shuffle(rows);rows.sort(key=lambda r:-r['n']);total=sum(r['n'] for r in rows);auto=not rows
                    impaired=ctl['maintenance'] or bool(self.db.execute('SELECT 1 FROM impaired_attempts WHERE attempt=?',(s['attempt'],)).fetchone())
                    if auto and not impaired:
                        base,chars,m=self.pool(s)
                        if m is not None:
                            row=self.auto_word(base,chars,m)
                            if row:rows=[row]
                    winner=rows[0] if rows else None
                    observed=self.presence(t)
                    result={'ranks':[{'w':pack(r),'n':r['n']} for r in rows[:3]],'total':total,'participants':max(observed,total),'auto':auto and bool(winner),'next':winner['last'] if winner else s['letter'],'started':opened,'impaired':bool(not winner and impaired)}
                    archive_round(self.db,s,rows,result,t,None if self.recovering else observed,impaired,self.aligned)
                    if winner:
                        self.db.execute('INSERT INTO history VALUES(?,?,?,?,?,?,?,?,?,?)',(s['round'],winner['word'],winner['reading'],winner['id'],winner['usage'],winner['nico'],winner['hint'],opened,winner['n'],int(auto)))
                        index_history(self.db,s['round'],winner['word'],winner['reading'])
                        self.db.execute('INSERT INTO usage VALUES(?,1) ON CONFLICT(key) DO UPDATE SET n=n+1',(winner['usage'],))
                    self.db.execute('UPDATE state SET phase=\'results\',deadline=?,result=? WHERE singleton=1',(opened+self.result_ms,json.dumps(result,ensure_ascii=False)))
                else:
                    result=json.loads(s['result']);next_letter=result['next']
                    if self.aligned and t<boundary(t)+OPENING_MS:
                        # Restart during a later opening window: wait for its end without inventing a winner.
                        next_phase='results';next_deadline=boundary(t)+OPENING_MS;next_result=waiting_result(next_letter,t)
                    else:
                        next_phase='vote';next_deadline=boundary(t)+ROUND_MS if self.aligned else t+self.vote_ms;next_result=None
                    if ctl['maintenance']:next_phase='paused';next_deadline=2**53-1;next_result=None
                    self.db.execute('UPDATE state SET round=round+?,attempt=attempt+1,letter=?,phase=?,deadline=?,result=? WHERE singleton=1',(int(bool(result['ranks'])),next_letter,next_phase,next_deadline,next_result));self.db.execute('DELETE FROM votes WHERE attempt<=?',(s['attempt'],));self.db.execute('DELETE FROM ip_votes WHERE attempt<=?',(s['attempt'],))
                self.db.execute('DELETE FROM used_tokens WHERE expires<=?',(t,));self.db.execute('DELETE FROM impaired_attempts WHERE attempt<?',(s['attempt'],))
                self.db.execute('COMMIT')
                if s['phase'] in ('results','waiting'):
                    self.pool_cache.clear();self.apply_pending()
            except Exception:
                if self.db.in_transaction:self.db.execute('ROLLBACK')
                raise
            if self.aligned and s['phase']=='vote' and now()>=self.s()['deadline']:
                self.advance()
    def apply_pending(self):
        pending=self.dictionary.with_name(self.dictionary.name+'.pending')
        if not pending.exists():return
        backup=self.dictionary.with_name(self.dictionary.name+'.previous')
        from app.instance_lock import acquire
        try: lock=acquire(self.dictionary.with_name(self.dictionary.name+'.update.lock'))
        except RuntimeError:return
        backup_lock=None;swapped=False
        old_generation=state_generation(self.db);candidate_generation=old_generation
        try:
            if not pending.exists():return
            # Avoid a paired backup spanning the release's state migration.
            try:backup_lock=acquire(self.state_path.parent/'backup-operation.lock')
            except RuntimeError:return
            if self.db.execute('SELECT 1 FROM votes LIMIT 1').fetchone():return
            with closing(sqlite3.connect(pending.as_uri()+'?mode=ro',uri=True)) as candidate:
                candidate.execute('PRAGMA trusted_schema=OFF')
                candidate_generation,parent=generation(candidate)
                if candidate_generation!=old_generation and (not candidate_generation or parent!=old_generation):
                    raise RuntimeError('Incompatible pending dictionary generation')
                candidate.execute('SELECT 1 FROM words LIMIT 1').fetchone()
            if candidate_generation!=old_generation:
                self.dictionary.with_name(self.dictionary.name+'.nico-date').unlink(missing_ok=True)
            backup.unlink(missing_ok=True);os.link(self.dictionary,backup)
            self.db.execute('DETACH DATABASE lex')
            pending.replace(self.dictionary);swapped=True
            fsync_directory(self.dictionary.parent)
            self.db.execute('ATTACH DATABASE ? AS lex',(self.dictionary.as_uri()+'?mode=ro',))
            self.db.execute('SELECT 1 FROM lex.words LIMIT 1').fetchone()
            synchronize(self.db)
            self.pool_cache.clear()
            logging.info('Dictionary update activated at round boundary')
        except Exception:
            logging.exception('dictionary activation failed')
            # State migration and its marker commit together. Never roll a
            # committed release back to an older, incompatible generation.
            if swapped and (candidate_generation==old_generation or state_generation(self.db)==old_generation):
                if any(r[1]=='lex' for r in self.db.execute('PRAGMA database_list')):self.db.execute('DETACH DATABASE lex')
                backup.replace(self.dictionary)
                fsync_directory(self.dictionary.parent)
            if not any(r[1]=='lex' for r in self.db.execute('PRAGMA database_list')):self.db.execute('ATTACH DATABASE ? AS lex',(self.dictionary.as_uri()+'?mode=ro',))
            if generation(self.db,'lex')[0]!=state_generation(self.db):raise RuntimeError('Dictionary activation requires recovery')
        finally:
            if backup_lock is not None:os.close(backup_lock)
            os.close(lock)
    def state(self,client,ip=None):
        with self.lock:
            self.advance();s=self.s();t=now()
            if self.live_count is None:self.online[ip or client]=t
            result=json.loads(s['result']) if s['result'] else None
            voted=self.db.execute('SELECT w.* FROM votes v JOIN lex.words w ON w.id=v.word WHERE attempt=? AND client=?',(s['attempt'],client)).fetchone()
            personal=None
            if result and voted:personal={'w':pack(voted),'n':self.db.execute('SELECT count(*) FROM votes WHERE attempt=? AND word=?',(s['attempt'],voted['id'])).fetchone()[0]}
            history=[dict(r) for r in self.db.execute('SELECT * FROM history WHERE round<? ORDER BY round DESC LIMIT 8',(s['round'],)).fetchall()][::-1]
            return {**control(self.db,t),'ipBlocked':bool(ip and not voted and self.ip_voted(s['attempt'],ip)),'cycle':1 if s['phase']=='waiting' else (self.pool(s)[2] or 0)+1,'round':s['round'],'attempt':s['attempt'],'letter':s['letter'],'phase':s['phase'],'deadline':s['deadline'],'serverTime':t,'voteMs':self.vote_ms,'resultMs':self.result_ms,'participants':self.presence(t),'voted':pack(voted),'personal':personal,'result':result,'history':history}
    def snapshot(self):
        with self.lock:
            s=self.s();t=now();a=s['attempt'];result=json.loads(s['result']) if s['result'] else None
            history=[dict(r) for r in self.db.execute('SELECT * FROM history WHERE round<? ORDER BY round DESC LIMIT 8',(s['round'],)).fetchall()][::-1]
            common={**control(self.db,t),'cycle':1 if s['phase']=='waiting' else (self.pool(s)[2] or 0)+1,'round':s['round'],'attempt':a,'letter':s['letter'],'phase':s['phase'],'deadline':s['deadline'],'serverTime':t,'voteMs':self.vote_ms,'resultMs':self.result_ms,'participants':self.presence(t),'result':result,'history':history}
            words={};clients={};counts={}
            for r in self.db.execute('SELECT v.client,w.* FROM votes v JOIN lex.words w ON w.id=v.word WHERE v.attempt=?',(a,)):
                k=r['id'];clients[r['client']]=k
                if k not in words:words[k]=pack(r)
                counts[k]=counts.get(k,0)+1
            ips={r[0] for r in self.db.execute('SELECT ip_hash FROM ip_votes WHERE attempt=?',(a,))}
            return common,clients,words,counts,ips
    def search(self,q,attempt,*,isolated=False,minimum=None):
        if not isolated:
            with self.lock:
                self.advance();s=self.s()
                if s['phase']!='vote':return {'options':[],'message':'受付終了'}
                base,chars,m=self.pool(s)
                return self._search(self.db,s,q,attempt,base,chars,m)
        # Independent read-only WAL snapshot; never advances the round or holds the writer lock.
        with closing(sqlite3.connect(self.state_path.as_uri()+'?mode=ro',uri=True,timeout=.1)) as db:
            db.row_factory=sqlite3.Row;db.execute('PRAGMA trusted_schema=OFF')
            db.execute('ATTACH DATABASE ? AS lex',(self.dictionary.as_uri()+'?mode=ro',));db.execute('PRAGMA query_only=ON')
            end=time.monotonic()+.075;db.set_progress_handler(lambda:int(time.monotonic()>=end),1000)
            try:
                db.execute('BEGIN');s=db.execute('SELECT * FROM state').fetchone()
                # A concurrent rename may leave this reader on the old inode.
                if generation(db,'lex')[0]!=state_generation(db):raise QueryBudgetExceeded()
                chars=[s['letter']]+([ALT[s['letter']]] if s['letter'] in ALT else [])
                base=' FROM lex.words w LEFT JOIN usage u ON u.key=w.usage WHERE w.initial IN ('+','.join('?'*len(chars))+')'+ELIGIBLE
                return self._search(db,s,q,attempt,base,chars,minimum)
            except sqlite3.OperationalError as e:
                if getattr(e,'sqlite_errorcode',None) in (sqlite3.SQLITE_INTERRUPT,sqlite3.SQLITE_BUSY,sqlite3.SQLITE_LOCKED):raise QueryBudgetExceeded() from None
                raise
    def _search(self,db,s,q,attempt,base,chars,m):
        q=norm(q)
        if control(db,now())['maintenance'] or s['phase']!='vote' or s['attempt']!=attempt:return {'options':[],'message':'ラウンドが変わりました'}
        if len(q)>512 or not re.fullmatch('[ぁ-ゖゝゞー]*',q) or m is None:return {'options':[],'message':'一致する言葉がありません'}
        # Empty input searches the displayed starting kana and its allowed alternative.
        prefixes={c+q for c in chars};prefixes.update([q] if q and q[0] in chars else [])
        marks=','.join('?'*len(prefixes))
        # Reuse JMdict frequency tiers for exact-reading candidates. Older dictionaries
        # without priority metadata still prefer JMdict entries over other sources.
        search_base=base;order='w.jmdict DESC,w.word,w.id'
        if has_priority(db,'lex'):
            search_base=base.replace(' WHERE ',' LEFT JOIN lex.auto_priority p ON p.id=w.id WHERE ',1)
            order='coalesce(p.weight,1) DESC,'+order
        rows=db.execute('SELECT w.*,coalesce(u.n,0) AS n'+search_base+' AND w.reading IN ('+marks+') ORDER BY '+order,(*chars,*sorted(prefixes))).fetchall()
        if not rows:
            # Each range uses the (initial, reading) index and stops after two hits.
            found={}
            for prefix in sorted(prefixes):
                for r in db.execute('SELECT w.*,coalesce(u.n,0) AS n FROM lex.words w LEFT JOIN usage u ON u.key=w.usage WHERE w.initial=?'+ELIGIBLE+' AND w.reading>=? AND w.reading<? LIMIT 2',(prefix[0],prefix,prefix+'\U0010ffff')):
                    found[r['id']]=r
                if len(found)>1:return {'options':[],'message':'候補が複数あります。もう少し入力してください'}
            rows=list(found.values())
        return {'options':[dict(pack(r),used=r['n']!=m) for r in rows],'message':'一致する言葉がありません'}
    def ip_key(self,attempt,ip):return digest(self.secret,'vote-ip',f'{attempt}:{ip}')
    def ip_keys(self,attempt,group):
        # A legacy IP-only vote remains protected until this round ends.
        return (self.ip_key(attempt,group),self.ip_key(attempt,group.split('|',1)[0]))
    def ip_voted(self,attempt,ip):return self.db.execute('SELECT 1 FROM ip_votes WHERE attempt=? AND ip_hash IN (?,?)',(attempt,*self.ip_keys(attempt,ip))).fetchone() is not None
    def validate_vote(self,client,attempt,word,ip):
        self.advance();s=self.s()
        if control(self.db,now())['maintenance'] or s['phase']!='vote' or attempt!=s['attempt']:raise ValueError('受付終了')
        if self.db.execute('SELECT 1 FROM votes WHERE attempt=? AND client=?',(attempt,client)).fetchone():raise ValueError('投票済みです')
        if ip and self.ip_voted(attempt,ip):raise ValueError('この端末からは投票済みです')
        base,chars,m=self.pool(s);row=self.db.execute('SELECT w.id'+base+' AND w.id=? AND coalesce(u.n,0)=?',(*chars,word,m)).fetchone()
        if not row:raise ValueError('投票できない単語です')
        if now()>=s['deadline']:raise ValueError('受付終了')
    def vote(self,client,attempt,word,ip=None,token=None):
        with self.lock:
            self.validate_vote(client,attempt,word,ip)
            self.db.execute('BEGIN IMMEDIATE')
            try:
                if control(self.db,now())['maintenance'] or not self.db.execute('SELECT 1 FROM lex.words w WHERE w.id=?'+ELIGIBLE,(word,)).fetchone():raise ValueError('受付終了')
                # A concurrent operator exclusion may change the minimum usage tier.
                ctl=control(self.db,now())
                if ctl['revision']!=self.control_revision:
                    self.pool_cache.clear();self.control_revision=ctl['revision']
                    base,chars,m=self.pool(self.s())
                    if not self.db.execute('SELECT w.id'+base+' AND w.id=? AND coalesce(u.n,0)=?',(*chars,word,m)).fetchone():raise ValueError('投票できない単語です')
                if token:
                    token_hash=digest(self.secret,'turnstile',token)
                    if self.db.execute('SELECT 1 FROM used_tokens WHERE token_hash=?',(token_hash,)).fetchone():raise ValueError('認証をやり直してください')
                    self.db.execute('INSERT INTO used_tokens VALUES(?,?)',(token_hash,now()+300000))
                if ip:self.db.execute('INSERT INTO ip_votes VALUES(?,?)',(attempt,self.ip_key(attempt,ip)))
                self.db.execute('INSERT INTO votes VALUES(?,?,?)',(attempt,client,word))
                if now()>=self.s()['deadline']:raise ValueError('受付終了')
                self.db.execute('COMMIT')
            except Exception:
                self.db.execute('ROLLBACK');raise
            return self.state(client,ip)
    def history_cursor(self,q,before):
        return history_cursor(self.state_path,q,before)
    def mark_impaired(self,attempt):
        s=self.s()
        if s["attempt"]==attempt and s["phase"]=="vote":self.db.execute("INSERT OR IGNORE INTO impaired_attempts VALUES(?)",(attempt,))
    def history(self,q,page):
        # Read-only WAL snapshot, isolated from the scheduler and vote writer.
        from contextlib import closing
        q=q.strip();args=[];where=''
        if re.fullmatch(r'#?\d+',q):where=' WHERE round=?';args=[q.lstrip('#')]
        elif q:where=' WHERE instr(word,?)>0 OR instr(reading,?)>0';args=[q,norm(q)]
        with closing(sqlite3.connect(self.state_path.as_uri()+'?mode=ro',uri=True,timeout=.25)) as db:
            db.row_factory=sqlite3.Row;db.execute('PRAGMA trusted_schema=OFF');db.execute('PRAGMA query_only=ON')
            end=time.monotonic()+.075;db.set_progress_handler(lambda: int(time.monotonic()>=end),1000)
            try:
                db.execute('BEGIN')
                total=db.execute('SELECT count(*) FROM history'+where,args).fetchone()[0]
                if page*100>=total:return {'total':total,'items':[]}
                return {'total':total,'items':[dict(r) for r in db.execute('SELECT * FROM history'+where+' ORDER BY round DESC LIMIT 100 OFFSET ?',(*args,page*100))]}
            except sqlite3.OperationalError as e:
                if getattr(e,'sqlite_errorcode',None) in (sqlite3.SQLITE_INTERRUPT,sqlite3.SQLITE_BUSY,sqlite3.SQLITE_LOCKED):raise QueryBudgetExceeded() from None
                raise
