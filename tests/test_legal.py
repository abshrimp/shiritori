import os, pathlib, re, base64, hashlib, unittest
from types import SimpleNamespace
from unittest.mock import patch
from app.seo import SEO, LEGAL
from app.analytics import configure_analytics
import test_realtime
ROOT=pathlib.Path(__file__).resolve().parents[1]
class LegalDocuments(unittest.TestCase):
    def test_shared_content_and_optional_analytics(self):
        for ga in ('','G-TEST123456'):
            with patch.dict(os.environ,{'GA_MEASUREMENT_ID':ga,'LEGAL_EFFECTIVE_DATE':'2026-12-05'},clear=True):
                seo=SEO(SimpleNamespace(origin='https://example.org',dev=False))
                resources=seo.resources(ROOT/'static');home,_=configure_analytics(seo.render((ROOT/'static/index.html').read_bytes()))
                for path in LEGAL:
                    raw,kind,_,_=resources[path];self.assertEqual(kind,'text/html');self.assertIn(f'https://example.org{path}'.encode(),raw);self.assertNotIn(b'<!-- LEGAL_',raw)
                    self.assertIn(f'href="{path}"'.encode(),home)
                privacy=resources['/privacy'][0];terms=resources['/terms'][0]
                for raw in (privacy,terms,home):self.assertIn('2026年12月5日'.encode(),raw);self.assertNotIn('暫定文面'.encode(),raw)
                self.assertEqual(b'data-analytics-choice' in privacy,bool(ga));self.assertNotIn(b'googletagmanager.com',terms)
                for script in re.findall(rb'<script>(.*?)</script>',privacy,re.S):self.assertIn(script,re.findall(rb'<script>(.*?)</script>',home,re.S))
    def test_simplified_footer_and_credits_location(self):
        with patch.dict(os.environ,{'GA_MEASUREMENT_ID':'G-TEST123456'},clear=True):
            seo=SEO(SimpleNamespace(origin='https://example.org',dev=False))
            home,_=configure_analytics(seo.render((ROOT/'static/index.html').read_bytes()))
            footer=re.search(rb'<footer class="site-footer">(.*?)</footer>',home,re.S).group(1)
            privacy=seo.resources(ROOT/'static')['/privacy'][0]
            self.assertNotIn(b'/credits',footer)
            self.assertNotIn('みんなで、ひとつのしりとり。30秒ごとに'.encode(),footer)
            self.assertIn('<span class="logo" aria-hidden="true">し</span>'.encode(),home)
            self.assertNotIn('サービス改善のため、アクセス解析にご協力ください。'.encode(),home)
            self.assertIn(b'href="/credits"',privacy)
            self.assertIn('拒否されるまで'.encode(),privacy)
            self.assertIn(b'data-analytics-choice="denied"',privacy)
            self.assertIn(b'data-analytics-choice="granted"',privacy)
    def test_invalid_date(self):
        for date in ('2026-02-30','20261205','<script>'):
            with patch.dict(os.environ,{'LEGAL_EFFECTIVE_DATE':date},clear=True):
                with self.assertRaises(ValueError):SEO(SimpleNamespace())
class LegalHTTP(unittest.IsolatedAsyncioTestCase):
    asyncSetUp=test_realtime.Realtime.asyncSetUp
    asyncTearDown=test_realtime.Realtime.asyncTearDown
    session=test_realtime.Realtime.session
    async def test_public_and_staging(self):
        s=self.session('192.0.2.80');self.app.sec.dev=False
        for path in LEGAL:
            async with s.get(self.server.make_url(path)) as r:
                self.assertEqual(r.status,200);self.assertEqual(r.charset,'utf-8');self.assertEqual(r.headers['X-Robots-Tag'],'noindex');self.assertEqual(r.headers['Cache-Control'],'no-store');self.assertNotIn('Set-Cookie',r.headers);self.assertIn('<h1>',await r.text())
            async with s.post(self.server.make_url(path)) as r:self.assertNotEqual(r.status,200)
