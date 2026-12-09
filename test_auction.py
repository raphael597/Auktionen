import os, tempfile, unittest, base64, io, uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from unittest.mock import patch
from PIL import Image
from fastapi import HTTPException
from fastapi.testclient import TestClient
TMP=tempfile.TemporaryDirectory()
os.environ.update(DATA_DIR=TMP.name,ADMIN_PASSWORD='test-only-password-1234567',PUBLIC_URL='https://auction.example.org')
from app import STAFF_COOKIE, STAFF_SESSION_SECONDS, accept_bid, app, db, public_location
class AuctionTests(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(app, base_url='https://auction.example.org')
        self.admin = TestClient(app, base_url='https://auction.example.org')
        self.headers = {'X-Auction-Request': '1'}
        login = self.admin.post('/api/admin/login', headers=self.headers, json={'password': os.environ['ADMIN_PASSWORD']})
        self.assertEqual(login.status_code, 200, login.text)
        b=io.BytesIO(); Image.new('RGB',(16,16),'green').save(b,'PNG')
        response=self.post('/api/admin/tree',{'title':'Testbaum','description':'Test','start':'10,00','photo':'data:image/png;base64,'+base64.b64encode(b.getvalue()).decode()},True)
        self.assertEqual(response.status_code,200,response.text); self.id=response.json()['id']
    def post(self, path, p, admin=False):
        client = self.admin if admin else self.client
        return client.post(path, json=p, headers=self.headers)
    def payload(self,v='10',consent=True): return {'name':'Test Bieter','phone':'+4912345678','amount':v,'consent':consent,'request_id':str(uuid.uuid4())}
    def test_auth_and_photo(self):
        sign_in = self.client.get('/admin')
        self.assertEqual(sign_in.status_code, 200)
        self.assertIn('staff-signin', sign_in.text)
        self.assertNotIn('WWW-Authenticate', sign_in.headers)
        self.assertNotIn('staff-signin', self.admin.get('/admin').text)
        self.assertEqual(self.client.get('/anzeige').status_code, 200)
        self.assertEqual(self.client.get('/api/admin').status_code,401)
        self.assertEqual(self.client.get('/api/admin/export').status_code,401)
        self.assertEqual(self.post('/api/admin/pause',{'paused':True}).status_code,401)
        self.assertEqual(self.client.get('/photo/'+str(self.id)).headers['content-type'],'image/jpeg')
        self.assertEqual(self.admin.get('/qr/'+str(self.id)).headers['content-type'],'image/png')

    def test_staff_session_expires_and_logout_revokes_it(self):
        instant = 1_900_000_000
        with patch('app.time.time', return_value=instant):
            login = self.post('/api/admin/login', {'password': os.environ['ADMIN_PASSWORD']})
            self.assertEqual(login.status_code, 200)
            cookie = login.headers['set-cookie']
            for flag in ('HttpOnly', 'Secure', 'SameSite=lax', f'Max-Age={STAFF_SESSION_SECONDS}'):
                self.assertIn(flag, cookie)
            session = { 'Cookie': f'{STAFF_COOKIE}={self.client.cookies[STAFF_COOKIE]}' }
            self.assertEqual(self.client.get('/api/admin', headers=session).status_code, 200)
            self.assertEqual(self.post('/api/admin/logout', {}).status_code, 200)
            self.assertEqual(self.client.get('/api/admin', headers=session).status_code, 401)
            self.assertEqual(self.post('/api/admin/login', {'password': os.environ['ADMIN_PASSWORD']}).status_code, 200)
            self.assertEqual(self.client.get('/api/admin').status_code, 200)
        with patch('app.time.time', return_value=instant + STAFF_SESSION_SECONDS):
            self.assertEqual(self.client.get('/api/admin').status_code, 401)

    def test_failed_staff_logins_are_limited_without_granting_admin_access(self):
        with patch('app.time.time', return_value=1_900_000_120):
            for _ in range(10):
                rejected = self.post('/api/admin/login', {'password': 'falsches-passwort'})
                self.assertEqual(rejected.status_code, 401)
                self.assertNotIn('set-cookie', rejected.headers)
            self.assertEqual(self.post('/api/admin/login', {'password': 'falsches-passwort'}).status_code, 429)
            self.assertEqual(self.client.get('/api/admin').status_code, 401)
            self.assertEqual(self.post('/api/admin/login', {'password': os.environ['ADMIN_PASSWORD']}).status_code, 200)

    def test_refused_bid_still_counts_towards_the_online_rate_limit(self):
        client = str(uuid.uuid4())
        with patch.dict(os.environ, {'BIDS_PER_IP_MINUTE': '1'}):
            with self.assertRaises(HTTPException) as refused:
                accept_bid(self.id, self.payload('9'), 'online', client)
            self.assertEqual(refused.exception.status_code, 409)
            with self.assertRaises(HTTPException) as limited:
                accept_bid(self.id, self.payload('10'), 'online', client)
            self.assertEqual(limited.exception.status_code, 429)
    def test_binding_and_race(self):
        path=f'/api/bid/{self.id}'
        self.assertEqual(self.post(path,self.payload(consent=False)).status_code,400)
        self.assertEqual(self.post(path,self.payload('9')).status_code,409)
        with ThreadPoolExecutor(max_workers=8) as pool:
            results=list(pool.map(lambda _:self.post(path,self.payload()).status_code,range(8)))
        self.assertEqual(results.count(200),1); self.assertEqual(results.count(409),7)
        p=self.payload('11'); first=self.post(path,p); second=self.post(path,p)
        self.assertEqual(first.json(),second.json()); self.assertEqual(first.status_code,200)
        public=self.client.get('/api/trees').text
        self.assertNotIn('Test Bieter',public); self.assertNotIn('+4912345678',public)
    def test_close_correction_and_export(self):
        path=f'/api/admin/bid/{self.id}'; first=self.post(path,self.payload('10'),True).json(); second=self.post(path,self.payload('15'),True).json()
        close=f'/api/admin/status/{self.id}'
        self.assertEqual(self.post(close,{'action':'closed','expected_winner':first['id']},True).status_code,409)
        void=f"/api/admin/void/{second['id']}"
        self.assertEqual(self.post(void,{'reason':'Tippfehler','replacement':self.payload('13')},True).status_code,200)
        t=next(t for t in self.admin.get('/api/admin').json()['trees'] if t['id']==self.id)
        self.assertEqual(t['highest'],1300); self.assertEqual(len(t['bids']),3)
        self.assertEqual(self.post(close,{'action':'closed','expected_winner':t['winner']['id']},True).status_code,200)
        self.assertEqual(self.post(f'/api/bid/{self.id}',self.payload('20')).status_code,409)
        self.assertIn('13,00',self.admin.get('/api/admin/export').text)
    def test_pause_and_csrf(self):
        self.assertEqual(self.client.post(f'/api/bid/{self.id}',json=self.payload()).status_code,403)
        self.assertEqual(self.client.post(f'/api/bid/{self.id}',json=self.payload(),headers={**self.headers,'Origin':'https://evil.example'}).status_code,403)
        self.assertEqual(self.post('/api/admin/pause',{'paused':True},True).status_code,200)
        try:
            self.assertEqual(self.post(f'/api/bid/{self.id}',self.payload()).status_code,409)
            self.assertEqual(self.post(f'/api/admin/bid/{self.id}',self.payload(),True).status_code,200)
        finally:self.post('/api/admin/pause',{'paused':False},True)

    def test_gallery_preserves_legacy_photo_and_supports_cover_changes(self):
        def image(color):
            output = io.BytesIO()
            Image.new('RGB', (32, 32), color).save(output, 'PNG')
            return 'data:image/png;base64,' + base64.b64encode(output.getvalue()).decode()

        payload = {'id': self.id, 'title': 'Galerie', 'start': '10'}
        photo_path = f'/photo/{self.id}'
        old_photo = self.client.get(photo_path).content
        response = self.post('/api/admin/tree', {
            **payload, 'previous_gallery': [0], 'gallery': [image('red'), 0, image('blue')],
        }, True)
        self.assertEqual(response.status_code, 200, response.text)
        catalog = self.client.get('/api/trees').json()['trees']
        photos = next(lot['photos'] for lot in catalog if lot['id'] == self.id)
        self.assertEqual(len(photos), 3)
        self.assertEqual(self.client.get(f'{photo_path}/{photos[1]}').content, old_photo)
        self.assertEqual(self.client.get(photo_path).content, self.client.get(f'{photo_path}/{photos[0]}').content)

        changed = self.post('/api/admin/tree', {
            **payload, 'previous_gallery': photos, 'gallery': [photos[1], photos[0]],
        }, True)
        self.assertEqual(changed.status_code, 200, changed.text)
        self.assertEqual(self.client.get(photo_path).content, old_photo)
        self.assertEqual(self.client.get(f'{photo_path}/{photos[2]}').status_code, 404)
        stale = self.post('/api/admin/tree', {
            **payload, 'previous_gallery': photos, 'gallery': [],
        }, True)
        self.assertEqual(stale.status_code, 409)
        self.assertEqual(self.client.get(photo_path).content, old_photo)

    def test_demo_accepts_bids_only_after_publication(self):
        self.assertEqual(self.post('/api/admin/demo', {}).status_code, 401)
        first = self.post('/api/admin/demo', {}, True)
        second = self.post('/api/admin/demo', {}, True)
        self.assertEqual(first.status_code, 200, first.text)
        self.assertEqual(second.json(), first.json())
        demo_id = first.json()['id']

        catalog = self.client.get('/api/trees').json()['trees']
        self.assertNotIn(demo_id, [lot['id'] for lot in catalog])
        available = self.client.get('/api/trees?include_demo=true').json()['trees']
        demo = next(lot for lot in available if lot['id'] == demo_id)
        self.assertEqual(demo['status'], 'demo')
        self.assertEqual(demo['start'], 3000)
        self.assertEqual(len(demo['photos']), 3)
        for photo_id in demo['photos']:
            photo = self.client.get(f'/photo/{demo_id}/{photo_id}')
            self.assertEqual(photo.headers['content-type'], 'image/jpeg')
            self.assertGreater(len(photo.content), 1000)
        self.assertEqual(self.post(f'/api/bid/{demo_id}', self.payload('30')).status_code, 409)
        self.assertEqual(self.post(f'/api/admin/bid/{demo_id}', self.payload('30'), True).status_code, 409)
        status_path = f'/api/admin/status/{demo_id}'
        self.assertEqual(self.post(status_path, {'action': 'open'}, True).status_code, 409)
        self.assertEqual(self.post(status_path, {'action': 'publish'}).status_code, 401)
        try:
            self.assertEqual(self.post('/api/admin/pause', {'paused': True}, True).status_code, 200)
            self.assertEqual(self.post(status_path, {'action': 'publish'}, True).status_code, 200)
            catalog = self.client.get('/api/trees').json()['trees']
            live = next(lot for lot in catalog if lot['id'] == demo_id)
            self.assertEqual(live['status'], 'open')
            self.assertEqual(live['description'], demo['description'])
            self.assertEqual(live['start'], demo['start'])
            self.assertEqual(live['photos'], demo['photos'])
            self.assertEqual(self.post(f'/api/bid/{demo_id}', self.payload('30')).status_code, 409)
        finally:
            self.post('/api/admin/pause', {'paused': False}, True)
        self.assertEqual(self.post(f'/api/bid/{demo_id}', self.payload('30')).status_code, 200)
        self.assertEqual(self.post(status_path, {'action': 'publish'}, True).status_code, 409)
        admin = self.admin.get('/api/admin').json()
        self.assertEqual(len([event for event in admin['audit'] if event['action'] == 'Demo-Los veröffentlicht']), 1)

    def test_coolify_domain_changes_replace_stale_public_url(self):
        primary, allowed = public_location(
            'https://alt.example.org', 'neu.example.org,zweit.example.org',
            'https://neu.example.org:8000, https://zweit.example.org',
        )
        self.assertEqual(primary, 'https://neu.example.org')
        self.assertEqual(allowed, {'https://neu.example.org', 'https://zweit.example.org'})
        primary, _ = public_location(
            'https://zweit.example.org/', 'https://neu.example.org,https://zweit.example.org', 'neu.example.org',
        )
        self.assertEqual(primary, 'https://zweit.example.org')
        self.assertEqual(public_location('http://127.0.0.1:8000', '', '')[0], 'http://127.0.0.1:8000')

    def test_deadline_closes_all_lots_and_preserves_winners(self):
        second = self.post('/api/admin/tree', {'title': 'Zweites Los', 'start': '10'}, True).json()['id']
        empty = self.post('/api/admin/tree', {'title': 'Ohne Gebot', 'start': '10'}, True).json()['id']
        demo_id = self.post('/api/admin/demo', {}, True).json()['id']
        deadline_path = '/api/admin/deadline'
        schedule = {'date': '2026-12-09', 'time': '18:30'}
        first_bid = {**self.payload('10'), 'name': 'Unterlegen'}
        highest = {**self.payload('21'), 'name': 'Gewinner Eins'}
        analog = {**self.payload('15'), 'name': 'Gewinner Zwei'}

        with patch('app.utc_now', return_value=datetime(2026, 12, 9, 17, tzinfo=timezone.utc)) as clock:
            try:
                self.assertEqual(self.post(deadline_path, schedule).status_code, 401)
                self.assertEqual(self.post(deadline_path, {'date': '2027-03-28', 'time': '02:30'}, True).status_code, 400)
                self.assertEqual(self.post(deadline_path, {**schedule, 'time': '18:50'}, True).status_code, 200)
                response = self.post(deadline_path, schedule, True)
                self.assertEqual(response.json(), {'closes_at': '2026-12-09T17:30:00+00:00'})
                self.assertEqual(self.post(f'/api/admin/status/{empty}', {'action': 'closed', 'expected_winner': None}, True).status_code, 409)

                self.assertEqual(self.post(f'/api/bid/{self.id}', first_bid).status_code, 200)
                clock.return_value = datetime(2026, 12, 9, 17, 29, 59, tzinfo=timezone.utc)
                accepted = self.post(f'/api/bid/{self.id}', highest)
                self.assertEqual(accepted.status_code, 200)
                self.assertEqual(self.post(f'/api/admin/bid/{second}', analog, True).status_code, 200)

                clock.return_value = datetime(2026, 12, 9, 17, 30, tzinfo=timezone.utc)
                self.assertEqual(self.post(f'/api/bid/{self.id}', self.payload('30')).status_code, 409)
                self.assertEqual(self.post(f'/api/admin/bid/{second}', self.payload('30'), True).status_code, 409)
                self.assertEqual(self.post(f'/api/bid/{self.id}', highest).json(), accepted.json())
                self.assertEqual(self.post(deadline_path, {**schedule, 'time': '18:50'}, True).status_code, 409)
                self.assertEqual(self.post(f'/api/admin/void/{accepted.json()["id"]}', {'reason': 'Test'}, True).status_code, 409)

                view = self.admin.get('/api/admin').json()
                self.assertEqual(view['closed_at'], view['closes_at'])
                lots = {lot['id']: lot for lot in view['trees']}
                self.assertEqual([lots[item]['status'] for item in (self.id, second, empty)], ['closed'] * 3)
                self.assertEqual(lots[demo_id]['status'], 'demo')
                self.assertIsNone(lots[empty]['winner'])
                self.assertEqual(lots[self.id]['winner']['name'], 'Gewinner Eins')
                self.assertEqual(lots[second]['winner']['name'], 'Gewinner Zwei')
                self.assertEqual(self.post(f'/api/admin/status/{self.id}', {'action': 'open'}, True).status_code, 409)

                csv = self.admin.get('/api/admin/export').text
                self.assertIn("Gewinner Eins;'+4912345678;21,00", csv)
                self.assertIn('Gewinner Zwei', csv)
                self.assertNotIn('Unterlegen', csv)
                public = self.client.get('/api/trees').text
                self.assertNotIn('Gewinner Eins', public)
                log = self.admin.get('/api/admin').json()['audit']
                self.assertEqual(sum(event['action'] == 'Auktion beendet' for event in log), 1)
            finally:
                with db(True) as c:
                    c.execute("DELETE FROM settings WHERE key IN ('closes_at','closed_at')")

    def test_restart_reopens_only_lots_closed_at_the_shared_deadline(self):
        manual = self.post('/api/admin/tree', {'title': 'Manuell beendet', 'start': '10'}, True).json()['id']
        self.assertEqual(self.post(f'/api/admin/status/{manual}', {
            'action': 'closed', 'expected_winner': None,
        }, True).status_code, 200)
        deadline_path = '/api/admin/deadline'
        schedule = {'date': '2026-12-09', 'time': '18:10'}
        restart = {**schedule, 'time': '18:30', 'restart': True}
        bid_path = f'/api/bid/{self.id}'

        with patch('app.utc_now', return_value=datetime(2026, 12, 9, 17, tzinfo=timezone.utc)) as clock:
            try:
                self.assertEqual(self.post(bid_path, self.payload('20')).status_code, 200)
                self.assertEqual(self.post('/api/admin/pause', {'paused': True}, True).status_code, 200)
                self.assertEqual(self.post(deadline_path, schedule, True).status_code, 200)
                clock.return_value = datetime(2026, 12, 9, 17, 10, tzinfo=timezone.utc)
                ended = self.admin.get('/api/admin').json()
                self.assertEqual(ended['closed_at'], '2026-12-09T17:10:00+00:00')
                self.assertEqual(self.post(deadline_path, restart).status_code, 401)
                self.assertEqual(self.post(deadline_path, {**restart, 'time': '18:10'}, True).status_code, 400)
                self.assertEqual(self.post(deadline_path, restart, True).json(), {'closes_at': '2026-12-09T17:30:00+00:00'})
                view = self.admin.get('/api/admin').json()
                lots = {lot['id']: lot for lot in view['trees']}
                self.assertEqual(lots[self.id]['status'], 'open')
                self.assertEqual(lots[self.id]['winner']['amount'], 2000)
                self.assertEqual(lots[manual]['status'], 'closed')
                self.assertIsNone(view['closed_at'])
                self.assertFalse(view['paused'])
                self.assertEqual(self.post(bid_path, self.payload('21')).status_code, 200)
                self.assertEqual(self.post(deadline_path, restart, True).status_code, 409)

                clock.return_value = datetime(2026, 12, 9, 17, 30, tzinfo=timezone.utc)
                again = self.admin.get('/api/admin').json()
                self.assertEqual(again['closed_at'], '2026-12-09T17:30:00+00:00')
                lots = {lot['id']: lot for lot in again['trees']}
                self.assertEqual(lots[self.id]['status'], 'closed')
                self.assertEqual(lots[self.id]['winner']['amount'], 2100)
            finally:
                with db(True) as c:
                    c.execute("DELETE FROM settings WHERE key IN ('closes_at','closed_at')")
                    c.execute("UPDATE settings SET value='0' WHERE key='paused'")
if __name__=='__main__': unittest.main()
