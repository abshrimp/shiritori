"""Bounded per-session quotas and independent IP limits."""
import os
import unittest
from unittest.mock import patch
from app.security import Security
from test_realtime import Realtime
from test_device_identity import DeviceHTTP, DESKTOP, PHONE


class SessionQuota(unittest.TestCase):
    def setUp(self):
        env=patch.dict(os.environ,{'ALLOW_UNVERIFIED_VOTES':'1','RATE_BUCKET_LIMIT':'8'},clear=True)
        env.start()
        self.addCleanup(env.stop)
        self.sec=Security()

    def test_attempt_counter_and_other_session(self):
        with patch('app.security.time.monotonic',return_value=100):
            for _ in range(30):
                self.assertTrue(self.sec.allow_session('a','search',30,attempt=7))
            self.assertFalse(self.sec.allow_session('a','search',30,attempt=7))
            self.assertTrue(self.sec.allow_session('b','search',30,attempt=7))
            self.assertTrue(self.sec.allow_session('a','search',30,attempt=8))

    def test_sliding_window(self):
        with patch('app.security.time.monotonic',return_value=100):
            for _ in range(20):
                self.assertTrue(self.sec.allow_session('a','history',20))
        with patch('app.security.time.monotonic',return_value=159.9):
            self.assertFalse(self.sec.allow_session('a','history',20))
            self.assertTrue(self.sec.allow_session('a','state',60))
        with patch('app.security.time.monotonic',return_value=160):
            self.assertTrue(self.sec.allow_session('a','history',20))

    def test_bounded_table_and_expiration(self):
        with patch('app.security.time.monotonic',return_value=10):
            for i in range(8):
                self.assertTrue(self.sec.allow_session(str(i),'state',1))
            self.assertFalse(self.sec.allow_session('new','state',1))
            self.assertFalse(self.sec.allow_session('0','state',1))
            self.assertEqual(len(self.sec.session_buckets),8)
            self.assertFalse(self.sec.buckets)
            self.assertFalse(self.sec.guest_buckets)
        with patch('app.security.time.monotonic',return_value=131):
            self.assertTrue(self.sec.allow_session('new','state',1))
            self.assertEqual(len(self.sec.session_buckets),1)


class SessionQuotaHTTP(unittest.IsolatedAsyncioTestCase):
    asyncSetUp=Realtime.asyncSetUp
    asyncTearDown=Realtime.asyncTearDown
    session=Realtime.session
    admit=DeviceHTTP.admit

    async def test_search_quota_uses_server_attempt_and_signed_session(self):
        a=self.session('192.0.2.1')
        b=self.session('192.0.2.1')
        await self.admit(a,DESKTOP,'a')
        await self.admit(b,PHONE,'b')
        # Isolate session quotas from the independently enforced IP/global limits.
        with patch.object(self.app.sec,'allow',return_value=True):
            for i in range(30):
                async with a.get(self.server.make_url('/api/search'),params={'q':'しし','attempt':1 if i%2 else 2}) as r:
                    self.assertEqual(r.status,200)
            async with a.get(self.server.make_url('/api/search'),params={'q':'しし','attempt':1}) as r:
                self.assertEqual(r.status,429)
            async with b.get(self.server.make_url('/api/search'),params={'q':'しし','attempt':1}) as r:
                self.assertEqual(r.status,200)
            # Renew admission while retaining the signed sid; quota must remain.
            await self.admit_again(a,DESKTOP,'renew')
            async with a.get(self.server.make_url('/api/search'),params={'q':'しし','attempt':1}) as r:
                self.assertEqual(r.status,429)
            for phase in ('results','vote'):
                await self.app.hub.run(lambda:self.game.db.execute('UPDATE state SET deadline=0'),priority=True)
                await self.app.hub.run(priority=True)
                self.assertEqual(self.app.hub.common['phase'],phase)
            async with a.get(self.server.make_url('/api/search'),params={'q':'しし','attempt':2}) as r:
                self.assertEqual(r.status,200)

    async def admit_again(self,session,signal,token):
        async with session.post(self.server.make_url('/api/admit'),headers={'X-Shiritori':'1'},json={'token':token,'fingerprint':signal}) as r:
            self.assertEqual(r.status,200,await r.text())

    async def test_guest_and_authenticated_ip_limits(self):
        a=self.session('192.0.2.2')
        with patch.object(self.app.sec,'allow',wraps=self.app.sec.allow) as allow:
            async with a.get(self.server.make_url('/api/state'),headers={'X-Shiritori-Device':'1'}) as r:
                self.assertEqual(r.status,200)
                self.assertTrue((await r.json())['admissionRequired'])
            allow.assert_any_call(('192.0.2.2','all'),120,10,guest=True)
            allow.assert_any_call(('192.0.2.2','/api/state'),15,1,guest=True)
            self.assertFalse(self.app.sec.session_buckets)
            await self.admit_again(a,DESKTOP,'a')
            async with a.get(self.server.make_url('/api/state')) as r:
                self.assertEqual(r.status,200)
            allow.assert_any_call(('192.0.2.2','/api/state'),15,2,guest=False)
            async with a.get(self.server.make_url('/api/history')) as r:
                self.assertEqual(r.status,200)
            allow.assert_any_call(('192.0.2.2','/api/history'),10,.5,guest=False)
