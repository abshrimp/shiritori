"""Aggregate-only host monitoring. No raw IP, token, exception text or URL in alerts."""
import argparse, datetime, json, os, pathlib, shutil, sys, time, urllib.request
from tempfile import NamedTemporaryFile
from urllib.parse import urlsplit, urlunsplit


def read(path):
    try:
        value=json.loads(path.read_text())
        return value if isinstance(value,dict) else {}
    except (ValueError,OSError):return {}


def integer(name,default,low=1,high=86400):
    value=int(os.getenv(name,str(default)))
    if not low<=value<=high:raise ValueError('Invalid '+name)
    return value


def enabled(name,default='1'):
    return os.getenv(name,default)=='1'


def save(path,payload,mode=0o600):
    path.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
    with NamedTemporaryFile(mode='w',dir=path.parent,delete=False) as f:
        tmp=pathlib.Path(f.name)
        try:
            json.dump(payload,f);f.flush();os.fsync(f.fileno());tmp.chmod(mode);tmp.replace(path)
        finally:tmp.unlink(missing_ok=True)


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,*args,**kwargs):return None


def probe(url):
    if not url:return True
    try:
        with urllib.request.build_opener(NoRedirect()).open(urllib.request.Request(url,headers={'User-Agent':'ShiritoriHealth/1.0','Cache-Control':'no-cache'}),timeout=10) as r:return r.status==200 and json.loads(r.read(1024))=={'ok':True}
    except Exception:return False


def host_sample(data):
    out={}
    try:
        cpu=list(map(int,pathlib.Path('/proc/stat').read_text().splitlines()[0].split()[1:9]));out['cpu_total']=sum(cpu);out['cpu_idle']=cpu[3]+cpu[4]
        mem={line.split(':')[0]:int(line.split()[1]) for line in pathlib.Path('/proc/meminfo').read_text().splitlines() if line.startswith(('MemTotal:','MemAvailable:'))}
        out['memory_pct']=100*(1-mem['MemAvailable']/mem['MemTotal'])
        out['oom_kill']=int(next(line.split()[1] for line in pathlib.Path('/proc/vmstat').read_text().splitlines() if line.startswith('oom_kill ')))
        out['boot_id']=pathlib.Path('/proc/sys/kernel/random/boot_id').read_text().strip()
    except (OSError,ValueError,KeyError,StopIteration,IndexError):pass
    try:
        disk=shutil.disk_usage(data);out['disk_pct']=100*disk.used/disk.total;out['disk_used']=disk.used
    except OSError:pass
    return out


def check(data,previous,public,sample=None):
    now=time.time();health=data/'health';g=read(health/'game.json');issues=[];sample=host_sample(data) if sample is None else sample
    # Deployment suppression is bounded; regular operator pause is still monitored.
    deploying=read(data/'deployment-status.json').get('until',0)>now
    if not deploying:
        if now-g.get('time',0)>60:issues.append('game heartbeat missing/stale')
        if g and not g.get('disk_ok'):issues.append('disk capacity low')
        capacity=g.get('max_streams',0)
        if now-g.get('time',0)<=60 and capacity>0 and 100*g.get('streams',0)>=capacity*integer('MONITOR_SSE_THRESHOLD',85,1,100):issues.append('SSE capacity high')
        if public:
            u=urlsplit(public);target=urlunsplit((u.scheme,u.netloc,'/healthz','',''))
            if not probe(target):issues.append('public game health unavailable')
    jobs=[('backup','AUTO_BACKUP',5,health/'backup.json'),('dictionary','NICO_AUTO_UPDATE',6,health/'dictionary.json')]
    if enabled('MONITOR_OFFSITE_ENABLED','0'):
        jobs.append(('offsite','MONITOR_OFFSITE_ENABLED',7,pathlib.Path(os.getenv('MONITOR_OFFSITE_STATUS','/var/lib/shiritori-offsite/status.json'))))
    for name,flag,hour,path in jobs:
        if not enabled(flag):continue
        s=read(path);jst=datetime.datetime.fromtimestamp(now,datetime.timezone(datetime.timedelta(hours=9)))
        due=jst.replace(hour=hour,minute=0,second=0,microsecond=0).timestamp();first=previous.get('first_seen',now)
        if not s and (now>=due and first<=due-3600 or now-first>25*3600):issues.append(name+' never completed')
        if s and not s.get('ok'):issues.append(name+' failed')
        if s and now-s.get('time',0)>36*3600:issues.append(name+' stale')
    old=previous.get('game',{});same=old.get('instance')==g.get('instance')
    if not deploying and same and g:
        elapsed=max(60,g.get('time',now)-old.get('time',now))
        for key,threshold in [('scheduler_errors',1),('verification_service_error',10),('rate_or_capacity_rejected',100),('http_5xx',integer('MONITOR_HTTP_5XX_THRESHOLD',10))]:
            delta=g.get('counters',{}).get(key,0)-old.get('counters',{}).get(key,0)
            if delta>=threshold*(elapsed/60 if key!='scheduler_errors' else 1):issues.append(key+' increased')
        if old.get('streams',0)>=100 and g.get('streams',0)<old['streams']/2 and not g.get('maintenance'):issues.append('SSE connections fell by more than 50%')
    prev=previous.get('host',{});total=sample.get('cpu_total',0)-prev.get('cpu_total',0)
    if prev.get('boot_id')==sample.get('boot_id') and prev.get('cpu_total') and total>0:
        if 100*(1-(sample.get('cpu_idle',0)-prev.get('cpu_idle',0))/total)>=integer('MONITOR_CPU_THRESHOLD',90,1,100):issues.append('host CPU high')
        if sample.get('oom_kill',0)>prev.get('oom_kill',0):issues.append('host OOM kill detected')
    if sample.get('memory_pct',0)>=integer('MONITOR_MEMORY_THRESHOLD',90,1,100):issues.append('host memory high')
    if sample.get('disk_pct',0)>=integer('MONITOR_DISK_THRESHOLD',85,1,100):issues.append('host disk high')
    if prev.get('disk_used') and sample.get('disk_used',0)-prev['disk_used']>=integer('MONITOR_DISK_GROWTH_MIB',2048,1,1048576)*1024**2:issues.append('host disk growth high')
    return sorted(issues),g


LABELS={'SSE capacity high':'SSE接続枠の逼迫','game heartbeat missing/stale':'ゲームの応答停止','disk capacity low':'ゲームのディスク残量不足','public game health unavailable':'公開サイトのヘルスチェック失敗','scheduler_errors increased':'進行処理エラー','verification_service_error increased':'認証サービスエラー増加','rate_or_capacity_rejected increased':'アクセス制限の急増','http_5xx increased':'アプリの5xxエラー増加','SSE connections fell by more than 50%':'SSE接続の急減','host CPU high':'CPU使用率上昇','host memory high':'メモリ使用率上昇','host disk high':'ディスク使用率上昇','host disk growth high':'ディスク使用量の急増','host OOM kill detected':'ホストでOOM Killを検知'}
for key,label in [('backup','ローカルバックアップ'),('dictionary','辞書更新'),('offsite','外部バックアップ')]:
    for suffix,meaning in [('failed','失敗'),('stale','遅延'),('never completed','未実施')]:LABELS[key+' '+suffix]=label+'：'+meaning


def notify(url,title,message,color):
    print(title+': '+message,flush=True)
    if not url:return True
    u=urlsplit(url)
    if u.scheme!='https' or u.hostname not in ('discord.com','discordapp.com') or u.username or u.password or not u.path.startswith('/api/webhooks/') or u.port not in (None,443):
        print('Invalid Discord webhook URL',file=sys.stderr);return False
    payload={'embeds':[{'title':'全人類しりとり｜'+title,'description':message[:3900],'color':color,'timestamp':datetime.datetime.now(datetime.timezone.utc).isoformat()}],'allowed_mentions':{'parse':[]}}
    req=urllib.request.Request(url,data=json.dumps(payload,ensure_ascii=False).encode(),headers={'Content-Type':'application/json','User-Agent':'ShiritoriMonitor/1.0'})
    try:
        with urllib.request.build_opener(NoRedirect()).open(req,timeout=10):pass
        return True
    except Exception:
        print('Webhook delivery failed',file=sys.stderr);return False


def main():
    p=argparse.ArgumentParser();p.add_argument('--data',type=pathlib.Path,default=pathlib.Path('data'));p.add_argument('--test',action='store_true');a=p.parse_args();url=os.getenv('MONITOR_DISCORD_WEBHOOK')
    if a.test:return 0 if url and notify(url,'テスト通知','Discord通知の接続試験です。',3447003) else 2
    if not enabled('MONITOR_ENABLED'):return 0
    data=a.data.resolve();state=pathlib.Path(os.getenv('MONITOR_STATE_FILE',str(data/'monitor.json')));previous=read(state);sample=host_sample(data)
    issues,g=check(data,previous,os.getenv('MONITOR_PUBLIC_URL') or os.getenv('PUBLIC_ORIGIN'),sample);old=previous.get('issues',[]);now=time.time();notified=previous.get('notified',0);since=previous.get('incident_since',now) if old else now
    restart=bool(g.get('instance') and previous.get('game',{}).get('instance')!=g['instance'] and not issues and enabled('MONITOR_NOTIFY_STARTUP'))
    due=bool(issues and (issues!=old or now-notified>=integer('MONITOR_NOTIFY_REPEAT_SECONDS',3600)))
    if due or (old and not issues and enabled('MONITOR_NOTIFY_RECOVERY')) or restart:
        duration=f'\n経過時間：約{int((now-since)/60)}分' if old else ''
        title='障害検知' if issues else '復旧確認' if old else '起動確認'
        message='\n'.join(LABELS.get(x,x) for x in issues)+duration if issues else '正常な動作を確認しました。'+duration
        if not notify(url,title,message,15158332 if issues else 3066993):return 2
        notified=now
    save(state,{'issues':issues,'game':g,'host':sample,'notified':notified,'first_seen':previous.get('first_seen',now),'incident_since':since})
    return 1 if issues else 0


if __name__=='__main__':os.umask(0o077);raise SystemExit(main())
