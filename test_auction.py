import os, tempfile, unittest, base64, io, uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from threading import BoundedSemaphore
from unittest.mock import patch
from PIL import Image
import qrcode
from fastapi.testclient import TestClient
TMP=tempfile.TemporaryDirectory()
os.environ.update(DATA_DIR=TMP.name, ADMIN_PASSWORD='test-only-password-1234567',
                  TEAM_PASSWORD='Team-789', PUBLIC_URL='https://auction.example.org')
from app import STAFF_COOKIE, STAFF_SESSION_SECONDS, app, db, public_location, rows
class AuctionTests(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(app, base_url='https://auction.example.org', client=(f'guest-{uuid.uuid4()}', 50000))
        self.admin = TestClient(app, base_url='https://auction.example.org', client=(f'admin-{uuid.uuid4()}', 50000))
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
        display = self.client.get('/anzeige', follow_redirects=False)
        self.assertEqual(display.status_code, 303)
        self.assertEqual(display.headers['location'], '/admin?weiter=anzeige')
        self.assertEqual(self.admin.get('/anzeige').status_code, 200)
        self.assertEqual(self.client.get('/api/presentation').status_code, 401)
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
            limited = self.post('/api/admin/login', {'password': os.environ['ADMIN_PASSWORD']})
            self.assertEqual(limited.status_code, 429)
            self.assertEqual(limited.headers['retry-after'], str(60 - 1_900_000_120 % 60))
        with patch('app.time.time', return_value=1_900_000_180):
            self.assertEqual(self.post('/api/admin/login', {'password': os.environ['ADMIN_PASSWORD']}).status_code, 200)

    def test_team_can_bid_with_only_onsite_contacts_and_no_management_permissions(self):
        team = TestClient(app, base_url='https://auction.example.org')
        session = team.post('/api/admin/login', json={'password': os.environ['TEAM_PASSWORD']}, headers=self.headers)
        self.assertEqual(session.status_code, 200)
        self.assertEqual(team.get('/anzeige').status_code, 200)
        self.assertEqual(team.get('/api/presentation').status_code, 200)
        demo_id = self.post('/api/admin/demo', {}, True).json()['id']
        public_bid = {**self.payload('10'), 'name': 'Online Testperson', 'phone': '+49111223344'}
        self.assertEqual(self.post(f'/api/bid/{self.id}', public_bid).status_code, 200)
        onsite_bid = {**self.payload('11'), 'name': 'Vor Ort'}
        bid = team.post(f'/api/admin/bid/{self.id}', json=onsite_bid, headers=self.headers)
        self.assertEqual(bid.status_code, 200, bid.text)

        response = team.get('/api/admin')
        view = response.json()
        self.assertEqual(view['role'], 'team')
        self.assertNotIn('audit', view)
        self.assertNotIn(demo_id, [lot['id'] for lot in view['trees']])
        self.assertNotIn('Online Testperson', response.text)
        self.assertNotIn('+49111223344', response.text)
        self.assertIn({'id': bid.json()['id'], 'name': onsite_bid['name'], 'phone': onsite_bid['phone'], 'email': ''},
                      view['onsite_contacts'])
        lot = next(lot for lot in view['trees'] if lot['id'] == self.id)
        self.assertEqual(lot['highest'], 1100)
        self.assertNotIn('bids', lot)
        self.assertNotIn('winner', lot)
        for path in ('/api/admin/demo', '/api/admin/tree', '/api/admin/prepare-lots', '/api/admin/deadline', '/api/admin/pause',
                     '/api/admin/prepare-lots/trash', '/api/admin/prepare-lots/restore', '/api/admin/trash/purge',
                     f'/api/admin/tree/{self.id}/trash', f'/api/admin/tree/{self.id}/restore',
                     f'/api/admin/void/{bid.json()["id"]}', f'/api/admin/status/{self.id}'):
            with self.subTest(path=path):
                self.assertEqual(team.post(path, json={}, headers=self.headers).status_code, 403)
        for path in ('/qr/0', f'/qr/{self.id}', '/api/admin/export'):
            with self.subTest(path=path):
                self.assertEqual(team.get(path).status_code, 403)
        self.assertEqual(self.admin.get('/api/admin').json()['role'], 'admin')
        self.assertEqual(self.admin.get('/qr/0').status_code, 200)

    def test_bids_require_one_contact_and_keep_it_in_staff_views(self):
        path = f'/api/bid/{self.id}'
        email = 'Bieter+baum@example.org'
        online = self.payload()
        del online['phone']
        for contact in ({}, {'phone': '123'}, {'email': 'ohne-domain@example'},
                        {'phone': '+4912345678', 'email': email}):
            with self.subTest(contact=contact):
                self.assertEqual(self.post(path, {**online, **contact}).status_code, 400)

        online['email'] = email
        accepted = self.post(path, online)
        self.assertEqual(accepted.status_code, 200, accepted.text)
        self.assertEqual(self.post(path, online).json(), accepted.json())
        self.assertEqual(self.post(path, {**online, 'email': 'changed@example.org'}).status_code, 409)

        team = TestClient(app, base_url='https://auction.example.org')
        login = team.post('/api/admin/login', json={'password': os.environ['TEAM_PASSWORD']}, headers=self.headers)
        self.assertEqual(login.status_code, 200)
        team_bid = {**online, 'email': '+vorort@example.org', 'amount': '11', 'request_id': str(uuid.uuid4())}
        result = team.post(f'/api/admin/bid/{self.id}', json=team_bid, headers=self.headers)
        self.assertEqual(result.status_code, 200, result.text)
        team_view = team.get('/api/admin')
        self.assertIn({'id': result.json()['id'], 'name': team_bid['name'], 'phone': '', 'email': team_bid['email']},
                      team_view.json()['onsite_contacts'])
        self.assertNotIn(email, team_view.text)
        for view in (self.client.get('/api/trees'), team.get('/api/presentation')):
            self.assertNotIn(email, view.text)
            self.assertNotIn(team_bid['email'], view.text)

        lot = next(lot for lot in self.admin.get('/api/admin').json()['trees'] if lot['id'] == self.id)
        self.assertEqual(lot['winner']['email'], team_bid['email'])
        self.assertEqual(lot['winner']['phone'], '')
        self.assertEqual(self.post(f'/api/admin/status/{self.id}',
                                   {'action': 'closed', 'expected_winner': result.json()['id']}, True).status_code, 200)
        csv = self.admin.get('/api/admin/export').text
        self.assertIn(';Telefon;EUR;Quelle;Zeit;E-Mail', csv)
        self.assertIn(";'+vorort@example.org", csv)

    def test_changing_passwords_does_not_promote_a_team_session(self):
        team_password = 'temporary-team-password'
        with patch('app.TEAM_PASSWORD', team_password):
            self.assertEqual(self.post('/api/admin/login', {'password': team_password}).status_code, 200)
            self.assertEqual(self.client.get('/api/admin').json()['role'], 'team')
        with patch('app.PASSWORD', team_password), patch('app.TEAM_PASSWORD', ''):
            self.assertEqual(self.client.get('/api/admin').status_code, 401)

    def test_lot_location_can_be_set_changed_and_cleared(self):
        path = '/api/admin/tree'
        fields = {'title': 'Baum mit Standort', 'start': '10'}
        created = self.post(path, {**fields, 'location': '  Raum 104  '}, True)
        self.assertEqual(created.status_code, 200, created.text)
        lot_id = created.json()['id']

        def public_lot():
            return next(lot for lot in self.client.get('/api/trees').json()['trees'] if lot['id'] == lot_id)

        self.assertEqual(public_lot()['location'], 'Raum 104')
        fields['id'] = lot_id
        self.assertEqual(self.post(path, {**fields, 'location': 'Aula'}, True).status_code, 200)
        self.assertEqual(public_lot()['location'], 'Aula')
        self.assertEqual(self.post(path, {**fields, 'description': 'Neue Beschreibung'}, True).status_code, 200)
        self.assertEqual(public_lot()['location'], 'Aula')
        self.assertEqual(self.post(path, {**fields, 'location': 'R' * 121}, True).status_code, 400)
        self.assertEqual(public_lot()['location'], 'Aula')
        self.assertEqual(self.post(path, {**fields, 'location': ''}, True).status_code, 200)
        self.assertEqual(public_lot()['location'], '')

    def test_prepared_lots_have_stable_qr_codes_before_photos_and_publication(self):
        created = self.post('/api/admin/prepare-lots', {}, True)
        self.assertEqual(created.status_code, 200)
        ids = created.json()['ids']
        self.assertEqual(len(set(ids)), 5)
        self.assertEqual(self.post('/api/admin/prepare-lots', {}, True).json()['ids'], ids)
        lot_id = ids[0]
        qr_path = f'/qr/{lot_id}'
        draft_api = f'/api/trees?draft_id={lot_id}'
        original_qr = self.admin.get(qr_path).content
        self.assertTrue(original_qr.startswith(b'\x89PNG'))
        self.assertNotIn(lot_id, [lot['id'] for lot in self.client.get('/api/trees').json()['trees']])
        initial = next(lot for lot in self.client.get(draft_api).json()['trees'] if lot['id'] == lot_id)
        prepared_lot = next(lot for lot in self.admin.get('/api/admin').json()['trees'] if lot['id'] == lot_id)
        self.assertEqual(initial, {'id': lot_id, 'lot_number': prepared_lot['lot_number'],
                                   'title': 'Weihnachtsbaum 1', 'status': 'draft'})
        self.assertEqual(self.post(f'/api/bid/{lot_id}', self.payload('30')).status_code, 409)

        image = io.BytesIO()
        Image.new('RGB', (32, 32), 'green').save(image, 'PNG')
        photo = 'data:image/png;base64,' + base64.b64encode(image.getvalue()).decode()
        edited = self.post('/api/admin/tree', {'id': lot_id, 'title': 'Bergfichte', 'start': '22', 'location': 'Foyer',
                                               'gallery': [photo], 'previous_gallery': []}, True)
        self.assertEqual(edited.status_code, 200, edited.text)
        draft = next(lot for lot in self.client.get(draft_api).json()['trees'] if lot['id'] == lot_id)
        self.assertNotIn('location', draft)
        self.assertEqual(self.client.get(f'/photo/{lot_id}').status_code, 404)
        self.assertEqual(self.admin.get(f'/photo/{lot_id}').status_code, 200)
        self.assertEqual(self.post(f'/api/admin/status/{lot_id}', {'action': 'publish'}, True).status_code, 200)
        lot = next(lot for lot in self.client.get(draft_api).json()['trees'] if lot['id'] == lot_id)
        self.assertEqual((lot['title'], lot['status'], lot['start'], lot['location']), ('Bergfichte', 'open', 2200, 'Foyer'))
        self.assertEqual(self.client.get(f'/photo/{lot_id}/{lot["photos"][0]}').status_code, 200)
        self.assertEqual(self.admin.get(qr_path).content, original_qr)
        self.assertEqual(self.post('/api/admin/prepare-lots', {}, True).json()['ids'], ids)

    def test_presentation_follows_the_latest_valid_leading_bid(self):
        second = self.post('/api/admin/tree', {'title': 'Zweites Testlos', 'start': '10'}, True).json()['id']
        earlier = self.post(f'/api/bid/{second}', self.payload('70')).json()
        later = self.post(f'/api/bid/{self.id}', self.payload('20')).json()
        self.assertLess(earlier['id'], later['id'])
        screen = self.admin.get('/api/presentation')
        self.assertEqual(screen.json()['featured_lot'], self.id)
        self.assertNotIn('Test Bieter', screen.text)
        self.assertEqual(self.post(f'/api/admin/void/{later["id"]}', {'reason': 'Testkorrektur'}, True).status_code, 200)
        self.assertEqual(self.admin.get('/api/presentation').json()['featured_lot'], second)

    def test_trashed_tree_is_inactive_and_can_recover_its_photo_and_bid(self):
        photo_path = f'/photo/{self.id}'
        post_path = f'/api/bid/{self.id}'
        image = self.client.get(photo_path).content
        payload = self.payload('20')
        received = self.post(post_path, payload).json()
        base = f'/api/admin/tree/{self.id}'
        self.assertEqual(self.post(base + '/trash', {}, True).json()['removed'], 1)
        self.assertEqual(self.post(base + '/trash', {}, True).json()['removed'], 0)
        self.assertEqual(self.client.get(photo_path).status_code, 404)
        self.assertEqual(self.admin.get(f'/qr/{self.id}').status_code, 404)
        self.assertNotIn(self.id, [lot['id'] for lot in self.admin.get('/api/presentation').json()['trees']])
        self.assertEqual(self.post(post_path, self.payload('21')).status_code, 404)
        self.assertEqual(self.post(post_path, payload).json(), received)
        self.assertIn(self.id, [lot['id'] for lot in self.admin.get('/api/admin').json()['trash']])
        self.assertEqual(self.post(base + '/restore', {}, True).json()['restored'], 1)
        self.assertEqual(self.client.get(photo_path).content, image)
        self.assertEqual(self.admin.get('/api/presentation').json()['featured_lot'], self.id)
        view = self.admin.get('/api/admin').json()
        lot = next(lot for lot in view['trees'] if lot['id'] == self.id)
        self.assertEqual(lot['winner']['id'], received['id'])
        self.assertNotIn(self.id, [lot['id'] for lot in view['trash']])

    def test_permanent_deletion_removes_data_and_reuses_numbers_without_reusing_qr_ids(self):
        image = io.BytesIO()
        Image.new('RGB', (32, 32), 'green').save(image, 'PNG')
        photo = 'data:image/png;base64,' + base64.b64encode(image.getvalue()).decode()
        edited = self.post('/api/admin/tree', {'id': self.id, 'title': 'Testbaum', 'start': '10',
                                               'gallery': [photo], 'previous_gallery': [0]}, True)
        self.assertEqual(edited.status_code, 200, edited.text)
        self.assertEqual(self.post(f'/api/bid/{self.id}', self.payload('20')).status_code, 200)
        other = self.post('/api/admin/tree', {'title': 'Verbleibender Baum', 'start': '10'}, True).json()
        self.assertEqual(self.post(f'/api/admin/tree/{self.id}/trash', {}, True).status_code, 200)
        before = next(t for t in self.client.get('/api/trees').json()['trees'] if t['id'] == other['id'])
        self.assertEqual(before['lot_number'], other['lot_number'])
        purge = '/api/admin/trash/purge'
        self.assertEqual(self.post(purge, {'ids': [self.id, other['id']]}, True).status_code, 409)
        self.assertIn(self.id, [lot['id'] for lot in self.admin.get('/api/admin').json()['trash']])
        self.assertEqual(self.post(purge, {'ids': [self.id]}, True).json(), {'deleted': 1})
        with db() as c:
            for table, field in (('trees', 'id'), ('trashed_lots', 'tree'), ('bids', 'tree'),
                                 ('tree_gallery', 'tree'), ('audit', 'tree')):
                self.assertIsNone(c.execute(f'SELECT 1 FROM {table} WHERE {field}=?', (self.id,)).fetchone())
        self.assertEqual(self.post(f'/api/admin/tree/{self.id}/restore', {}, True).status_code, 404)
        after = next(t for t in self.client.get('/api/trees').json()['trees'] if t['id'] == other['id'])
        self.assertEqual(after['lot_number'], other['lot_number'] - 1)
        expected = io.BytesIO()
        qrcode.make(f'https://auction.example.org/baum/{after["lot_number"]}?ref={other["id"]}').save(expected, format='PNG')
        self.assertEqual(self.admin.get(f'/qr/{other["id"]}').content, expected.getvalue())
        self.assertEqual(self.client.get(f'/api/trees?lot_number={after["lot_number"]}').json()['selected_lot'], other['id'])
        self.assertEqual(self.client.get(f'/api/trees?lot_number={other["id"]}').json()['selected_lot'], other['id'])
        prior_link = f'/api/trees?lot_number={before["lot_number"]}&ref={other["id"]}'
        self.assertEqual(self.client.get(prior_link).json()['selected_lot'], other['id'])

        self.assertEqual(self.post(f'/api/admin/tree/{other["id"]}/trash', {}, True).status_code, 200)
        self.assertEqual(self.post(purge, {'ids': [other['id']]}, True).json(), {'deleted': 1})
        created = self.post('/api/admin/tree', {'title': 'Ersatzbaum', 'start': '10'}, True).json()
        self.assertGreater(created['id'], other['id'])
        self.assertEqual(created['lot_number'], after['lot_number'])
        self.assertEqual(self.admin.get(f'/qr/{other["id"]}').status_code, 404)
        self.assertIsNone(self.client.get(prior_link).json()['selected_lot'])
        self.assertIsNone(self.client.get(f'/api/trees?lot_number={after["lot_number"]}&ref={other["id"]}').json()['selected_lot'])
        self.assertEqual(self.client.get(f'/api/trees?lot_number={created["lot_number"]}').json()['selected_lot'], created['id'])
        self.assertEqual(self.post(purge, {'ids': [other['id']]}, True).json(), {'deleted': 0})

    def test_purging_prepared_lots_clears_the_group_and_keeps_old_qr_ids_retired(self):
        prepare = '/api/admin/prepare-lots'
        ids = self.post(prepare, {}, True).json()['ids']
        self.assertEqual(self.post(prepare + '/trash', {'ids': ids}, True).json()['removed'], 5)
        self.assertEqual(self.post('/api/admin/trash/purge', {'ids': ids}, True).json()['deleted'], 5)
        self.assertEqual(self.admin.get('/api/admin').json()['prepared_lots'], [])
        self.assertEqual(self.admin.get(f'/qr/{ids[0]}').status_code, 404)
        new_ids = self.post(prepare, {}, True).json()['ids']
        self.assertEqual(len(new_ids), 5)
        self.assertGreater(min(new_ids), max(ids))

    def test_restoring_after_the_auction_end_keeps_bidding_closed(self):
        base = f'/api/admin/tree/{self.id}'
        self.assertEqual(self.post(base + '/trash', {}, True).status_code, 200)
        try:
            with db(True) as c:
                c.execute("INSERT INTO settings(key,value) VALUES('closed_at','2026-12-09T17:30:00+00:00')")
            self.assertEqual(self.post(base + '/restore', {}, True).status_code, 200)
            lot = next(lot for lot in self.admin.get('/api/admin').json()['trees'] if lot['id'] == self.id)
            self.assertEqual(lot['status'], 'closed')
            self.assertEqual(self.post(f'/api/bid/{self.id}', self.payload()).status_code, 409)
        finally:
            with db(True) as c:
                c.execute("DELETE FROM settings WHERE key='closed_at'")

    def test_undo_preparation_groups_its_lots_without_affecting_a_new_batch(self):
        prepare = '/api/admin/prepare-lots'
        ids = self.post(prepare, {}, True).json()['ids']
        self.assertEqual(self.post(prepare + '/trash', {'ids': ids}, True).json()['removed'], 5)
        admin = self.admin.get('/api/admin').json()
        self.assertEqual(admin['prepared_lots'], [])
        group = [lot for lot in admin['trash'] if lot['id'] in ids]
        self.assertEqual(len(group), 5)
        self.assertEqual(len({lot['batch'] for lot in group}), 1)
        self.assertIsNotNone(group[0]['batch'])
        new_ids = self.post(prepare, {}, True).json()['ids']
        self.assertFalse(set(ids) & set(new_ids))
        self.assertEqual(self.post(prepare + '/trash', {'ids': ids}, True).status_code, 409)
        self.assertEqual(self.post(prepare + '/restore', {'batch': group[0]['batch']}, True).json()['restored'], 5)
        admin = self.admin.get('/api/admin').json()
        self.assertEqual(admin['prepared_lots'], new_ids)
        self.assertTrue(set(ids).issubset({lot['id'] for lot in admin['trees']}))

    def test_refused_bid_still_counts_towards_the_online_rate_limit(self):
        with patch.dict(os.environ, {'BIDS_PER_IP_MINUTE': '1'}):
            self.assertEqual(self.post(f'/api/bid/{self.id}', self.payload('9')).status_code, 409)
            response = self.post(f'/api/bid/{self.id}', self.payload())
            self.assertEqual(response.status_code, 429)
            self.assertIn('retry-after', response.headers)

    def test_public_queue_backpressure_leaves_onsite_bids_available(self):
        with patch('app.online_bid_slots', BoundedSemaphore(0)):
            response = self.post(f'/api/bid/{self.id}', self.payload())
            self.assertEqual(response.status_code, 503)
            self.assertEqual(response.headers['retry-after'], '1')
            self.assertEqual(self.post(f'/api/admin/bid/{self.id}', self.payload(), True).status_code, 200)

    def test_small_request_limit_and_authenticated_image_upload(self):
        large_payload = {'name': 'a' * 33_000}
        bid = self.post(f'/api/bid/{self.id}', large_payload)
        self.assertEqual(bid.status_code, 413)
        self.assertEqual(bid.headers['cache-control'], 'no-store')
        self.assertEqual(self.post('/api/admin/tree', large_payload).status_code, 401)
        self.assertEqual(self.post(f'/api/bid/{self.id}', self.payload()).status_code, 200)

    def test_public_catalog_and_detail_share_a_snapshot_until_commit(self):
        with patch('app.rows', wraps=rows) as queries:
            for path in ('/api/trees', f'/api/trees?lot_number={self.id}&ref={self.id}', '/api/trees'):
                self.assertEqual(self.client.get(path).status_code, 200)
            self.assertEqual(queries.call_count, 1)
            self.assertEqual(self.post(f'/api/bid/{self.id}', self.payload()).status_code, 200)
            updated = self.client.get('/api/trees').json()
            lot = next(lot for lot in updated['trees'] if lot['id'] == self.id)
            self.assertEqual(lot['highest'], 1000)
            self.assertNotIn('winner', lot)
            self.assertEqual(queries.call_count, 2)

    def test_public_photo_revalidation_respects_availability(self):
        uri = f'/photo/{self.id}'
        initial = self.client.get(uri)
        self.assertEqual(initial.status_code, 200)
        self.assertIn('must-revalidate', initial.headers['cache-control'])
        headers = {'If-None-Match': initial.headers['etag']}
        cached = self.client.get(uri, headers=headers)
        self.assertEqual((cached.status_code, cached.content), (304, b''))
        self.assertEqual(self.post(f'/api/admin/tree/{self.id}/trash', {}, True).status_code, 200)
        self.assertEqual(self.client.get(uri, headers=headers).status_code, 404)

    def test_live_connection_admission_returns_retry_hint(self):
        with patch('app.MAX_LIVE_CONNECTIONS', 0):
            response = self.client.get('/api/events')
            self.assertEqual(response.status_code, 503)
            self.assertEqual(response.headers['retry-after'], '5')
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
