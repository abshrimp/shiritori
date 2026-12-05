import asyncio, json, unittest
from app.security import canonical_device_signal, device_group, digest
import test_realtime

DESKTOP={'language':'ja-JP','timezone':'Asia/Tokyo','platform':'MacIntel','screenWidth':1440,'screenHeight':900,'pixelRatio':2,'touchPoints':0}
PHONE={**DESKTOP,'platform':'iPhone','screenWidth':402,'screenHeight':874,'pixelRatio':3,'touchPoints':5}

class DeviceSignals(unittest.TestCase):
    def test_normalization(self):
        self.assertEqual(canonical_device_signal(DESKTOP),canonical_device_signal({**DESKTOP,'screenWidth':900,'screenHeight':1440,'pixelRatio':2.01}))
        self.assertNotEqual(canonical_device_signal(DESKTOP),canonical_device_signal(PHONE))
        for change in ({'pixelRatio':float('nan')},{'screenWidth':True},{'touchPoints':33},{'language':''},{'timezone':None}):
            with self.assertRaises(ValueError):canonical_device_signal({**DESKTOP,**change})
        with self.assertRaises(ValueError):canonical_device_signal(None)

class DeviceHTTP(unittest.IsolatedAsyncioTestCase):
    asyncSetUp=test_realtime.Realtime.asyncSetUp
    asyncTearDown=test_realtime.Realtime.asyncTearDown
    session=test_realtime.Realtime.session
    stream=test_realtime.Realtime.stream
    vote=test_realtime.Realtime.vote

    async def admit(self,session,signal,token):
        async with session.get(self.server.make_url('/api/state'),headers={'X-Shiritori-Device':'1'}) as r:
            self.assertTrue((await r.json())['admissionRequired'])
        async with session.post(self.server.make_url('/api/admit'),headers={'X-Shiritori':'1'},json={'token':token,'fingerprint':signal}) as r:
            self.assertEqual(r.status,200,await r.text())
            self.assertNotIn(signal['platform'],r.cookies['admission'].value)

    async def test_guest_preview_is_public_and_does_not_register_presence(self):
        a=self.session('192.0.2.10');b=self.session('192.0.2.11')
        await self.admit(a,DESKTOP,'preview-vote')
        self.assertEqual((await self.vote(a))[0],200)
        h=self.app.hub
        before=(h.count(),dict(h.fallback),len(h.streams))
        async with b.get(self.server.make_url('/api/state'),headers={'X-Shiritori-Device':'1'}) as r:
            self.assertEqual(r.status,200)
            self.assertEqual(r.headers['Cache-Control'],'no-store')
            data=await r.json()
            self.assertTrue(data['admissionRequired'])
            preview=data['preview']
            for key in ('phase','round','attempt','letter','deadline','history','result'):
                self.assertEqual(preview[key],h.common[key])
            self.assertIsNone(preview['voted'])
            self.assertIsNone(preview['personal'])
            self.assertFalse(preview['ipBlocked'])
            self.assertEqual(preview['participants'],before[0])
        self.assertEqual((h.count(),dict(h.fallback),len(h.streams)),before)
        for path in ('/api/events','/api/search?q=し&attempt=1','/api/history?before=0'):
            async with b.get(self.server.make_url(path),headers={'X-Shiritori-Device':'1'}) as r:
                self.assertEqual(r.status,403)
        async with b.post(self.server.make_url('/api/vote'),headers={'X-Shiritori':'1','X-Shiritori-Device':'1'},json={'attempt':1,'id':'j:2'}) as r:
            self.assertEqual(r.status,403)

    async def test_shared_network_and_cookie_reset(self):
        a=self.session('192.0.2.1');b=self.session('192.0.2.1');c=self.session('192.0.2.1');d=self.session('192.0.2.2')
        await self.admit(a,DESKTOP,'a')
        await self.admit(b,PHONE,'b')
        await self.admit(c,DESKTOP,'c')
        await self.admit(d,DESKTOP,'d')
        ra,sa=await self.stream(a)
        rb,sb=await self.stream(b)
        rc,sc=await self.stream(c)
        rd,sd=await self.stream(d)
        self.assertEqual(sb['participants'],2)
        self.assertEqual(sc['participants'],2)
        self.assertEqual(sd['participants'],3)
        self.assertEqual((await self.vote(a))[0],200)
        self.assertEqual((await self.vote(a))[0],400)
        self.assertEqual((await self.vote(c))[0],400)
        async with c.get(self.server.make_url('/api/state')) as r:
            state=await r.json();self.assertTrue(state['ipBlocked']);self.assertIsNone(state['voted'])
        self.assertEqual((await self.vote(b,'j:2'))[0],200)
        self.assertEqual((await self.vote(d,'j:1'))[0],200)
        keys=[r[0] for r in self.game.db.execute('SELECT ip_hash FROM ip_votes')]
        self.assertEqual(len(keys),3)
        self.assertTrue(all(len(k)==64 for k in keys))
        # Hub.run advances before the supplied operation, not afterwards.
        # Advance each forced boundary explicitly on the serialized executor.
        for phase in ('results','vote'):
            await self.app.hub.run(lambda:self.game.db.execute('UPDATE state SET deadline=0'),priority=True)
            await self.app.hub.run(priority=True)
            self.assertEqual(self.app.hub.common['phase'],phase)
        self.assertEqual(self.app.hub.common['attempt'],2)
        self.assertEqual(self.game.db.execute('SELECT count(*) FROM ip_votes').fetchone()[0],0)

    async def test_legacy_round_keys_and_missing_signal(self):
        a=self.session('192.0.2.3')
        async with a.post(self.server.make_url('/api/admit'),headers={'X-Shiritori':'1'},json={'token':'no-signal'}) as r:self.assertEqual(r.status,400)
        await self.admit(a,DESKTOP,'valid')
        self.game.db.execute('INSERT INTO ip_votes VALUES(?,?)',(1,self.game.ip_key(1,'192.0.2.3')))
        signal=digest(self.game.secret,'device-signal',canonical_device_signal(DESKTOP))
        self.assertTrue(self.game.ip_voted(1,device_group('192.0.2.3',signal)))
