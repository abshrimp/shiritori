"""SSH-only operator CLI. No public administration endpoints."""
import argparse, json, os, pathlib, sqlite3, sys, time, shutil, secrets, tempfile
from contextlib import closing
sys.path.insert(0,str(pathlib.Path(__file__).resolve().parents[1]))
from app.server import parse_start_at, now
from app.import_dictionary import norm
from app.operations import control, trim_operator_log
from app.instance_lock import acquire
from app.release_activation import file_generation, state_generation, fsync_directory, table_exists
from app.custom_dictionary import stage as stage_custom, list_words, inherit
from app.archive_index import initialize_archive
from app.nicoime_review import decide, list_reviews, stage_approved
from app.update_dictionary import collect_snapshot
from tools.backup import copy_db
from tools.reload_dictionary import reload_release

def connect(path):
    return sqlite3.connect(path.resolve().as_uri()+'?mode=rw',uri=True,timeout=5)

def change(data,args):
    with closing(connect(data/'state.sqlite3')) as db:
        db.execute('PRAGMA trusted_schema=OFF')
        with db:
            db.execute('BEGIN IMMEDIATE')
            action=args.action;detail=''
            if action=='pause':
                detail=args.message;db.execute('UPDATE operator_control SET paused=1,resume_at=NULL,pause_at=NULL,message=? WHERE singleton=1',(detail,))
            elif action=='resume':
                at=parse_start_at(args.at)
                if at is None or at<=now():raise ValueError('Specify a future :05 or :35 timestamp')
                detail=args.at;db.execute('UPDATE operator_control SET paused=1,resume_at=?,pause_at=NULL WHERE singleton=1',(at,))
            elif action=='announce':
                detail=args.message;db.execute('UPDATE operator_control SET message=? WHERE singleton=1',(detail,))
            elif action in ('block-word','unblock-word','block-reading','unblock-reading'):
                kind=action.split('-')[1];table='blocked_spellings' if kind=='word' else 'blocked_readings';detail=args.value.strip() if kind=='word' else norm(args.value)
                if not detail or len(detail)>512:raise ValueError('Invalid word or reading')
                if action.startswith('unblock'):db.execute(f'DELETE FROM {table} WHERE '+('word' if kind=='word' else 'reading')+'=?',(detail,))
                else:db.execute(f'INSERT OR IGNORE INTO {table} VALUES(?)',(detail,))
            elif action=='block':
                detail=args.id;db.execute('INSERT OR IGNORE INTO blocked_words VALUES(?)',(detail,))
            elif action=='unblock':
                detail=args.id;db.execute('DELETE FROM blocked_words WHERE id=?',(detail,))
            else:raise ValueError('invalid operation')
            db.execute('UPDATE operator_control SET revision=revision+1 WHERE singleton=1')
            db.execute('INSERT INTO operator_log VALUES(?,?,?)',(now(),action,detail));trim_operator_log(db,now())
        print(json.dumps(control(db,now()),ensure_ascii=False))

def main():
    p=argparse.ArgumentParser();p.add_argument('--data',type=pathlib.Path,default=pathlib.Path('data'));sp=p.add_subparsers(dest='action',required=True)
    a=sp.add_parser('pause');a.add_argument('message',nargs='?',default='メンテナンス中です。');a=sp.add_parser('resume');a.add_argument('at');a=sp.add_parser('announce');a.add_argument('message');
    for n in ('block','unblock'):
        a=sp.add_parser(n);a.add_argument('id')
    for n in ('block-word','unblock-word','block-reading','unblock-reading'):
        a=sp.add_parser(n);a.add_argument('value')
    sp.add_parser('doctor');sp.add_parser('storage');a=sp.add_parser('rotate-key');a.add_argument('--confirm',required=True);a=sp.add_parser('purge');a.add_argument('round',type=int);a.add_argument('--confirm',required=True);a=sp.add_parser('reset');a.add_argument('--confirm',required=True)
    a=sp.add_parser('find-word');a.add_argument('word');sp.add_parser('status');sp.add_parser('blocked');sp.add_parser('audit');sp.add_parser('rollback-dictionary');a=sp.add_parser('redact-history');a.add_argument('round',type=int);a=sp.add_parser('export');a.add_argument('table',choices=['history','round_results','round_candidates']);a.add_argument('output',type=pathlib.Path)
    a=sp.add_parser('refresh-dictionary');a.add_argument('--baseline',type=pathlib.Path);a.add_argument('--local-msime',type=pathlib.Path)
    a=sp.add_parser('reload-dictionary');a.add_argument('--archive',type=pathlib.Path);a.add_argument('--manifest',type=pathlib.Path)
    a=sp.add_parser('nicoime-review');a.add_argument('--decision',choices=('pending','approved','rejected'),default='pending')
    a=sp.add_parser('nicoime-decide');a.add_argument('decision',choices=('approved','rejected'));a.add_argument('ids',type=int,nargs='+')
    sp.add_parser('stage-approved-nicoime')
    for name in ('add-word','remove-word'):
        a=sp.add_parser(name);a.add_argument('word');a.add_argument('reading')
    sp.add_parser('custom-words')
    args=p.parse_args();data=args.data.resolve();action=args.action
    if action in ('add-word','remove-word'):
        print(json.dumps(stage_custom(data,action,args.word,args.reading),ensure_ascii=False,indent=2));return
    if action=='custom-words':
        result={'active':list_words(data/'dictionary.sqlite3')}
        pending=data/'dictionary.sqlite3.pending'
        try:result['pending']=list_words(pending)
        except sqlite3.OperationalError:
            if pending.exists():raise
        print(json.dumps(result,ensure_ascii=False,indent=2));return
    if action in ('pause','resume','announce','block','unblock','block-word','unblock-word','block-reading','unblock-reading'):
        if len(getattr(args,'message',''))>300 or len(getattr(args,'id',''))>2048:raise ValueError('input too long')
        return change(data,args)
    if action=='storage':
        print(json.dumps({'free_bytes':shutil.disk_usage(data).free,'files':{str(p.relative_to(data)):p.stat().st_size for p in data.glob('*.sqlite3*') if p.is_file()},'backup_bytes':sum(p.stat().st_size for p in (data/'backups').rglob('*') if p.is_file())},indent=2));return
    if action=='doctor':
        report={}
        for name in ('state.sqlite3','dictionary.sqlite3'):
            try:
                with closing(sqlite3.connect((data/name).as_uri()+'?mode=ro',uri=True,timeout=5)) as db:report[name]=db.execute('PRAGMA quick_check').fetchone()[0]
            except sqlite3.Error as e:report[name]=str(e)
        report['restore_pending']=(data/'.restore-in-progress').exists();report['free_bytes']=shutil.disk_usage(data).free
        from tools.monitor import read
        g=read(data/'health'/'game.json');report['heartbeat_age_seconds']=round(time.time()-g['time'],1) if 'time' in g else None
        print(json.dumps(report,ensure_ascii=False,indent=2))
        if report['restore_pending'] or any(report[n]!='ok' for n in ('state.sqlite3','dictionary.sqlite3')):raise SystemExit(1)
        return
    if action=='rotate-key':
        if args.confirm!='ROTATE-KEY':raise ValueError('Use --confirm ROTATE-KEY')
        lock=acquire(data/'state.sqlite3.lock')
        try:
            if (data/'.restore-in-progress').exists():raise RuntimeError('Interrupted restore')
            with closing(connect(data/'state.sqlite3')) as db,db:
                db.execute('PRAGMA secure_delete=ON');db.execute('BEGIN IMMEDIATE')
                phase=db.execute('SELECT phase FROM state').fetchone()[0]
                if phase not in ('paused','waiting') or not control(db,now())['maintenance'] or any(db.execute('SELECT 1 FROM '+table+' LIMIT 1').fetchone() for table in ('votes','ip_votes')):raise RuntimeError('Pause at a round boundary and stop the game before rotating')
                db.execute("UPDATE security_settings SET value=? WHERE key='secret'",(secrets.token_hex(32),));db.execute('DELETE FROM used_tokens')
                db.execute('INSERT INTO operator_log VALUES(?,?,?)',(now(),'rotate-key','all browser/admission credentials invalidated'));trim_operator_log(db,now())
            print('Key rotated; existing credentials invalidated. Resume at the next opening after restart.')
        finally:os.close(lock)
        return
    if action=='reset':
        if args.confirm!='RESET-GAME':raise ValueError('Use --confirm RESET-GAME')
        lock=acquire(data/'state.sqlite3.lock')
        try:
            if (data/'.restore-in-progress').exists():raise RuntimeError('Interrupted restore')
            # Save a consistent offline snapshot; leave dictionary intact.
            from tools.backup import backup
            saved=backup(data,data/'backups'/'before-reset')
            with closing(connect(data/'state.sqlite3')) as db:
                db.execute('PRAGMA secure_delete=ON');db.execute('BEGIN IMMEDIATE')
                for table in ('votes','ip_votes','used_tokens','impaired_attempts','history','usage','round_candidates','round_results','state','security_settings'):
                    db.execute('DELETE FROM '+table)
                db.execute('UPDATE archive_meta SET n=-1');db.execute('INSERT INTO operator_log VALUES(?,?,?)',(now(),'reset','game reset'));db.commit();initialize_archive(db)
            print('Reset; backup:',saved)
        finally:os.close(lock)
        return
    if action=='find-word':
        with closing(sqlite3.connect((data/'dictionary.sqlite3').as_uri()+'?mode=ro',uri=True)) as db:
            for r in db.execute('SELECT id,word,reading FROM words WHERE word=? OR reading=? LIMIT 100',(args.word,args.word)):print(json.dumps(r,ensure_ascii=False))
    elif action=='refresh-dictionary':
        print(json.dumps(collect_snapshot(data,baseline=args.baseline,local=args.local_msime),ensure_ascii=False))
    elif action=='reload-dictionary':
        manifest=json.loads(args.manifest.read_text()) if args.manifest else None
        print(json.dumps(reload_release(data,args.archive,manifest),ensure_ascii=False,indent=2))
    elif action=='nicoime-review':
        for item in list_reviews(data,args.decision):
            print(json.dumps(item,ensure_ascii=False))
    elif action=='nicoime-decide':
        decide(data,args.decision,args.ids)
        print(json.dumps({'decision':args.decision,'ids':args.ids}))
    elif action=='stage-approved-nicoime':
        print(json.dumps(stage_approved(data),ensure_ascii=False,indent=2))
    elif action=='rollback-dictionary':
        src=data/'dictionary.sqlite3';previous=data/'dictionary.sqlite3.previous';pending=data/'dictionary.sqlite3.pending'
        # Stop game AND updater first: staged update is activated at a round boundary.
        state_lock=acquire(data/'state.sqlite3.lock');update_lock=None
        try:
            update_lock=acquire(data/'dictionary.sqlite3.update.lock')
            if pending.exists():raise RuntimeError('A dictionary is already staged; inspect it first')
            if (data/'.restore-in-progress').exists():raise RuntimeError('Interrupted restore')
            with closing(connect(data/'state.sqlite3')) as db:
                active=state_generation(db)
            if file_generation(src)!=active or file_generation(previous)!=active:
                raise RuntimeError('Cannot roll back across a release migration; restore a matching state/dictionary backup pair')
            with tempfile.TemporaryDirectory(prefix='.rollback-',dir=data) as td:
                draft=pathlib.Path(td)/'dictionary.sqlite3'
                copy_db(previous,draft)
                with closing(sqlite3.connect(draft)) as db:
                    db.execute('ATTACH DATABASE ? AS lex',(src.as_uri()+'?mode=ro',))
                    with db:inherit(db)
                    if db.execute('PRAGMA main.quick_check').fetchone()[0]!='ok':raise ValueError('Invalid rollback dictionary')
                draft.chmod(0o600)
                with draft.open('rb') as f:os.fsync(f.fileno())
                os.link(draft,pending);fsync_directory(data)
            print('Rollback staged for the next round boundary; manual registrations preserved')
        finally:
            if update_lock is not None:os.close(update_lock)
            os.close(state_lock)
    elif action in ('redact-history','purge'):
        if action=='purge' and args.confirm!=f'ROUND-{args.round}':raise ValueError('Confirmation must match ROUND-<number>')
        # Offline: avoid stale SSE snapshot, cached pages, and current reveal.
        lock=acquire(data/'state.sqlite3.lock')
        try:
            with closing(connect(data/'state.sqlite3')) as db:
                db.execute('BEGIN IMMEDIATE');db.execute('PRAGMA secure_delete=ON')
                state=db.execute('SELECT round,phase FROM state').fetchone()
                if args.round>=state[0]:raise ValueError('Cannot redact the current round; wait until the next round')
                cur=db.execute("UPDATE history SET word='非表示',reading='非表示',id=?,usage=?,nico=NULL,hint=NULL WHERE round=?",(f'redacted:{args.round}',f'redacted:{args.round}',args.round))
                if not cur.rowcount:raise ValueError('Unknown round')
                # Remove the original candidate content from all attempts for this round,
                # but preserve numeric aggregate results and the game's current chain.
                if action=='purge':
                    db.execute("UPDATE round_candidates SET word='非表示',reading='非表示',word_id='redacted:'||attempt||':'||rank WHERE attempt IN (SELECT attempt FROM round_results WHERE round=?)",(args.round,))
                    db.execute("UPDATE round_results SET winner_id=CASE WHEN winner_id IS NULL THEN NULL ELSE 'redacted:'||attempt END WHERE round=?",(args.round,))
                db.execute('UPDATE archive_meta SET n=-1 WHERE singleton=1');db.execute('INSERT INTO operator_log VALUES(?,?,?)',(now(),action,str(args.round)));db.commit();initialize_archive(db)
        finally:os.close(lock)
    else:
        with closing(connect(data/'state.sqlite3')) as db:
            if action=='status':
                db.row_factory=sqlite3.Row;print(json.dumps({'state':dict(db.execute('SELECT round,attempt,letter,phase,deadline FROM state').fetchone()),'control':control(db,now())},ensure_ascii=False,indent=2))
            elif action=='blocked':
                for table in ('blocked_words','blocked_spellings','blocked_readings'):
                    for row in db.execute('SELECT * FROM '+table+' ORDER BY 1'):print(json.dumps({'table':table,'value':row[0]},ensure_ascii=False))
            elif action=='audit':
                logs=[tuple(row) for row in db.execute('SELECT * FROM operator_log ORDER BY rowid DESC LIMIT 100')]
                with closing(sqlite3.connect((data/'dictionary.sqlite3').as_uri()+'?mode=ro',uri=True)) as lex:
                    if table_exists(lex,'main','custom_word_log'):
                        logs.extend((at,action,json.dumps([word,reading],ensure_ascii=False)) for at,action,word,reading in lex.execute('SELECT at,action,word,reading FROM custom_word_log ORDER BY rowid DESC LIMIT 100'))
                for row in sorted(logs,key=lambda r:r[0],reverse=True)[:100]:print(json.dumps(row,ensure_ascii=False))
            elif action=='export':
                db.row_factory=sqlite3.Row
                with args.output.open('x',encoding='utf-8') as out:
                    for row in db.execute('SELECT * FROM '+args.table):out.write(json.dumps(dict(row),ensure_ascii=False)+'\n')
if __name__=='__main__':os.umask(0o077);main()
