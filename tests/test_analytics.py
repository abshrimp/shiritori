import base64, gzip, hashlib, os, pathlib, re, sys, unittest
from unittest.mock import patch
sys.path.insert(0,str(pathlib.Path(__file__).resolve().parents[1]))
from app.analytics import configure_analytics
from app.realtime import App
ROOT=pathlib.Path(__file__).resolve().parents[1]

class Analytics(unittest.TestCase):
    def test_disabled(self):
        with patch.dict(os.environ,{'GA_MEASUREMENT_ID':''}):
            raw,on=configure_analytics((ROOT/'static/index.html').read_bytes())
        self.assertFalse(on);self.assertNotIn(b'googletagmanager.com',raw);self.assertNotIn(b'analytics-notice',raw)
    def test_enabled_and_invalid(self):
        with patch.dict(os.environ,{'GA_MEASUREMENT_ID':'G-TEST123456'}):
            raw,on=configure_analytics((ROOT/'static/index.html').read_bytes())
        self.assertTrue(on);self.assertIn(b'G-TEST123456',raw);self.assertNotIn(b'analytics-notice',raw);self.assertIn(b"localStorage.getItem(key)==='denied'?'denied':'granted'",raw);self.assertIn(b'vote_success',raw);self.assertIn(b'word_search',raw)
        with patch.dict(os.environ,{'GA_MEASUREMENT_ID':'G-<script>'}):
            with self.assertRaises(ValueError):configure_analytics(raw)
    def test_startup_csp_and_compression(self):
        from types import SimpleNamespace
        for measurement in ('','G-TEST123456'):
            with patch.dict(os.environ,{'GA_MEASUREMENT_ID':measurement}):
                app=App(SimpleNamespace(s=lambda: {"phase":"vote"}),SimpleNamespace())
            try:
                csp=app.headers['Content-Security-Policy'];self.assertEqual('googletagmanager.com' in csp,bool(measurement));self.assertEqual(gzip.decompress(app.compressed),app.html)
                for script in re.findall(rb'<script>(.*?)</script>',app.html,re.S):
                    self.assertIn('sha256-'+base64.b64encode(hashlib.sha256(script).digest()).decode(),csp)
                self.assertNotIn("script-src 'self' 'unsafe-inline'",csp)
            finally:app.hub.executor.shutdown()
