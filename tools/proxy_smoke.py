"""Local nginx smoke test, only loopback. Requires nginx installed on the test machine.
Adapts the private Compose IPs to loopback for the test; does not test Docker NAT.
"""
import os, pathlib, socket, subprocess, sys, tempfile, time, urllib.request, urllib.error
ROOT=pathlib.Path(__file__).resolve().parents[1]
def port():
    with socket.socket() as s:s.bind(('127.0.0.1',0));return s.getsockname()[1]
def request(p,path,ip=None):
    headers={'CF-Connecting-IP':ip} if ip else {}
    try:
        with urllib.request.urlopen(urllib.request.Request(f'http://127.0.0.1:{p}{path}',headers=headers),timeout=4) as r:return r.status,r.read()
    except urllib.error.HTTPError as e:return e.code,e.read()
def ready(p,path,expected,ip=None):
    for _ in range(100):
        try:
            if request(p,path,ip)[0]==expected:return
        except OSError:pass
        time.sleep(.05)
    raise RuntimeError('service did not become ready')
if __name__=='__main__':
    with tempfile.TemporaryDirectory() as d:
        d=pathlib.Path(d);app_port=port();edge_port=port();env=dict(os.environ,ALLOW_UNVERIFIED_VOTES='1',SECURE_COOKIE='0',NICO_AUTO_UPDATE='0',HOST='127.0.0.1',PORT=str(app_port),STATE_DB=str(d/'state.db'),DICTIONARY_DB=str(ROOT/'data/dictionary.sqlite3'),TRUSTED_PROXY_CIDRS='127.0.0.1/32',TURNSTILE_SITE_KEY='',TURNSTILE_SECRET_KEY='',TURNSTILE_HOSTNAME='',PUBLIC_ORIGIN='',ALLOWED_HOSTS='')
        config=(ROOT/'deploy/nginx.conf').read_text().replace('172.30.79.1','127.0.0.1').replace('172.30.79.3:8000',f'127.0.0.1:{app_port}').replace('listen 8080;',f'listen 127.0.0.1:{edge_port};').replace('/tmp/nginx.pid',str(d/'nginx.pid')).replace('/tmp/client_body',str(d/'client_body')).replace('/tmp/proxy',str(d/'proxy'))
        conf=d/'nginx.conf';conf.write_text(config);log=open(d/'log','wb');app=subprocess.Popen([sys.executable,'-m','app'],cwd=ROOT,env=env,stdout=log,stderr=log);edge=None
        try:
            ready(app_port,'/api/health',200);edge=subprocess.Popen(['nginx','-c',str(conf),'-g','daemon off;'],stdout=log,stderr=log);ready(edge_port,'/',403)
            assert request(edge_port,'/', '192.0.2.1')[0]==200
            assert request(edge_port,'/api/health','192.0.2.1')[0]==404
            assert request(edge_port,'/unknown','192.0.2.1')[0]==404
            assert request(edge_port,'/api/state','192.0.2.1, 192.0.2.2')[0]==400
            assert request(edge_port,'/api/state','not-an-ip')[0]==403
            # Valid visitor IP must be different from the trusted loopback; a state request may coincide with a deadline.
            for _ in range(30):
                status,_=request(edge_port,'/api/state','192.0.2.5')
                if status==200:break
                time.sleep(.15)
            assert status==200,status
            print('nginx loopback smoke: allowed route, missing/invalid header, health/unknown routes, and state forwarding passed')
        except BaseException:
            print((d/'log').read_text(errors='replace'));raise
        finally:
            for proc in (edge,app):
                if proc:
                    proc.terminate()
                    try:proc.wait(5)
                    except subprocess.TimeoutExpired:proc.kill();proc.wait()
            log.close()
