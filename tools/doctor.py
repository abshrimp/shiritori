"""Non-invasive public-route diagnostics. Does not print credentials or response bodies."""
import argparse, json, sys, pathlib, urllib.request, urllib.error
from urllib.parse import urlsplit
sys.path.insert(0,str(pathlib.Path(__file__).resolve().parents[1]))
from tools.monitor import NoRedirect


def get(url,limit=1024*1024):
    req=urllib.request.Request(url,headers={'User-Agent':'ShiritoriDoctor/1.0','Cache-Control':'no-cache','Accept-Encoding':'identity'})
    try:r=urllib.request.build_opener(NoRedirect()).open(req,timeout=10)
    except urllib.error.HTTPError as e:r=e
    with r:return r.status,r.headers,r.read(limit)


def run(origin,fetch=get):
    result={}
    for path in ('/','/healthz','/api/health','/api/state','/robots.txt','/sitemap.xml','/ogp.png','/privacy','/terms','/credits'):
        try:
            status,headers,body=fetch(origin+path)
            ok=status==(404 if path=='/api/health' else 200)
            if path in ('/healthz','/api/state'):
                ok=ok and 'no-store' in headers.get('Cache-Control','').lower() and headers.get('CF-Cache-Status','').upper() not in ('HIT','STALE','UPDATING','REVALIDATED')
            if path=='/healthz':ok=ok and json.loads(body)=={'ok':True}
            if path=='/api/state':ok=ok and json.loads(body).get('admissionRequired') is True
            if path=='/':ok=ok and ('<link rel="canonical" href="'+origin+'/">').encode() in body
            if path=='/sitemap.xml':ok=ok and (origin+'/').encode() in body
            if path=='/ogp.png':ok=ok and body.startswith(b'\x89PNG\r\n\x1a\n')
            result[path]={'ok':bool(ok),'status':status}
        except Exception:result[path]={'ok':False,'status':None}
    return result

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('origin');a=p.parse_args();origin=a.origin.rstrip('/');u=urlsplit(origin)
    if u.scheme!='https' or not u.hostname or u.username or u.password or u.path or u.query or u.fragment:p.error('Specify a public HTTPS origin only')
    report=run(origin);print(json.dumps(report,ensure_ascii=False,indent=2));sys.exit(0 if all(v['ok'] for v in report.values()) else 1)
