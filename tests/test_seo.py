import json, os, pathlib, re, sys, unittest, xml.etree.ElementTree as ET
from types import SimpleNamespace
from unittest.mock import patch
sys.path.insert(0,str(pathlib.Path(__file__).resolve().parents[1]))
from app.seo import SEO
from app.security import Security
import test_realtime
ROOT=pathlib.Path(__file__).resolve().parents[1]

class Metadata(unittest.TestCase):
    def test_configured_origin_and_structure(self):
        for origin in ('https://shirito.li','https://other.example.org'):
            with patch.dict(os.environ,{'SEO_INDEXABLE':'auto','GOOGLE_SITE_VERIFICATION':'test_ABC-123'},clear=True):
                seo=SEO(SimpleNamespace(origin=origin,dev=False)); body=seo.render((ROOT/'static/index.html').read_bytes()).decode(); resources=seo.resources(ROOT/'static')
                self.assertIn(f'rel="canonical" href="{origin}/"',body);self.assertIn(f'content="{origin}/ogp.png"',body);self.assertIn('test_ABC-123',body);self.assertIn('index,follow,max-image-preview:large',body);self.assertEqual(body.count('<h1 '),1)
                graph=json.loads(re.search(r'<script type="application/ld\+json">(.*?)</script>',body).group(1))['@graph'];self.assertEqual(graph[0]['url'],origin+'/');self.assertEqual(graph[1]['image'],origin+'/ogp.png')
                self.assertIn(f'Sitemap: {origin}/sitemap.xml',resources['/robots.txt'][0].decode());root=ET.fromstring(resources['/sitemap.xml'][0]);self.assertEqual(list(root)[0][0].text,origin+'/');self.assertEqual([x[0].text for x in root],[origin+p for p in ('/','/privacy','/terms','/credits')])
                for path in resources:self.assertIn(f'location = {path} ',(ROOT/'deploy/nginx.conf').read_text())
    def test_approved_copy(self):
        title='全人類しりとり｜みんなでつなぐオンラインしりとり'
        description='全人類で、ひとつのしりとりをつなごう。30秒ごとにみんなの投票で次の言葉が決まる、24時間開催のオンラインしりとりゲーム。登録不要・無料で、いつでも誰でも参加できます。'
        with patch.dict(os.environ,{},clear=True):
            seo=SEO(SimpleNamespace(origin='https://shirito.li',dev=False))
            body=seo.render((ROOT/'static/index.html').read_bytes()).decode()
            self.assertIn(f'<title>{title}</title>',body)
            for attribute,key in [('name','description'),('property','og:description'),('name','twitter:description')]:
                self.assertIn(f'<meta {attribute}="{key}" content="{description}">',body)
            graph=json.loads(re.search(r'<script type="application/ld\+json">(.*?)</script>',body).group(1))['@graph']
            self.assertEqual(graph[1]['description'],description)
            resources=seo.resources(ROOT/'static')
            self.assertEqual(json.loads(resources['/manifest.json'][0])['description'],description)
            for path,keyword in [('/privacy','Cookie'),('/terms','禁止事項'),('/credits','JMdict')]:
                raw=resources[path][0].decode()
                desc=re.search(r'<meta name="description" content="([^"]+)">',raw).group(1)
                self.assertIn(keyword,desc)
                self.assertNotEqual(desc,re.search(r'<title>(.*?)</title>',raw).group(1))
    def test_staging_and_invalid_config(self):
        with patch.dict(os.environ,{'SEO_INDEXABLE':'0'},clear=True):
            seo=SEO(SimpleNamespace(origin='https://staging.example.org',dev=False));self.assertIn('noindex,follow',seo.head());self.assertNotIn('Sitemap:',seo.resources(ROOT/'static')['/robots.txt'][0].decode())
        for bad in ('https://example.org/path','https://example.org?x=1','https://a@b.example','https://example.org/\n','https://a.example:99999','https://a.example\"'):
            with patch.dict(os.environ,{},clear=True):
                with self.assertRaises(ValueError):SEO(SimpleNamespace(origin=bad,dev=False))
        with patch.dict(os.environ,{'SEO_INDEXABLE':'1'},clear=True):
            with self.assertRaises(ValueError):SEO(SimpleNamespace(origin='',dev=True))
    def test_host_derivation(self):
        with patch.dict(os.environ,{'PUBLIC_ORIGIN':'https://shirito.li','TURNSTILE_SITE_KEY':'test','TURNSTILE_SECRET_KEY':'test'},clear=True):
            self.assertEqual(Security().hostname,'shirito.li')
    def test_manifest(self):
        with patch.dict(os.environ,{},clear=True):
            resources=SEO(SimpleNamespace()).resources(ROOT/'static'); manifest=json.loads(resources['/manifest.json'][0]);self.assertEqual(manifest['start_url'],'/')
            self.assertEqual(manifest['theme_color'],'#4058d6');self.assertEqual(manifest['background_color'],'#4058d6')
            for icon in manifest['icons']:self.assertIn(icon['src'],resources)

class PublicHTTP(unittest.IsolatedAsyncioTestCase):
    asyncSetUp=test_realtime.Realtime.asyncSetUp
    asyncTearDown=test_realtime.Realtime.asyncTearDown
    session=test_realtime.Realtime.session
    async def test_public_resources_and_cache(self):
        s=self.session('192.0.2.15')
        for path in self.app.public_resources:
            async with s.get(self.server.make_url(path)) as r:
                self.assertEqual(r.status,200,path);data=await r.read();self.assertTrue(data);self.assertNotIn('Set-Cookie',r.headers);etag=r.headers['ETag']
            async with s.head(self.server.make_url(path)) as r:self.assertEqual(r.status,200);self.assertEqual(await r.read(),b'');self.assertEqual(int(r.headers['Content-Length']),len(data))
            async with s.get(self.server.make_url(path),headers={'If-None-Match':etag}) as r:self.assertEqual(r.status,304)
        async with s.get(self.server.make_url('/?utm_source=test')) as r:self.assertEqual(r.headers['X-Robots-Tag'],'noindex');self.assertNotIn('Set-Cookie',r.headers)
        async with s.get(self.server.make_url('/not-found')) as r:self.assertEqual(r.status,404)
        async with s.post(self.server.make_url('/ogp.png')) as r:self.assertNotEqual(r.status,200)
        self.app.sec.dev=False
        async with s.get(self.server.make_url('/ogp.png')) as r:self.assertEqual(r.status,200)
        async with s.get(self.server.make_url('/api/search?q=し&attempt=1')) as r:self.assertEqual(r.status,403)
