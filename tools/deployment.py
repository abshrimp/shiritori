"""Host-side deployment coordination. Caller holds data/deployment.lock."""
import argparse, json, os, pathlib, sqlite3, sys, time
from contextlib import closing
sys.path.insert(0,str(pathlib.Path(__file__).resolve().parents[1]))
from tools.monitor import save, read


def drain(data,wait):
    """Finish the current vote and reveal; never cancel an existing operator pause."""
    path=data/'state.sqlite3';limit=time.monotonic()+wait
    with closing(sqlite3.connect(path.resolve().as_uri()+'?mode=rw',uri=True,timeout=5)) as db:
        with db:
            db.execute('BEGIN IMMEDIATE');phase,deadline=db.execute('SELECT phase,deadline FROM state').fetchone()
            paused,resume,scheduled=db.execute('SELECT paused,resume_at,pause_at FROM operator_control').fetchone();now=int(time.time()*1000)
            owned=False
            if paused and (resume is None or resume>now):
                if resume is not None or (scheduled is not None and scheduled>now):raise RuntimeError('Existing scheduled operator control; inspect before updating')
            else:
                at=deadline if phase=='results' else deadline+5000 if phase=='vote' else now
                db.execute('UPDATE operator_control SET paused=1,resume_at=NULL,pause_at=?,revision=revision+1 WHERE singleton=1',(at,));owned=True
                save(data/'deployment-drain.json',{'owned':True,'pause_at':at})
        while time.monotonic()<limit:
            phase,deadline=db.execute('SELECT phase,deadline FROM state').fetchone()
            if phase in ('paused','waiting'):
                return
            time.sleep(.1)
    raise TimeoutError('Game did not reach a safe round boundary')


def release(data):
    marker=data/'deployment-drain.json';info=read(marker)
    if not info.get('owned'):return
    with closing(sqlite3.connect((data/'state.sqlite3').resolve().as_uri()+'?mode=rw',uri=True,timeout=5)) as db,db:
        db.execute('BEGIN IMMEDIATE')
        paused,resume,at=db.execute('SELECT paused,resume_at,pause_at FROM operator_control').fetchone()
        if paused and resume is None and at==info['pause_at']:
            now=int(time.time()*1000);next_open=((now-5000)//30000+1)*30000+5000
            # Preserve the operator's announcement and the configured initial start.
            db.execute('UPDATE operator_control SET paused=1,resume_at=?,pause_at=NULL,revision=revision+1 WHERE singleton=1',(next_open,))
    marker.unlink(missing_ok=True)


def main():
    p=argparse.ArgumentParser();p.add_argument('action',choices=['drain','release','begin','end']);p.add_argument('--data',type=pathlib.Path,default=pathlib.Path('data'));p.add_argument('--wait',type=int,default=60);a=p.parse_args()
    if a.action=='drain':drain(a.data,a.wait)
    elif a.action=='release':release(a.data)
    elif a.action=='begin':save(a.data/'deployment-status.json',{'until':time.time()+600})
    else:(a.data/'deployment-status.json').unlink(missing_ok=True)
if __name__=='__main__':os.umask(0o077);main()
