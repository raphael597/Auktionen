import os, tempfile, unittest, base64, io, uuid
from concurrent.futures import ThreadPoolExecutor
from PIL import Image
from fastapi.testclient import TestClient
TMP=tempfile.TemporaryDirectory()
os.environ.update(DATA_DIR=TMP.name,ADMIN_PASSWORD='test-only-password-1234567',PUBLIC_URL='https://auction.example.org')
from app import app, public_location
class AuctionTests(unittest.TestCase):
    def setUp(self):
        self.client=TestClient(app); self.auth=('admin',os.environ['ADMIN_PASSWORD']); self.headers={'X-Auction-Request':'1'}
        b=io.BytesIO(); Image.new('RGB',(16,16),'green').save(b,'PNG')
        response=self.post('/api/admin/tree',{'title':'Testbaum','description':'Test','start':'10,00','photo':'data:image/png;base64,'+base64.b64encode(b.getvalue()).decode()},True)
        self.assertEqual(response.status_code,200,response.text); self.id=response.json()['id']
    def post(self,path,p,admin=False): return self.client.post(path,json=p,headers=self.headers,auth=self.auth if admin else None)
    def payload(self,v='10',consent=True): return {'name':'Test Bieter','phone':'+4912345678','amount':v,'consent':consent,'request_id':str(uuid.uuid4())}
    def test_auth_and_photo(self):
        self.assertEqual(self.client.get('/admin').status_code,401)
        self.assertEqual(self.client.get('/api/admin').status_code,401)
        self.assertEqual(self.client.get('/api/admin/export').status_code,401)
        self.assertEqual(self.post('/api/admin/pause',{'paused':True}).status_code,401)
        self.assertEqual(self.client.get('/photo/'+str(self.id)).headers['content-type'],'image/jpeg')
        self.assertEqual(self.client.get('/qr/'+str(self.id),auth=self.auth).headers['content-type'],'image/png')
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
        t=next(t for t in self.client.get('/api/admin',auth=self.auth).json()['trees'] if t['id']==self.id)
        self.assertEqual(t['highest'],1300); self.assertEqual(len(t['bids']),3)
        self.assertEqual(self.post(close,{'action':'closed','expected_winner':t['winner']['id']},True).status_code,200)
        self.assertEqual(self.post(f'/api/bid/{self.id}',self.payload('20')).status_code,409)
        self.assertIn('13,00',self.client.get('/api/admin/export',auth=self.auth).text)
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
        admin = self.client.get('/api/admin', auth=self.auth).json()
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
if __name__=='__main__': unittest.main()
